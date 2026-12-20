"""P4 窗口/焦点/DPI 守卫：发送输入前的只读安全检查。

设计目标：
- 只读查询；绝不激活、移动、恢复窗口，也不发送输入；
- 绑定一次游戏窗口身份（HWND + PID）后，每次动作前重新查询前台、最小化、
  客户区尺寸与桌面原点；
- 前台不是游戏窗口、句柄/进程身份改变、客户区不是标定尺寸或 DPI 感知不可用时
  返回 blockers，调用方必须拒绝发送输入；
- 不依赖 ``perception`` 包（手只依赖领域/公共类型）。
"""

from __future__ import annotations

import ctypes
import ntpath
import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from .layout import (
    CALIBRATION_VERSION,
    ClientSize,
    DesignPoint,
    CalibrationProfile,
    DEFAULT_CALIBRATION,
)

GAME_PROCESS_NAME: str = "HTGame.exe"
GAME_TITLE_KEYWORD: str = "异环"

_PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000
_MAX_PROCESS_PATH: int = 32768
_IS_WINDOWS: bool = sys.platform.startswith("win")


class AgentPlatformError(RuntimeError):
    """手部平台能力不可用（例如非 Windows 或 Win32 初始化失败）。"""


@dataclass(frozen=True, slots=True)
class ScreenPoint:
    """桌面屏幕物理像素坐标（非负；当前标定不支持负坐标副屏）。"""

    x: int
    y: int

    def __post_init__(self) -> None:
        for name, value in (("x", self.x), ("y", self.y)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"ScreenPoint.{name} 必须是非负 int：{value!r}")


@dataclass(frozen=True, slots=True)
class WindowIdentity:
    """被绑定窗口的身份：HWND 与进程号必须同时匹配。"""

    handle: int
    process_id: int

    def __post_init__(self) -> None:
        for name, value in (("handle", self.handle), ("process_id", self.process_id)):
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"WindowIdentity.{name} 必须是正 int：{value!r}")


@dataclass(frozen=True, slots=True)
class WindowSnapshot:
    """一次只读窗口查询的结果。"""

    identity: WindowIdentity
    client_origin: ScreenPoint
    client_size: ClientSize
    foreground: bool
    minimized: bool
    visible: bool
    dpi_aware: bool

    def __post_init__(self) -> None:
        if not isinstance(self.identity, WindowIdentity):
            raise ValueError("WindowSnapshot.identity 必须是 WindowIdentity")
        if not isinstance(self.client_origin, ScreenPoint):
            raise ValueError("WindowSnapshot.client_origin 必须是 ScreenPoint")
        if not isinstance(self.client_size, ClientSize):
            raise ValueError("WindowSnapshot.client_size 必须是 ClientSize")
        for name, value in (
            ("foreground", self.foreground),
            ("minimized", self.minimized),
            ("visible", self.visible),
            ("dpi_aware", self.dpi_aware),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"WindowSnapshot.{name} 必须是 bool")


class GuardBlocker(Enum):
    """守卫拒绝发送输入的结构化原因。"""

    WINDOW_NOT_FOUND = "window_not_found"
    WINDOW_IDENTITY_CHANGED = "window_identity_changed"
    WINDOW_NOT_FOREGROUND = "window_not_foreground"
    WINDOW_MINIMIZED = "window_minimized"
    WINDOW_HIDDEN = "window_hidden"
    CLIENT_SIZE_MISMATCH = "client_size_mismatch"
    CALIBRATION_VERSION_MISMATCH = "calibration_version_mismatch"
    DPI_AWARENESS_UNAVAILABLE = "dpi_awareness_unavailable"
    WINDOW_QUERY_FAILED = "window_query_failed"


