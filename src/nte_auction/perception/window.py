"""Windows 只读窗口定位：用 ctypes 直接调 Win32，不依赖 pywin32。

只做定位与几何读取：EnumWindows / GetWindowTextW / GetWindowThreadProcessId /
OpenProcess + QueryFullProcessImageNameW / GetWindowRect / GetClientRect /
ClientToScreen / GetForegroundWindow / IsIconic。绝不激活窗口、不发任何输入。

关于 ``client_rect``：它必须来自 ``GetClientRect`` + ``ClientToScreen``，
不能由 ``GetWindowRect`` 推算（后者可能含不可见的 DWM 边框）。最小化窗口被
Win32 移到屏幕外（例如 (-32000, -32000)）、客户区为 0×0，无法用非负
``PixelRect`` 表示；此时 ``LocatedWindow`` 的 rect 字段使用 (0, 0, 1, 1) 占位，
``minimized=True`` 才是可信信息，该占位 rect 绝不能用于抓屏或坐标换算。
"""

from __future__ import annotations

import ctypes
import ntpath
import sys
import threading
from dataclasses import dataclass
from enum import Enum

from .frame import PixelPoint, PixelRect, PixelSize

if sys.platform == "win32":
    from ctypes import wintypes

GAME_TITLE_KEYWORD: str = "异环"
GAME_PROCESS_NAME: str = "HTGame.exe"
IS_WINDOWS: bool = sys.platform == "win32"

_PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000
_MAX_PROCESS_PATH: int = 32768
# 最小化窗口的屏幕外负坐标 / 0×0 客户区无法落入 PixelRect，使用非负占位。
_MINIMIZED_PLACEHOLDER_RECT: PixelRect = PixelRect(0, 0, 1, 1)


class PerceptionPlatformError(RuntimeError):
    """当前平台不支持感知层所需的 Win32 能力，或 Win32 调用失败。"""


def _require_windows(operation: str) -> None:
    if not IS_WINDOWS:
        raise PerceptionPlatformError(
            f"{operation} 仅支持 Windows（当前平台：{sys.platform}）"
        )


class _DpiState(Enum):
    PENDING = "pending"
    READY = "ready"
    UNAVAILABLE = "unavailable"


@dataclass(slots=True)
class _DpiStateBox:
    state: _DpiState = _DpiState.PENDING


_DPI_LOCK: threading.Lock = threading.Lock()
_DPI_BOX: _DpiStateBox = _DpiStateBox()


@dataclass(frozen=True, slots=True)
class _Win32Api:
    user32: ctypes.WinDLL
    kernel32: ctypes.WinDLL


def _create_win32_api() -> _Win32Api:
    """加载 user32/kernel32 并声明本模块用到的函数原型。"""
    user32: ctypes.WinDLL = ctypes.WinDLL("user32", use_last_error=True)
    kernel32: ctypes.WinDLL = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    # 句柄 / 指针按无符号整数读取：NULL 得到 0，避免值类型与 None 组合。
    user32.GetForegroundWindow.restype = ctypes.c_size_t
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.SetProcessDPIAware.argtypes = []
    user32.SetProcessDPIAware.restype = wintypes.BOOL

    kernel32.OpenProcess.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.OpenProcess.restype = ctypes.c_size_t
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return _Win32Api(user32=user32, kernel32=kernel32)


_WIN32: _Win32Api | None = None
if IS_WINDOWS:
    try:
        _WIN32 = _create_win32_api()
    except (OSError, AttributeError):
        _WIN32 = None


def _require_api(operation: str) -> _Win32Api:
    _require_windows(operation)
    api: _Win32Api | None = _WIN32
    if api is None:
        raise PerceptionPlatformError(f"{operation} 无法加载 Win32 API（user32/kernel32）")
    return api


