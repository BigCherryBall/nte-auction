"""应用名称与版本（主界面展示、RunProvenance.app_version 的唯一来源）。"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

APP_NAME: str = "妮夏宝贝"
PACKAGE_NAME: str = "nte-auction"
FALLBACK_VERSION: str = "0.1.0"


def _read_app_version() -> str:
    try:
        installed: str = version(PACKAGE_NAME)
    except PackageNotFoundError:
        return FALLBACK_VERSION
    return installed if installed.strip() else FALLBACK_VERSION


APP_VERSION: str = _read_app_version()