_BLOCKER_MESSAGES: dict[GuardBlocker, str] = {
    GuardBlocker.WINDOW_NOT_FOUND: "未找到异环游戏窗口或窗口已失效",
    GuardBlocker.WINDOW_IDENTITY_CHANGED: "游戏窗口句柄/进程身份与绑定时不一致",
    GuardBlocker.WINDOW_NOT_FOREGROUND: "游戏窗口不在前台，拒绝向桌面其它窗口发送输入",
    GuardBlocker.WINDOW_MINIMIZED: "游戏窗口已最小化",
    GuardBlocker.WINDOW_HIDDEN: "游戏窗口不可见",
    GuardBlocker.CLIENT_SIZE_MISMATCH: "游戏客户区尺寸与布局标定不一致（当前标定 1920×1080）",
    GuardBlocker.CALIBRATION_VERSION_MISMATCH: "布局标定版本不匹配",
    GuardBlocker.DPI_AWARENESS_UNAVAILABLE: "进程 DPI 感知不可用，坐标可能与窗口几何不一致",
    GuardBlocker.WINDOW_QUERY_FAILED: "读取窗口状态失败",
}


@dataclass(frozen=True, slots=True)
class GuardCheck:
    """一次守卫检查的结果；``ok=True`` 才允许后续发送输入。"""

    ok: bool
    snapshot: WindowSnapshot | None
    blockers: tuple[GuardBlocker, ...] = ()
    detail: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise ValueError("GuardCheck.ok 必须是 bool")
        if self.ok and (self.snapshot is None or self.blockers):
            raise ValueError("GuardCheck.ok=True 需要 snapshot 且不允许 blockers")
        if not self.ok and not self.blockers:
            raise ValueError("GuardCheck.ok=False 必须给出 blockers")
        for blocker in self.blockers:
            if not isinstance(blocker, GuardBlocker):
                raise ValueError(f"非法 GuardBlocker：{blocker!r}")

    @property
    def message(self) -> str:
        """面向日志/回执的中文错误；无阻断时为空串。"""
        parts: list[str] = [_BLOCKER_MESSAGES[blocker] for blocker in self.blockers]
        if self.detail:
            parts.append(self.detail)
        return "；".join(parts)


@dataclass(frozen=True, slots=True)
class ScreenTarget:
    """已经过当前窗口快照换算的桌面屏幕像素点击点。"""

    point: ScreenPoint
    snapshot: WindowSnapshot

    def __post_init__(self) -> None:
        if not isinstance(self.point, ScreenPoint):
            raise ValueError("ScreenTarget.point 必须是 ScreenPoint")
        if not isinstance(self.snapshot, WindowSnapshot):
            raise ValueError("ScreenTarget.snapshot 必须是 WindowSnapshot")


def design_to_screen(
    snapshot: WindowSnapshot, point: DesignPoint, calibration: CalibrationProfile
) -> ScreenTarget:
    """设计坐标 → 桌面屏幕像素；客户区尺寸必须严格等于标定尺寸（1:1）。"""
    if not isinstance(snapshot, WindowSnapshot):
        raise ValueError("snapshot 必须是 WindowSnapshot")
    if not isinstance(point, DesignPoint):
        raise ValueError("point 必须是 DesignPoint")
    if not isinstance(calibration, CalibrationProfile):
        raise ValueError("calibration 必须是 CalibrationProfile")
    expected: ClientSize = calibration.client_size
    if snapshot.client_size != expected:
        raise ValueError(
            "客户区尺寸与标定不一致："
            f"{snapshot.client_size.width}×{snapshot.client_size.height} != "
            f"{expected.width}×{expected.height}"
        )
    if not 0 <= point.x < expected.width or not 0 <= point.y < expected.height:
        raise ValueError(f"设计点越界：({point.x}, {point.y})")
    screen: ScreenPoint = ScreenPoint(
        snapshot.client_origin.x + point.x,
        snapshot.client_origin.y + point.y,
    )
    return ScreenTarget(point=screen, snapshot=snapshot)


