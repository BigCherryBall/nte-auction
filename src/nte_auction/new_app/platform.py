"""新神经中枢自己的 Windows 运行前置工具（管理员检查/聚焦游戏窗口）。

从已验证口径复制改写并放入 ``new_app``（不依赖旧 ``app``）。聚焦只请求前台，不
发送点击/按键；真实输入前仍由 ``WindowGuard`` 每次复核。
"""

from __future__ import annotations

import ctypes
import time
from collections.abc import Callable
from dataclasses import dataclass

from nte_auction.perception.window import (
    IS_WINDOWS,
    LocatedWindow,
    ensure_dpi_awareness,
    find_game_window,
)

_TOKEN_QUERY: int = 0x0008
_TOKEN_ELEVATION: int = 20
_SW_RESTORE: int = 9
_SW_SHOW: int = 5


@dataclass(frozen=True, slots=True)
class FocusOutcome:
    """一次聚焦尝试的结果；``message`` 为面向用户的中文说明。"""

    ok: bool
    message: str


def is_process_elevated() -> bool:
    """当前进程是否以管理员/高完整性令牌运行；Win32 失败按 False 处理。"""
    if not IS_WINDOWS:
        return False
    try:
        from ctypes import wintypes

        advapi32: ctypes.WinDLL = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32: ctypes.WinDLL = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        token: wintypes.HANDLE = wintypes.HANDLE()
        process: wintypes.HANDLE = kernel32.GetCurrentProcess()
        if not advapi32.OpenProcessToken(
            process, _TOKEN_QUERY, ctypes.byref(token)
        ):
            return False
        try:
            elevation: wintypes.DWORD = wintypes.DWORD(0)
            returned: wintypes.DWORD = wintypes.DWORD(0)
            if not advapi32.GetTokenInformation(
                token,
                _TOKEN_ELEVATION,
                ctypes.byref(elevation),
                ctypes.sizeof(elevation),
                ctypes.byref(returned),
            ):
                return False
            return bool(elevation.value)
        finally:
            kernel32.CloseHandle(token)
    except Exception:
        return False


def focus_game_window(window: LocatedWindow | None = None) -> FocusOutcome:
    """恢复并聚焦异环窗口；只请求前台，不发送点击/按键。"""
    if not IS_WINDOWS:
        return FocusOutcome(False, "自动聚焦仅支持 Windows")
    ensure_dpi_awareness()
    target: LocatedWindow | None = window if window is not None else find_game_window()
    if target is None:
        return FocusOutcome(False, "未找到异环游戏窗口，请先启动游戏并打开拍卖页面")
    try:
        from ctypes import wintypes

        user32: ctypes.WinDLL = ctypes.WinDLL("user32", use_last_error=True)
        hwnd: wintypes.HWND = wintypes.HWND(target.handle)
        user32.GetForegroundWindow.restype = ctypes.c_size_t
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        kernel32: ctypes.WinDLL = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.BOOL,
        ]
        user32.AttachThreadInput.restype = wintypes.BOOL
    except Exception as exc:
        return FocusOutcome(
            False, f"无法加载聚焦所需的 Windows API：{type(exc).__name__}: {exc}"
        )

    def is_foreground() -> bool:
        return int(user32.GetForegroundWindow()) == target.handle

    def wait_foreground(seconds: float = 1.0) -> bool:
        deadline: float = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if is_foreground():
                return True
            time.sleep(0.04)
        return is_foreground()

    try:
        if bool(user32.IsIconic(hwnd)):
            user32.ShowWindow(hwnd, _SW_RESTORE)
            time.sleep(0.35)
        if not bool(user32.IsWindowVisible(hwnd)):
            user32.ShowWindow(hwnd, _SW_SHOW)
            time.sleep(0.1)
        if is_foreground():
            return FocusOutcome(True, "游戏窗口已在前台")
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        if wait_foreground(0.8):
            return FocusOutcome(True, "已切换到游戏窗口")

        current_thread: int = int(kernel32.GetCurrentThreadId())
        foreground_handle: int = int(user32.GetForegroundWindow())
        target_thread: int = int(user32.GetWindowThreadProcessId(hwnd, None))
        fg_thread: int = (
            int(user32.GetWindowThreadProcessId(foreground_handle, None))
            if foreground_handle
            else 0
        )
        attached: list[int] = []
        try:
            for thread_id in (fg_thread, target_thread):
                if (
                    thread_id
                    and thread_id != current_thread
                    and thread_id not in attached
                    and bool(user32.AttachThreadInput(current_thread, thread_id, True))
                ):
                    attached.append(thread_id)
            user32.ShowWindow(hwnd, _SW_RESTORE)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            if wait_foreground(0.8):
                return FocusOutcome(True, "已切换到游戏窗口")
        finally:
            for thread_id in attached:
                user32.AttachThreadInput(current_thread, thread_id, False)
    except Exception as exc:
        return FocusOutcome(False, f"切换游戏窗口异常：{type(exc).__name__}: {exc}")
    return FocusOutcome(
        False,
        "未能自动切换到游戏窗口。请手动 Alt+Tab 切到游戏（保持 1920×1080 窗口化、"
        "不要最小化），再回到本程序点击开始。",
    )


def prepare_game_for_run(
    *,
    elevation_probe: Callable[[], bool] = is_process_elevated,
    window_finder: Callable[[], LocatedWindow | None] = find_game_window,
    focuser: Callable[[LocatedWindow | None], FocusOutcome] = focus_game_window,
) -> str | None:
    """开始运行前的环境聚焦；成功返回 None，失败返回用户可读中文说明。"""
    if not IS_WINDOWS:
        return "自动拍卖仅支持 Windows 桌面"
    try:
        elevated: bool = bool(elevation_probe())
    except Exception as exc:
        return f"无法确认管理员权限：{type(exc).__name__}: {exc}"
    if not elevated:
        return (
            "本程序当前未以管理员身份运行。游戏可能以管理员身份运行，Windows 会阻止"
            "普通权限程序向游戏发送输入。请关闭本程序，右键“以管理员身份运行”后重试。"
        )
    try:
        window: LocatedWindow | None = window_finder()
    except Exception as exc:
        return f"查找异环游戏窗口失败：{type(exc).__name__}: {exc}"
    if window is None:
        return "未找到异环游戏窗口。请启动游戏并以 1920×1080 窗口化打开拍卖页面后重试。"
    outcome: FocusOutcome = focuser(window)
    if not outcome.ok:
        return outcome.message
    return None


__all__: list[str] = [
    "FocusOutcome",
    "focus_game_window",
    "is_process_elevated",
    "prepare_game_for_run",
]