def _is_process_dpi_aware(user32: ctypes.WinDLL) -> bool:
    """尽力判断当前进程是否已经具备 DPI 感知（用于设置失败后的兜底判断）。"""
    try:
        user32.GetThreadDpiAwarenessContext.argtypes = []
        user32.GetThreadDpiAwarenessContext.restype = ctypes.c_size_t
        user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
        context: int = int(user32.GetThreadDpiAwarenessContext())
        if context != 0:
            awareness: int = int(
                user32.GetAwarenessFromDpiAwarenessContext(context)
            )
            return awareness != 0
    except Exception:
        pass
    try:
        shcore: ctypes.WinDLL = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.GetProcessDpiAwareness.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        shcore.GetProcessDpiAwareness.restype = ctypes.c_long
        value: ctypes.c_int = ctypes.c_int(0)
        if int(shcore.GetProcessDpiAwareness(None, ctypes.byref(value))) == 0:
            return int(value.value) != 0
    except Exception:
        pass
    return False


def _try_enable_dpi_awareness() -> bool:
    """尝试把进程设为 Per-Monitor V2（依次回退旧 API）；失败不抛异常。"""
    api: _Win32Api | None = _WIN32
    if api is None:
        return False
    user32: ctypes.WinDLL = api.user32

    # 1) Win10 1703+：PER_MONITOR_AWARE_V2（DPI_AWARENESS_CONTEXT 值为 -4）。
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if bool(user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))):
            return True
    except Exception:
        pass

    # 2) Win8.1+：PROCESS_PER_MONITOR_DPI_AWARE = 2；S_OK 才算成功。
    try:
        shcore: ctypes.WinDLL = ctypes.WinDLL("shcore", use_last_error=True)
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if int(shcore.SetProcessDpiAwareness(2)) == 0:
            return True
    except Exception:
        pass

    # 3) Vista+：System DPI aware 兜底。
    try:
        if bool(user32.SetProcessDPIAware()):
            return True
    except Exception:
        pass
    return _is_process_dpi_aware(user32)


def ensure_dpi_awareness() -> bool:
    """一次性启用进程 DPI 感知；重复调用不再尝试。

    成功（或进程已经具备 DPI 感知）返回 True；所有 API 尝试失败返回 False
    （不抛异常，调用方仍可继续，只是坐标可能被 DPI 虚拟化）。非 Windows 平台
    调用抛 :class:`PerceptionPlatformError`。
    """
    _require_windows("ensure_dpi_awareness")
    if _DPI_BOX.state is not _DpiState.PENDING:
        return _DPI_BOX.state is _DpiState.READY
    with _DPI_LOCK:
        if _DPI_BOX.state is _DpiState.PENDING:
            enabled: bool = _try_enable_dpi_awareness()
            _DPI_BOX.state = (
                _DpiState.READY if enabled else _DpiState.UNAVAILABLE
            )
    return _DPI_BOX.state is _DpiState.READY


@dataclass(frozen=True, slots=True)
class LocatedWindow:
    """一次只读定位得到的窗口信息快照。

    - ``handle``：顶层窗口 HWND；``process_id`` / ``process_name`` 来自 Win32；
    - ``window_rect``：``GetWindowRect`` 的结果（可能含不可见边框）；
    - ``client_rect``：客户区在桌面屏幕上的矩形，由 ``GetClientRect`` +
      ``ClientToScreen`` 得到，不是由 window_rect 推算；
    - ``foreground``：定位时是否为 ``GetForegroundWindow`` 的结果；
    - ``minimized``：定位时 ``IsIconic`` 的结果。为 True 时 rect 是不可用的
      占位值 (0, 0, 1, 1)，不得抓屏（见模块说明）。
    """

    handle: int
    title: str
    process_id: int
    process_name: str
    window_rect: PixelRect
    client_rect: PixelRect
    foreground: bool = False
    minimized: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.handle, int) or isinstance(self.handle, bool):
            raise ValueError(f"LocatedWindow.handle 必须是 int：{self.handle!r}")
        if self.handle <= 0:
            raise ValueError(f"LocatedWindow.handle 必须为正：{self.handle}")
        if not isinstance(self.title, str):
            raise ValueError("LocatedWindow.title 必须是 str")
        if not isinstance(self.process_id, int) or isinstance(self.process_id, bool):
            raise ValueError("LocatedWindow.process_id 必须是 int")
        if self.process_id <= 0:
            raise ValueError(f"LocatedWindow.process_id 必须为正：{self.process_id}")
        if not isinstance(self.process_name, str):
            raise ValueError("LocatedWindow.process_name 必须是 str")
        if not isinstance(self.window_rect, PixelRect):
            raise ValueError("LocatedWindow.window_rect 必须是 PixelRect")
        if not isinstance(self.client_rect, PixelRect):
            raise ValueError("LocatedWindow.client_rect 必须是 PixelRect")
        for name, value in (
            ("foreground", self.foreground),
            ("minimized", self.minimized),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"LocatedWindow.{name} 必须是 bool：{value!r}")

    @property
    def client_origin(self) -> PixelPoint:
        """客户区左上角在桌面屏幕上的坐标。"""
        return PixelPoint(self.client_rect.x, self.client_rect.y)

    @property
    def client_size(self) -> PixelSize:
        return self.client_rect.size