class WindowBackend(Protocol):
    """窗口守卫的可测试后端（真实实现见 Win32WindowBackend）。"""

    def ensure_dpi_awareness(self) -> bool: ...

    def find_game_windows(self) -> tuple[WindowSnapshot, ...]: ...

    def inspect_handle(self, handle: int) -> WindowSnapshot | None: ...


class WindowGuard:
    """维护绑定窗口身份并在每次动作前重新验证。"""

    def __init__(
        self,
        backend: WindowBackend,
        *,
        calibration: CalibrationProfile = DEFAULT_CALIBRATION,
    ) -> None:
        if not isinstance(calibration, CalibrationProfile):
            raise ValueError("WindowGuard.calibration 必须是 CalibrationProfile")
        if not hasattr(backend, "find_game_windows"):
            raise ValueError("backend 必须实现 WindowBackend")
        self._backend: WindowBackend = backend
        self._calibration: CalibrationProfile = calibration
        self._binding: WindowIdentity | None = None

    @property
    def binding(self) -> WindowIdentity | None:
        return self._binding

    @property
    def calibration(self) -> CalibrationProfile:
        return self._calibration

    def unbind(self) -> None:
        """显式解除绑定；下一次检查会重新定位并绑定（应用层在新游戏进程时调用）。"""
        self._binding = None

    def bind(self, handle: int | None = None) -> GuardCheck:
        """定位并绑定窗口；``handle`` 给出时只验证该 HWND（P7 可用读取到的窗口信息）。

        只读查询；不激活窗口。绑定后仍会在每次动作前检查前台与几何。
        """
        mismatch: GuardCheck | None = self._version_check()
        if mismatch is not None:
            return mismatch
        if handle is not None and (
            not isinstance(handle, int) or isinstance(handle, bool) or handle <= 0
        ):
            raise ValueError(f"handle 必须是正整数：{handle!r}")
        try:
            dpi_ready: bool = self._backend.ensure_dpi_awareness()
            if handle is not None:
                snapshot: WindowSnapshot | None = self._backend.inspect_handle(handle)
            else:
                candidates: tuple[WindowSnapshot, ...] = (
                    self._backend.find_game_windows()
                )
                snapshot = self._pick_candidate(candidates)
        except Exception as exc:
            self._binding = None
            return self._failed(f"窗口定位异常：{type(exc).__name__}: {exc}")
        if snapshot is None:
            self._binding = None
            return GuardCheck(
                ok=False,
                snapshot=None,
                blockers=(GuardBlocker.WINDOW_NOT_FOUND,),
            )
        self._binding = snapshot.identity
        return self._evaluate(snapshot, dpi_ready=dpi_ready)

    def check(self) -> GuardCheck:
        """动作前检查；没有绑定时自动定位一次（不发送任何输入）。"""
        mismatch: GuardCheck | None = self._version_check()
        if mismatch is not None:
            return mismatch
        if self._binding is None:
            return self.bind(None)
        try:
            dpi_ready: bool = self._backend.ensure_dpi_awareness()
            snapshot: WindowSnapshot | None = self._backend.inspect_handle(
                self._binding.handle
            )
        except Exception as exc:
            return self._failed(f"窗口检查异常：{type(exc).__name__}: {exc}")
        if snapshot is None:
            return GuardCheck(
                ok=False,
                snapshot=None,
                blockers=(GuardBlocker.WINDOW_NOT_FOUND,),
            )
        if snapshot.identity != self._binding:
            return GuardCheck(
                ok=False,
                snapshot=snapshot,
                blockers=(GuardBlocker.WINDOW_IDENTITY_CHANGED,),
                detail=(
                    f"绑定={self._binding.handle}/{self._binding.process_id}, "
                    f"当前={snapshot.identity.handle}/{snapshot.identity.process_id}"
                ),
            )
        return self._evaluate(snapshot, dpi_ready=dpi_ready)

    def _version_check(self) -> GuardCheck | None:
        if self._calibration.version == CALIBRATION_VERSION:
            return None
        return GuardCheck(
            ok=False,
            snapshot=None,
            blockers=(GuardBlocker.CALIBRATION_VERSION_MISMATCH,),
            detail=(
                f"期望 {CALIBRATION_VERSION}，实际 {self._calibration.version}；"
                "界面/布局变更后必须重新标定并递增版本"
            ),
        )

    def _pick_candidate(
        self, candidates: tuple[WindowSnapshot, ...]
    ) -> WindowSnapshot | None:
        if not candidates:
            return None
        for snapshot in candidates:
            if snapshot.foreground and not snapshot.minimized:
                return snapshot
        return candidates[0]

    def _evaluate(
        self, snapshot: WindowSnapshot, *, dpi_ready: bool
    ) -> GuardCheck:
        blockers: list[GuardBlocker] = []
        if not snapshot.visible:
            blockers.append(GuardBlocker.WINDOW_HIDDEN)
        if snapshot.minimized:
            blockers.append(GuardBlocker.WINDOW_MINIMIZED)
        if not snapshot.foreground:
            blockers.append(GuardBlocker.WINDOW_NOT_FOREGROUND)
        if not dpi_ready or not snapshot.dpi_aware:
            blockers.append(GuardBlocker.DPI_AWARENESS_UNAVAILABLE)
        if snapshot.client_size != self._calibration.client_size:
            blockers.append(GuardBlocker.CLIENT_SIZE_MISMATCH)
        if blockers:
            detail: str | None = (
                f"实际客户区 {snapshot.client_size.width}×{snapshot.client_size.height}，"
                f"需要 {self._calibration.client_size.width}×"
                f"{self._calibration.client_size.height}"
                if GuardBlocker.CLIENT_SIZE_MISMATCH in blockers
                else None
            )
            return GuardCheck(
                ok=False,
                snapshot=snapshot,
                blockers=tuple(blockers),
                detail=detail,
            )
        return GuardCheck(ok=True, snapshot=snapshot, blockers=(), detail=None)

    def _failed(self, detail: str) -> GuardCheck:
        return GuardCheck(
            ok=False,
            snapshot=None,
            blockers=(GuardBlocker.WINDOW_QUERY_FAILED,),
            detail=detail,
        )


