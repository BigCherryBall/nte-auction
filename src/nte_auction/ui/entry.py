"""桌面入口：QApplication、单实例锁、自检、真实服务装配、主窗口与安全收尾。

命令行：
- 无参数：启动桌面 UI；冻结态运行目录固定为 exe 所在目录，``data/`` 在 exe 旁。
- ``--debug``：启动桌面 UI 时开启调试模式（保存网格采样/调试图与 meta JSON）；
  不带此参数即关闭。调试 JSON 始终带 ``pos`` 与 ``display`` 两个键，但两者互斥，
  只有一个非 ``null``。
- ``--brain old|new``：选择自动拍卖后端；不带时默认 ``old``。``new`` 启用
  ``new_app`` 新中枢（显式选择、与旧中枢互斥），``old`` 保留旧中枢退路；非法值或
  重复指定直接拒绝启动。切换后端需要重启进程，运行失败不会自动回退。
- ``--self-test [--self-test-output <json>]``：无窗口自检（PySide6 offscreen），
  不启动自动化、不获取单实例锁；报告默认写 ``data/logs/selfcheck.json``。
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from nte_auction.app import paths as app_paths
from nte_auction.app.bootstrap import AppServices, build_services
from nte_auction.app.live_platform import prepare_game_for_run
from nte_auction.app.live_session import RealRunSessionFactory
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.run_worker import AutoRunWorker, RunSessionFactory
from nte_auction.app.selfcheck import SelfCheckOutcome, ensure_startup_self_check, run_self_check
from nte_auction.app.single_instance import SingleInstanceLock
from nte_auction.app.version import APP_NAME, APP_VERSION
from nte_auction.common.log import configure_logging, get_logger
from nte_auction.ui.main_window import MainWindow
from nte_auction.ui.theme import apply_theme

_LOGGER: logging.Logger = get_logger("ui.entry")


def create_application(argv: list[str] | None = None) -> QApplication:
    """创建（或复用）QApplication 并应用主题；测试可传入 offscreen 参数。"""
    existing: QApplication | None = QApplication.instance()
    if existing is not None:
        return existing
    arguments: list[str] = list(sys.argv if argv is None else argv)
    if not arguments:
        arguments = [APP_NAME]
    app: QApplication = QApplication(arguments)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("nte-auction")
    apply_theme(app)
    return app


def _show_info(title: str, text: str) -> None:
    """显示信息提示；仅入口调用，测试不经过此路径。"""
    QMessageBox.information(None, title, text)


def _show_error(title: str, text: str) -> None:
    """显示错误提示；仅入口调用，测试不经过此路径。"""
    QMessageBox.critical(None, title, text)


def _parse_self_test(arguments: list[str]) -> tuple[bool, Path | None] | None:
    """解析 ``--self-test``；不是自检模式返回 None。未知参数返回错误路径标记。"""
    if "--self-test" not in arguments[1:]:
        return None
    output: Path | None = None
    args: list[str] = arguments[1:]
    index: int = 0
    while index < len(args):
        item: str = args[index]
        if item == "--self-test":
            index += 1
            continue
        if item == "--self-test-output":
            if index + 1 >= len(args):
                raise ValueError("--self-test-output 需要一个 JSON 文件路径")
            output = Path(args[index + 1]).expanduser().resolve()
            index += 2
            continue
        raise ValueError(f"--self-test 不接受参数：{item}")
    return (True, output)


def _parse_debug_flag(arguments: list[str]) -> tuple[bool, list[str]]:
    """提取桌面入口的 ``--debug`` 并返回 ``(debug, 过滤后的参数)``。

    仅显式传入 ``--debug`` 时开启，否则关闭；该参数不传给 QApplication。
    """
    args: list[str] = list(arguments)
    if not args:
        return False, args
    debug: bool = False
    remaining: list[str] = [args[0]]
    for item in args[1:]:
        if item == "--debug":
            debug = True
        else:
            remaining.append(item)
    return debug, remaining


def _parse_brain_flag(arguments: list[str]) -> tuple[str, list[str]]:
    """解析显式 ``--brain old|new`` 并返回 ``(backend, 过滤后的参数)``。

    默认保持 ``old``，只有显式指定 ``new`` 才启用新中枢；缺值、非法值、重复指定
    一律拒绝（fail-closed），不静默回退。切换后端需重启进程。
    """
    if not arguments:
        return "old", []
    backend: str = "old"
    seen: bool = False
    remaining: list[str] = [arguments[0]]
    index: int = 1
    while index < len(arguments):
        item: str = arguments[index]
        if item == "--brain":
            if index + 1 >= len(arguments):
                raise ValueError("--brain 需要参数：old 或 new")
            value: str = arguments[index + 1].strip().lower()
            index += 2
        elif item.startswith("--brain="):
            value = item.split("=", 1)[1].strip().lower()
            index += 1
        else:
            remaining.append(item)
            index += 1
            continue
        if value not in ("old", "new"):
            raise ValueError(f"--brain 只支持 old 或 new：{value!r}")
        if seen:
            raise ValueError("--brain 只能指定一次")
        seen = True
        backend = value
    return backend, remaining


def _run_self_test_cli(output: Path | None) -> int:
    paths: ApplicationPaths = ApplicationPaths.for_application()
    try:
        outcome: SelfCheckOutcome = run_self_check(
            paths, output_path=output, include_ui=True, write_report=True
        )
    except Exception as exc:
        message: str = f"自检异常：{type(exc).__name__}: {exc}"
        print(message)
        return 1
    print(
        f"self-test ok={outcome.ok} report={outcome.report_path}\n"
        + ("\n".join(str(error) for error in outcome.report.get("errors", [])))
    )
    return 0 if outcome.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    """启动桌面 UI 或执行无窗口自检；返回进程退出码。"""
    arguments: list[str] = list(sys.argv if argv is None else argv)
    try:
        self_test = _parse_self_test(arguments)
    except ValueError as exc:
        print(str(exc))
        return 2
    if self_test is not None:
        _enabled, output = self_test
        return _run_self_test_cli(output)
    debug, launch_arguments = _parse_debug_flag(arguments)
    try:
        backend, launch_arguments = _parse_brain_flag(launch_arguments)
    except ValueError as exc:
        print(str(exc))
        return 2
    app_paths.DEBUG_MODE = debug
    app: QApplication = create_application(launch_arguments)
    lock: SingleInstanceLock = SingleInstanceLock()
    try:
        acquired: bool = lock.acquire()
    except Exception as exc:
        _show_error(
            APP_NAME,
            "无法初始化单实例锁，程序未启动。\n"
            f"{type(exc).__name__}: {exc}",
        )
        return 1
    if not acquired:
        _show_info(
            APP_NAME,
            "妮夏宝贝已经在一个窗口中运行。\n"
            "同一时间只允许一个实例，以免重复操作游戏或同时写入历史库。\n"
            "请切换到已打开的窗口。",
        )
        app.quit()
        return 0

    paths: ApplicationPaths = ApplicationPaths.for_application()
    services: AppServices | None = None
    worker: AutoRunWorker | None = None
    try:
        try:
            log_path: Path = paths.data_dir / "logs" / "app.log"
            configure_logging("INFO", log_path)
            _LOGGER.info(
                "启动桌面界面：backend=%s version=%s frozen=%s runtime_dir=%s "
                "database=%s debug=%s",
                backend,
                APP_VERSION,
                bool(getattr(sys, "frozen", False)),
                paths.runtime_dir,
                paths.database_path,
                debug,
            )
            startup_check: SelfCheckOutcome = ensure_startup_self_check(paths)
            if not startup_check.ok:
                details: list[str] = [
                    str(error) for error in startup_check.report.get("errors", [])
                ]
                _show_error(
                    APP_NAME,
                    "启动自检未通过，程序未进入主界面。\n"
                    + "\n".join(details[:8])
                    + f"\n\n自检报告：{startup_check.report_path}\n"
                    "请检查杀毒隔离、资源是否完整、数据目录权限后重试。",
                )
                return 1
            services = build_services(paths)
            selected_factory: RunSessionFactory
            selected_focus_game = prepare_game_for_run
            if backend == "new":
                # 延迟导入：新中枢 import 异常时旧后端仍可用（本分支失败会由下方
                # 统一错误处理显示，不会自动切旧后端重试）。
                from nte_auction.new_app import NewAppPaths, NewAppSessionFactory
                from nte_auction.new_app.platform import (
                    prepare_game_for_run as new_prepare_game_for_run,
                )

                selected_factory = NewAppSessionFactory(
                    paths=NewAppPaths.for_data_dir(paths.data_dir),
                    store=services.store,
                    debug=debug,
                )
                selected_focus_game = new_prepare_game_for_run
            else:
                selected_factory = RealRunSessionFactory(
                    paths=paths,
                    store=services.store,
                )
            worker = AutoRunWorker(selected_factory)
            window: MainWindow = MainWindow(
                paths=paths,
                catalog=services.catalog,
                history_service=services.history,
                history_options=services.history_options,
                worker=worker,
                runtime_ready=True,
                focus_game=selected_focus_game,
                minimize_while_running=True,
            )
            window.show()
        except Exception as exc:
            _LOGGER.exception("启动桌面界面失败")
            _show_error(
                APP_NAME,
                "启动失败，窗口无法打开。\n"
                f"{type(exc).__name__}: {exc}\n\n"
                f"数据库：{paths.database_path}\n"
                "请检查数据目录权限、历史库版本或资源文件是否完整。",
            )
            return 1
        return int(app.exec())
    finally:
        if worker is not None:
            worker.close(timeout=30.0)
        if services is not None:
            services.close()
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
