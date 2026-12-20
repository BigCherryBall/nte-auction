"""Windows 命名互斥量单实例锁：同一用户会话内只允许一个“妮夏宝贝”实例。

只使用 ``kernel32`` 的 ``CreateMutexW`` / ``CloseHandle`` / ``GetLastError``（ctypes），
不创建文件、不依赖 Qt 或第三方库。命名互斥量由系统在内核对象最后一个句柄关闭（进程退出或
``release()``）后回收。
"""

from __future__ import annotations

import ctypes
import sys
import threading
from dataclasses import dataclass
from types import TracebackType

if sys.platform.startswith("win"):
    from ctypes import wintypes

DEFAULT_SINGLE_INSTANCE_NAME: str = "Local\\NteAuction.Desktop.SingleInstance"
ERROR_ALREADY_EXISTS: int = 183


@dataclass(frozen=True, slots=True)
class _Kernel32Api:
    """已设置好函数签名的 kernel32 实例。"""

    kernel32: ctypes.WinDLL


_IS_WINDOWS: bool = sys.platform.startswith("win")
_WIN32_LOCK: threading.Lock = threading.Lock()
_WIN32: _Kernel32Api | None = None


def _create_kernel32_api() -> _Kernel32Api:
    """加载 kernel32 并声明本模块用到的三个 Win32 函数签名。"""
    kernel32: ctypes.WinDLL = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateMutexW.restype = ctypes.c_size_t
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetLastError.argtypes = []
    kernel32.GetLastError.restype = wintypes.DWORD
    return _Kernel32Api(kernel32=kernel32)


def _load_kernel32() -> _Kernel32Api:
    """首次使用时加载并缓存 kernel32；非 Windows 平台给出明确的 RuntimeError。"""
    global _WIN32
    if not _IS_WINDOWS:
        raise RuntimeError(
            f"单实例锁仅支持 Windows（当前平台：{sys.platform}），无法使用命名互斥量"
        )
    with _WIN32_LOCK:
        cached: _Kernel32Api | None = _WIN32
        if cached is not None:
            return cached
        try:
            created: _Kernel32Api = _create_kernel32_api()
        except (OSError, AttributeError) as exc:
            raise RuntimeError(f"无法加载 kernel32 单实例锁 API：{exc}") from exc
        _WIN32 = created
        return created


class SingleInstanceLock:
    """Windows 命名互斥量单实例锁；同名互斥量在同一用户会话内只允许一个持有者。

    典型用法::

        lock = SingleInstanceLock()
        if not lock.acquire():
            ...  # 已有另一个“妮夏宝贝”实例在运行：提示后退出，不要继续启动界面
        try:
            ...
        finally:
            lock.release()

    也支持上下文管理器：``with SingleInstanceLock() as lock:``；若互斥量已被其他持有者占用，
    ``__enter__`` 抛 RuntimeError（不会静默地无锁继续运行），退出 ``with`` 时自动释放。

    约定：

    - ``acquire()`` 幂等：同一对象已持有时直接返回 True；已被其他持有者占用返回 False，
      且本次打开得到的重复句柄会立刻关闭，不保存、不泄漏；成功后保存句柄。
    - ``release()`` 幂等；关闭后 ``is_acquired`` 为 False，其他对象/进程即可重新取得。
    - 句柄属于进程资源：持有进程退出后由 Windows 自动回收；不需要锁文件或清理逻辑。
    - 非 Windows 平台模块仍可导入与构造，调用 ``acquire()`` 时抛明确的 RuntimeError。
    """

    _name: str
    _handle: int
    _lock: threading.Lock

    def __init__(self, name: str = DEFAULT_SINGLE_INSTANCE_NAME) -> None:
        if not isinstance(name, str):
            raise TypeError(f"name 必须是 str：{name!r}")
        if not name.strip():
            raise ValueError("name 必须是非空 str")
        if "\x00" in name:
            raise ValueError("name 不能包含 NUL 字符")
        self._name = name
        self._handle = 0
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        """互斥量名称（含 ``Local\\`` 等命名空间前缀）。"""
        return self._name

    @property
    def is_acquired(self) -> bool:
        """本对象当前是否持有互斥量句柄。"""
        with self._lock:
            return self._handle != 0

    def acquire(self) -> bool:
        """尝试取得命名互斥量；成功（或本对象已持有）返回 True，被其他持有者占用返回 False。

        新创建的互斥量 ``GetLastError() == 0``；已存在则 ``ERROR_ALREADY_EXISTS(183)``。
        ``CreateMutexW`` 返回 0（NULL）时抛 OSError，绝不保存或泄漏无效句柄。
        """
        with self._lock:
            if self._handle != 0:
                return True
            api: _Kernel32Api = _load_kernel32()
            kernel32: ctypes.WinDLL = api.kernel32
            ctypes.set_last_error(0)
            handle: int = int(kernel32.CreateMutexW(None, False, self._name))
            last_error: int = int(kernel32.GetLastError())
            if handle == 0:
                raise OSError(
                    f"创建单实例互斥量失败（{self._name}）：Win32 错误 {last_error}"
                )
            if last_error == ERROR_ALREADY_EXISTS:
                # 已有其他持有者：本次只是打开了一个重复句柄，必须立刻关闭，不能保存/泄漏。
                self._close_handle(kernel32, handle)
                return False
            self._handle = handle
            return True

    def release(self) -> None:
        """释放互斥量（幂等）；未持有时直接返回，重复调用安全。"""
        with self._lock:
            handle: int = self._handle
            if handle == 0:
                return
            self._handle = 0
            api: _Kernel32Api = _load_kernel32()
            kernel32: ctypes.WinDLL = api.kernel32
            self._close_handle(kernel32, handle)

    def _close_handle(self, kernel32: ctypes.WinDLL, handle: int) -> None:
        """关闭一个本模块拥有的句柄；失败时抛带 Win32 错误码的 OSError。"""
        ctypes.set_last_error(0)
        closed: int = int(kernel32.CloseHandle(handle))
        if closed == 0:
            error_code: int = int(kernel32.GetLastError())
            raise OSError(
                f"关闭单实例互斥量句柄失败（{self._name}）：Win32 错误 {error_code}"
            )

    def __enter__(self) -> SingleInstanceLock:
        """取得锁并返回自身；已被占用时抛 RuntimeError，不进入 with 块。"""
        if not self.acquire():
            raise RuntimeError(
                f"单实例锁已被另一个持有者占用（{self._name}）："
                "本进程不应继续启动第二个“妮夏宝贝”实例"
            )
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """退出 with 时释放锁（无论是否发生异常），不吞掉异常。"""
        self.release()