# ── Win32 真实后端 ────────────────────────────────────────────────────────────


class _DpiState(Enum):
    PENDING = "pending"
    READY = "ready"
    UNAVAILABLE = "unavailable"


@dataclass(slots=True)
class _DpiBox:
    state: _DpiState = _DpiState.PENDING


_DPI_LOCK: threading.Lock = threading.Lock()
_DPI_BOX: _DpiBox = _DpiBox()


@dataclass(frozen=True, slots=True)
class _Win32Api:
    user32: ctypes.WinDLL
    kernel32: ctypes.WinDLL


def _require_windows(operation: str) -> None:
    if not _IS_WINDOWS:
        raise AgentPlatformError(
            f"{operation} 仅支持 Windows（当前平台：{sys.platform}）"
        )


def _create_win32_api() -> _Win32Api:
    user32: ctypes.WinDLL = ctypes.WinDLL("user32", use_last_error=True)
    kernel32: ctypes.WinDLL = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = ctypes.c_size_t
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL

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
if _IS_WINDOWS:
    try:
        _WIN32 = _create_win32_api()
    except (OSError, AttributeError):
        _WIN32 = None


def _require_api(operation: str) -> _Win32Api:
    _require_windows(operation)
    if _WIN32 is None:
        raise AgentPlatformError(f"{operation} 无法加载 Win32 API（user32/kernel32）")
    return _WIN32


def _is_thread_dpi_aware(user32: ctypes.WinDLL) -> bool:
    try:
        get_context = user32.GetThreadDpiAwarenessContext
        get_context.argtypes = []
        get_context.restype = ctypes.c_size_t
        get_awareness = user32.GetAwarenessFromDpiAwarenessContext
        get_awareness.argtypes = [ctypes.c_void_p]
        get_awareness.restype = ctypes.c_int
        context: int = int(get_context())
        return context != 0 and int(get_awareness(ctypes.c_void_p(context))) != 0
    except Exception:
        return False