def _read_window_title(user32: ctypes.WinDLL, hwnd: int) -> str:
    length: int = int(user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buffer: ctypes.Array[ctypes.c_wchar] = ctypes.create_unicode_buffer(length + 1)
    copied: int = int(user32.GetWindowTextW(hwnd, buffer, length + 1))
    if copied <= 0:
        return ""
    return buffer.value


def _query_process_name(kernel32: ctypes.WinDLL, process_id: int) -> str:
    """返回进程可执行文件名（如 ``HTGame.exe``）；查询失败返回空串。"""
    if process_id <= 0:
        return ""
    handle: int = int(kernel32.OpenProcess(
        _PROCESS_QUERY_LIMITED_INFORMATION, False, process_id
    ))
    if handle == 0:
        return ""
    try:
        buffer: ctypes.Array[ctypes.c_wchar] = ctypes.create_unicode_buffer(
            _MAX_PROCESS_PATH
        )
        size: wintypes.DWORD = wintypes.DWORD(len(buffer))
        if kernel32.QueryFullProcessImageNameW(
            handle, 0, buffer, ctypes.byref(size)
        ):
            return ntpath.basename(buffer.value)
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _inspect_window(
    api: _Win32Api,
    hwnd: int,
    foreground_handle: int,
) -> LocatedWindow | None:
    """检查一个顶层窗口；不匹配返回 None，不修改任何窗口状态。"""
    user32: ctypes.WinDLL = api.user32
    if not user32.IsWindowVisible(hwnd):
        return None

    title: str = _read_window_title(user32, hwnd)
    process_id_value: wintypes.DWORD = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id_value))
    process_id: int = int(process_id_value.value)
    process_name: str = _query_process_name(api.kernel32, process_id)
    title_matched: bool = GAME_TITLE_KEYWORD in title
    process_matched: bool = process_name.casefold() == GAME_PROCESS_NAME.casefold()
    # 进程名可读时必须命中 HTGame.exe；只有查询不到进程名时才退回标题匹配，
    # 避免浏览器/图片查看器等“标题也含异环”的窗口被误当游戏。
    if not process_matched and not (title_matched and not process_name):
        return None

    foreground: bool = hwnd == foreground_handle
    minimized: bool = bool(user32.IsIconic(hwnd))
    if minimized:
        # Win32 对最小化窗口返回屏幕外负坐标和 0×0 客户区，PixelRect 无法表示；
        # rect 用占位值，调用方必须以 minimized=True 为准并拒绝抓屏。
        return LocatedWindow(
            handle=hwnd,
            title=title,
            process_id=process_id,
            process_name=process_name,
            window_rect=_MINIMIZED_PLACEHOLDER_RECT,
            client_rect=_MINIMIZED_PLACEHOLDER_RECT,
            foreground=foreground,
            minimized=True,
        )

    window_rect_raw: wintypes.RECT = wintypes.RECT()
    client_rect_raw: wintypes.RECT = wintypes.RECT()
    client_origin: wintypes.POINT = wintypes.POINT(0, 0)
    if not user32.GetWindowRect(hwnd, ctypes.byref(window_rect_raw)):
        raise PerceptionPlatformError(
            f"GetWindowRect(hwnd={hwnd}) 失败：Win32 错误 {ctypes.get_last_error()}"
        )
    if not user32.GetClientRect(hwnd, ctypes.byref(client_rect_raw)):
        raise PerceptionPlatformError(
            f"GetClientRect(hwnd={hwnd}) 失败：Win32 错误 {ctypes.get_last_error()}"
        )
    if not user32.ClientToScreen(hwnd, ctypes.byref(client_origin)):
        raise PerceptionPlatformError(
            f"ClientToScreen(hwnd={hwnd}) 失败：Win32 错误 {ctypes.get_last_error()}"
        )

    window_rect: PixelRect = PixelRect(
        window_rect_raw.left,
        window_rect_raw.top,
        window_rect_raw.right - window_rect_raw.left,
        window_rect_raw.bottom - window_rect_raw.top,
    )
    client_rect: PixelRect = PixelRect(
        client_origin.x,
        client_origin.y,
        client_rect_raw.right - client_rect_raw.left,
        client_rect_raw.bottom - client_rect_raw.top,
    )
    return LocatedWindow(
        handle=hwnd,
        title=title,
        process_id=process_id,
        process_name=process_name,
        window_rect=window_rect,
        client_rect=client_rect,
        foreground=foreground,
        minimized=False,
    )


