"""桌面入口：QApplication、单实例锁、离线服务装配、主窗口与安全收尾。"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from PySide6.QtWidgets import QApplication, QMessageBox

from nte_auction.app.bootstrap import AppServices, build_services
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.run_worker import AutoRunWorker, UnavailableSessionFactory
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


def main(argv: Sequence[str] | None = None) -> int:
    """启动桌面 UI；返回进程退出码。自动拍卖真实会话在 P7 接入。"""
    arguments: list[str] = list(sys.argv if argv is None else argv)
    app: QApplication = create_application(arguments)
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

    paths: ApplicationPaths = ApplicationPaths.from_working_directory()
    services: AppServices | None = None
    worker: AutoRunWorker | None = None
    try:
        try:
            services = build_services(paths)
            log_path: Path = paths.data_dir / "logs" / "app.log"
            configure_logging("INFO", log_path)
            _LOGGER.info(
                "启动桌面界面：version=%s runtime_dir=%s database=%s",
                APP_VERSION,
                paths.runtime_dir,
                paths.database_path,
            )
            worker = AutoRunWorker(
                UnavailableSessionFactory(
                    "真实眼睛/手与自动拍卖会话将在 P7 联调接入；"
                    "当前只完成配置校验与运行宿主验证"
                )
            )
            window: MainWindow = MainWindow(
                paths=paths,
                catalog=services.catalog,
                history_service=services.history,
                history_options=services.history_options,
                worker=worker,
                runtime_ready=False,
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
