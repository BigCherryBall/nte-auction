"""包内共享资源定位。

统一通过 ``importlib.resources`` 读取 ``nte_auction/resources`` 下的数据，
避免在业务代码里写死源码目录路径。
"""

from __future__ import annotations

import sys
from pathlib import Path
from importlib import resources as importlib_resources
from importlib.resources.abc import Traversable

PACKAGE_NAME: str = "nte_auction"
RESOURCE_NAMESPACE: str = "resources"


def resources_root() -> Traversable:
    """返回 ``nte_auction/resources`` 的 Traversable 根。

    PyInstaller 冻结态的资源位于 ``_MEIPASS/nte_auction/resources``；优先用该
    真实目录（数据文件由 spec 按包内相对路径收集），找不到时回退到
    ``importlib.resources``。开发态仍完全走 importlib.resources。
    """
    if bool(getattr(sys, "frozen", False)):
        bundle_dir: str | None = getattr(sys, "_MEIPASS", None)
        if bundle_dir:
            candidate: Path = Path(bundle_dir) / PACKAGE_NAME / RESOURCE_NAMESPACE
            if candidate.is_dir():
                return candidate
    return importlib_resources.files(PACKAGE_NAME).joinpath(RESOURCE_NAMESPACE)


def read_resource_text(relative_path: str) -> str:
    """读取资源文本文件。``relative_path`` 相对 ``resources/``，使用 ``/`` 分隔。"""
    target: Traversable = resources_root()
    for part in relative_path.split("/"):
        if part:
            target = target.joinpath(part)
    return target.read_text(encoding="utf-8")


def list_resource_json_names(relative_dir: str) -> list[str]:
    """列出资源目录下的 ``*.json`` 文件名（排序后返回；目录不存在返回空列表）。"""
    directory: Traversable = resources_root()
    for part in relative_dir.split("/"):
        if part:
            directory = directory.joinpath(part)
    if not directory.is_dir():
        return []
    names: list[str] = []
    for entry in directory.iterdir():
        if entry.is_file() and entry.name.endswith(".json"):
            names.append(entry.name)
    names.sort()
    return names