def _window_sort_key(window: LocatedWindow) -> tuple[int, int]:
    """前台优先，其次非最小化优先；其余保持 EnumWindows 的原始顺序（稳定排序）。"""
    return (0 if window.foreground else 1, 1 if window.minimized else 0)


def find_game_windows() -> tuple[LocatedWindow, ...]:
    """枚举可见顶层窗口，返回匹配异环游戏的窗口。

    - 自动调用 :func:`ensure_dpi_awareness`（只尝试一次，失败不抛异常）；
    - 仅使用只读 Win32 API，不激活窗口、不发送输入；
    - 进程名可读时要求为 ``HTGame.exe``（标题命中“异环”仅用于进程名不可读时
      的兜底，防浏览器等同名标题误命中）；
    - 按「前台优先、非最小化优先」稳定排序；
    - 非 Windows 平台或 Win32 枚举失败抛 :class:`PerceptionPlatformError`。
    """
    _require_windows("find_game_windows")
    api: _Win32Api = _require_api("find_game_windows")
    ensure_dpi_awareness()
    user32: ctypes.WinDLL = api.user32

    foreground_handle: int = int(user32.GetForegroundWindow())
    results: list[LocatedWindow] = []
    failures: list[str] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _on_window(hwnd: int, lparam: int) -> bool:
        try:
            located: LocatedWindow | None = _inspect_window(
                api, hwnd, foreground_handle
            )
            if located is not None:
                results.append(located)
        except Exception as exc:  # 单个坏窗口不应中断整次枚举
            failures.append(f"hwnd={int(hwnd)}: {exc}")
        return True

    user32.EnumWindows.argtypes = [type(_on_window), wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    enumerated: int = int(user32.EnumWindows(_on_window, 0))
    if not enumerated:
        raise PerceptionPlatformError(
            f"EnumWindows 调用失败：Win32 错误 {ctypes.get_last_error()}"
        )
    if not results and failures:
        raise PerceptionPlatformError("异环窗口定位失败：" + "；".join(failures))
    results.sort(key=_window_sort_key)
    return tuple(results)


def find_game_window() -> LocatedWindow | None:
    """返回最优先的异环窗口（前台、非最小化优先）；没有则返回 None。"""
    windows: tuple[LocatedWindow, ...] = find_game_windows()
    if not windows:
        return None
    return windows[0]


def recheck_located_window(window: LocatedWindow) -> LocatedWindow | None:
    """按句柄重新查询当前状态；窗口消失、最小化或不再匹配游戏时返回 None。

    只读 Win32 查询，不激活、不移动窗口；供抓屏前后做 TOCTOU 守卫。
    """
    if not isinstance(window, LocatedWindow):
        raise ValueError("recheck_located_window 需要 LocatedWindow")
    _require_windows("recheck_located_window")
    api: _Win32Api = _require_api("recheck_located_window")
    ensure_dpi_awareness()
    foreground_handle: int = int(api.user32.GetForegroundWindow())
    return _inspect_window(api, window.handle, foreground_handle)