def _try_enable_dpi_awareness(api: _Win32Api) -> bool:
    user32: ctypes.WinDLL = api.user32
    try:
        set_context = user32.SetProcessDpiAwarenessContext
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = wintypes.BOOL
        if bool(set_context(ctypes.c_void_p(-4))):
            return True
    except Exception:
        pass
    try:
        shcore: ctypes.WinDLL = ctypes.WinDLL("shcore", use_last_error=True)
        set_awareness = shcore.SetProcessDpiAwareness
        set_awareness.argtypes = [ctypes.c_int]
        set_awareness.restype = ctypes.c_long
        if int(set_awareness(2)) == 0:
            return True
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware.argtypes = []
        user32.SetProcessDPIAware.restype = wintypes.BOOL
        if bool(user32.SetProcessDPIAware()):
            return True
    except Exception:
        pass
    return _is_thread_dpi_aware(user32)


def ensure_dpi_awareness() -> bool:
    """一次性把本进程设为 DPI 感知；失败不抛异常，调用方必须按守卫拒绝动作。"""
    if not _IS_WINDOWS:
        raise AgentPlatformError("ensure_dpi_awareness 仅支持 Windows")
    if _DPI_BOX.state is not _DpiState.PENDING:
        return _DPI_BOX.state is _DpiState.READY
    with _DPI_LOCK:
        if _DPI_BOX.state is _DpiState.PENDING:
            try:
                api: _Win32Api | None = _WIN32
                enabled: bool = (
                    False if api is None else _try_enable_dpi_awareness(api)
                )
            except Exception:
                enabled = False
            _DPI_BOX.state = _DpiState.READY if enabled else _DpiState.UNAVAILABLE
    return _DPI_BOX.state is _DpiState.READY


def _read_window_title(user32: ctypes.WinDLL, hwnd: int) -> str:
    length: int = int(user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buffer: ctypes.Array[ctypes.c_wchar] = ctypes.create_unicode_buffer(length + 1)
    copied: int = int(user32.GetWindowTextW(hwnd, buffer, length + 1))
    return buffer.value if copied > 0 else ""


def _query_process_name(kernel32: ctypes.WinDLL, process_id: int) -> str:
    if process_id <= 0:
        return ""
    handle: int = int(
        kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
    )
    if handle == 0:
        return ""
    try:
        buffer: ctypes.Array[ctypes.c_wchar] = ctypes.create_unicode_buffer(
            _MAX_PROCESS_PATH
        )
        size: wintypes.DWORD = wintypes.DWORD(len(buffer))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ntpath.basename(buffer.value)
        return ""
    finally:
        kernel32.CloseHandle(handle)


def _window_snapshot(
    api: _Win32Api, hwnd: int, foreground_handle: int, *, dpi_aware: bool
) -> WindowSnapshot | None:
    """查询单个 HWND；失效、不可见、不是 HTGame.exe 窗口时返回 None。"""
    user32: ctypes.WinDLL = api.user32
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
        return None
    title: str = _read_window_title(user32, hwnd)
    process_id_value: wintypes.DWORD = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id_value))
    process_id: int = int(process_id_value.value)
    process_name: str = _query_process_name(api.kernel32, process_id)
    process_matched: bool = process_name.casefold() == GAME_PROCESS_NAME.casefold()
    title_matched: bool = GAME_TITLE_KEYWORD in title
    if not process_matched and not (title_matched and not process_name):
        return None
    try:
        identity: WindowIdentity = WindowIdentity(hwnd, process_id)
    except ValueError:
        return None
    minimized: bool = bool(user32.IsIconic(hwnd))
    if minimized:
        return WindowSnapshot(
            identity=identity,
            client_origin=ScreenPoint(0, 0),
            client_size=ClientSize(0, 0),
            foreground=hwnd == foreground_handle,
            minimized=True,
            visible=True,
            dpi_aware=dpi_aware,
        )
    client_raw: wintypes.RECT = wintypes.RECT()
    origin: wintypes.POINT = wintypes.POINT(0, 0)
    if not user32.GetClientRect(hwnd, ctypes.byref(client_raw)):
        return None
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    if origin.x < 0 or origin.y < 0:
        # 当前布局/坐标模型只支持非负屏幕原点；宁可报窗口不可用，也不把
        # 负坐标裁成 0 后把输入点到别处。
        return None
    client_width: int = client_raw.right - client_raw.left
    client_height: int = client_raw.bottom - client_raw.top
    screen_width: int = int(user32.GetSystemMetrics(0))
    screen_height: int = int(user32.GetSystemMetrics(1))
    if screen_width > 0 and screen_height > 0 and (
        origin.x + client_width > screen_width
        or origin.y + client_height > screen_height
    ):
        # 只支持完整落在主屏内的客户区；部分离屏的窗口不猜裁剪坐标。
        return None
    return WindowSnapshot(
        identity=identity,
        client_origin=ScreenPoint(origin.x, origin.y),
        client_size=ClientSize(
            max(0, client_width),
            max(0, client_height),
        ),
        foreground=hwnd == foreground_handle,
        minimized=False,
        visible=True,
        dpi_aware=dpi_aware,
    )


