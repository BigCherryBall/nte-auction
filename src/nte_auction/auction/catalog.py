"""图鉴：藏品的静态数据（价值/品质/类型/形状/格数）+ 加载与索引。

数据来源：src/nte_auction/resources/database/藏品大全.txt（制表符分隔）。
形状写成 "行*列"；"?" 表示暂未录入（补全前不参与落位模拟）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass(frozen=True)
class Item:
    """一件图鉴藏品（静态属性）。"""

    name: str
    value: int
    quality: str
    category: str
    shape: tuple[int, int] | None  # (行, 列)；None = 待补全
    cells: int

    @property
    def rows(self) -> int:
        return self.shape[0] if self.shape else 0

    @property
    def cols(self) -> int:
        return self.shape[1] if self.shape else 0


def _parse_shape(text: str) -> tuple[int, int] | None:
    text = text.strip()
    if text in ("", "?", "-"):
        return None
    a, b = text.replace("*", "x").split("x")
    return (int(a), int(b))


def load_items(path: Path | None = None) -> list[Item]:
    """读取藏品大全.txt → Item 列表。"""
    path = path or config.CATALOG_TXT
    items: list[Item] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 6 or parts[0] in ("", "名称"):
            continue
        name, value, quality, category, shape, cells = parts[:6]
        items.append(
            Item(name, int(value), quality, category, _parse_shape(shape), int(cells))
        )
    return items


class Catalog:
    """图鉴索引：按品质分组，并区分"能否参与落位"。"""

    def __init__(self, items: list[Item]):
        self.items = items
        self.by_quality: dict[str, list[Item]] = {}
        for it in items:
            self.by_quality.setdefault(it.quality, []).append(it)

    @classmethod
    def load(cls, path: Path | None = None) -> "Catalog":
        return cls(load_items(path))

    def placeable(self, quality: str | None = None) -> list[Item]:
        """形状已录入、可以参与落位模拟的藏品。"""
        pool = self.by_quality.get(quality, []) if quality else self.items
        return [it for it in pool if it.shape is not None]

    def missing_shape(self) -> list[Item]:
        return [it for it in self.items if it.shape is None]
