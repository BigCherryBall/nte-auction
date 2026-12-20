"""PyInstaller 冻结态入口 shim：正式 exe 只经这里转交 ``nte_auction.__main__:main``。

``python -m nte_auction``、``nte-auction`` 脚本与打好的 ``妮夏宝贝.exe`` 共用同一个
业务入口；本文件不装配服务、不判断运行目录、不解析业务参数，只做三件事：

1. 调用 ``nte_auction.__main__.main()`` 并把返回值原样作为进程退出码；
2. windowed（无控制台）模式下，若启动阶段抛出未捕获异常，把 traceback 追加写入
   ``<exe目录>/data/logs/startup_error.log``（不可写时退到系统临时目录），
   并用系统消息框提示，避免“双击后一闪而过”无从排查；
3. ``--self-test`` 自动化路径不弹任何模态框，失败信息只落日志并返回非零退出码。
"""

from __future__ import annotations

import sys
import tempfile
import traceback
from pathlib import Path

_FAILURE_TITLE: str = "妮夏宝贝 - 启动失败"


def _runtime_root() -> Path:
    """冻结态取 exe 所在目录（与 ApplicationPaths.for_application 保持一致）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path.cwd()


def _is_self_test(argv: list[str]) -> bool:
    return "--self-test" in argv


def _write_startup_error(detail: str) -> Path | None:
    candidates: tuple[Path, ...] = (
        _runtime_root() / "data" / "logs" / "startup_error.log",
        Path(tempfile.gettempdir()) / "nte_auction_startup_error.log",
    )
    for candidate in candidates:
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_text(detail, encoding="utf-8")
            return candidate
        except OSError:
            continue
    return None


def _notify_startup_failure(detail: str, log_path: Path | None) -> None:
    """windowed 模式没有控制台。自检路径不弹框，普通双击启动失败时弹系统消息框。"""
    if sys.platform != "win32" or _is_self_test(sys.argv):
        return
    try:
        import ctypes

        message = detail[-1800:]
        if log_path is not None:
            message += f"\n\n详细日志：{log_path}"
        ctypes.windll.user32.MessageBoxW(None, message, _FAILURE_TITLE, 0x10)
    except Exception:
        # 提示失败不能掩盖原始启动错误。
        pass


def _report_startup_failure() -> int:
    detail = traceback.format_exc()
    log_path = _write_startup_error(detail)
    _notify_startup_failure(detail, log_path)
    return 1


def main() -> int:
    """委托给业务入口；除启动期未捕获异常外不改变任何行为。"""
    try:
        from nte_auction.__main__ import main as app_main
    except Exception:
        return _report_startup_failure()
    try:
        return int(app_main() or 0)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 1
    except Exception:
        return _report_startup_failure()


if __name__ == "__main__":
    raise SystemExit(main())