class Win32WindowBackend:
    """真实 Win32 窗口后端；只读查询，不激活窗口。"""

    def __init__(self) -> None:
        _require_windows("Win32WindowBackend")
        self._api: _Win32Api = _require_api("Win32WindowBackend")
        self.ensure_dpi_awareness()

    def ensure_dpi_awareness(self) -> bool:
        return ensure_dpi_awareness()

    def inspect_handle(self, handle: int) -> WindowSnapshot | None:
        if not isinstance(handle, int) or isinstance(handle, bool) or handle <= 0:
            return None
        api: _Win32Api = _require_api("Win32WindowBackend.inspect_handle")
        dpi_ready: bool = ensure_dpi_awareness()
        foreground: int = int(api.user32.GetForegroundWindow())
        return _window_snapshot(
            api, handle, foreground, dpi_aware=dpi_ready
        )

    def find_game_windows(self) -> tuple[WindowSnapshot, ...]:
        api: _Win32Api = _require_api("Win32WindowBackend.find_game_windows")
        dpi_ready: bool = ensure_dpi_awareness()
        user32: ctypes.WinDLL = api.user32
        foreground: int = int(user32.GetForegroundWindow())
        results: list[WindowSnapshot] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _on_window(hwnd: int, lparam: int) -> bool:
            try:
                snapshot: WindowSnapshot | None = _window_snapshot(
                    api, hwnd, foreground, dpi_aware=dpi_ready
                )
                if snapshot is not None:
                    results.append(snapshot)
            except Exception:
                pass
            return True

        user32.EnumWindows.argtypes = [type(_on_window), wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        enumerated: int = int(user32.EnumWindows(_on_window, 0))
        if not enumerated:
            raise AgentPlatformError(
                f"EnumWindows 调用失败：Win32 错误 {ctypes.get_last_error()}"
            )
        results.sort(
            key=lambda snapshot: (
                0 if snapshot.foreground else 1,
                1 if snapshot.minimized else 0,
            )
        )
        return tuple(results)


__all__: list[str] = [
    "AgentPlatformError",
    "CalibrationProfile",
    "DEFAULT_CALIBRATION",
    "GAME_PROCESS_NAME",
    "GAME_TITLE_KEYWORD",
    "GuardBlocker",
    "GuardCheck",
    "ScreenPoint",
    "ScreenTarget",
    "Win32WindowBackend",
    "WindowBackend",
    "WindowGuard",
    "WindowIdentity",
    "WindowSnapshot",
    "design_to_screen",
    "ensure_dpi_awareness",
]
