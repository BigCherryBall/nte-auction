# -*- coding: utf-8 -*-
"""达芙物品库 ↔ 本仓图鉴（auction.catalog）的桥接。

为什么需要：识别核心（vendor/）用的是达芙计算器自带的物品表
（`vendor/assets/items_cache.json`，227 件，名字用达芙的叫法），而模型只认
`auction.catalog.Item`。两边有 39 个名字写法不同（「」、错别字、词序），
所以必须做一次严格的双向映射，并且**在导入时就断言 227 件全部映射成功**——
否则识别出来的名字会悄悄落不回归藏，变成"识别对了但模型用不上"。

同时提供 selfcheck 需要的"最低价"索引：
    该品质该形状的最小价值 / 该形状的最小价值 / 该品质的最小价值
（即游戏「当前估价」的口径：未知件取所有可能里的最低价）
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_HERE = Path(__file__).resolve().parent

from nte_auction.auction.catalog import Catalog, Item

VENDOR_ASSETS = _HERE / "vendor" / "assets"
ITEMS_CACHE = VENDOR_ASSETS / "items_cache.json"
TEMPLATES_DIR = VENDOR_ASSETS / "templates"

# 归一化：去掉装饰性标点后比较（「」《》【】括号、连字符、空格、全角符号…）
_STRIP = re.compile(r"[「」『』《》【】（）()\[\]{}·・\-—–_~\s，,。.、·！!？?\"'’“”*]")

# 算法兜不住的手工别名（达芙名 → 本仓名）。都经过人工核对：价值/品质/格数一致。
MANUAL_ALIASES = {
    "超级存储盘": "超级储存盘",          # 存储/储存 用字不同
    "九格小食": "九格小吃",
    "崭新限量排球": "崭新限量排球",
    "心猎铁骑L1一击必杀": "心猎铁骑L1-必杀一击",
    "（未来的）大师飞镖": "（未来的）大师飞镖",
    "麟纹": "鳞纹",                      # 达芙表里是"麟纹"，图鉴是"鳞纹"
    "手机": "「方盒科技」手机",
    "Tayge空气清新剂": "Tayge空气清新剂",
}


def norm(name: str) -> str:
    return _STRIP.sub("", str(name or "")).upper()


def load_dafu_items(path: Path | None = None) -> list[dict]:
    """读达芙物品表：[{name,color,category,price,w,h}]（w=列数, h=行数）。"""
    path = Path(path or ITEMS_CACHE)
    rows = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for row in rows:
        if not row or len(row) < 5 or not row[2]:
            continue
        color, cat, name, price, size = row[:5]
        try:
            w, h = (int(v) for v in str(size).lower().split("x"))
        except Exception:
            continue
        out.append({"name": str(name).strip(), "color": str(color).strip(),
                    "category": str(cat).strip(), "price": int(float(price)),
                    "w": w, "h": h})
    return out


def _overlap(a: str, b: str) -> int:
    return len(set(a) & set(b))


def build_mapping(catalog: Catalog, dafu: list[dict]) -> dict[str, Item]:
    """达芙物品名 → 本仓 Item。四级：精确 → 归一化 → 手工别名 → 同格数字符重合。"""
    by_name = {it.name: it for it in catalog.items}
    by_norm: dict[str, Item] = {}
    for it in catalog.items:
        by_norm.setdefault(norm(it.name), it)
    by_norm_dafu = {norm(d["name"]): d for d in dafu}

    mapping: dict[str, Item] = {}
    unresolved: list[str] = []
    for d in dafu:
        name = d["name"]
        it = by_name.get(name)
        if it is None:
            it = by_norm.get(norm(name))
        if it is None and name in MANUAL_ALIASES:
            it = by_name.get(MANUAL_ALIASES[name]) or by_norm.get(norm(MANUAL_ALIASES[name]))
        if it is None:
            # 兜底：格数必须一致，取汉字重合最多的本仓名（唯一最高才采信）
            cands = []
            for it2 in catalog.items:
                if it2.cells != d["w"] * d["h"]:
                    continue
                score = _overlap(name, it2.name)
                if score:
                    cands.append((score, it2))
            cands.sort(key=lambda t: -t[0])
            if cands and (len(cands) == 1 or cands[0][0] > cands[1][0]):
                it = cands[0][1]
        if it is None:
            unresolved.append(name)
            continue
        # 一致性校验：格数必须相等（形状方向允许不同写法，行/列在下面统一校正）
        if it.cells != d["w"] * d["h"]:
            unresolved.append(f"{name}(格数不符:{it.cells}≠{d['w'] * d['h']})")
            continue
        mapping[name] = it
    if unresolved:
        raise RuntimeError(f"达芙物品表有 {len(unresolved)} 件没能映射到图鉴：{unresolved}")

    # 反向唯一性：两个达芙名映射到同一件藏品 → 说明别名表写重了
    seen: dict[str, str] = {}
    for dn, it in mapping.items():
        if it.name in seen:
            raise RuntimeError(f"重复映射：{seen[it.name]} 与 {dn} 都指向 {it.name}")
        seen[it.name] = dn
    return mapping


class ItemLink:
    """一次性构建的桥：名字映射 + selfcheck 用的最低价索引。"""

    def __init__(self, catalog: Catalog | None = None, dafu: list[dict] | None = None):
        self.catalog = catalog or Catalog.load()
        self.dafu = dafu if dafu is not None else load_dafu_items()
        self.by_dafu_name = build_mapping(self.catalog, self.dafu)
        # 达芙名 → 显示器上的 (品质, 列数, 行数)，识别核心用它做候选筛选
        self.dafu_meta = {d["name"]: d for d in self.dafu}
        self._min_q_shape: dict[tuple[str, int, int], int] = {}
        self._min_shape: dict[tuple[int, int], int] = {}
        self._min_q: dict[str, int] = {}
        for it in self.catalog.items:
            if it.shape is None:
                continue
            k = (it.quality, it.shape[0], it.shape[1])
            self._min_q_shape[k] = min(self._min_q_shape.get(k, it.value), it.value)
            self._min_shape[it.shape] = min(self._min_shape.get(it.shape, it.value), it.value)
            self._min_q[it.quality] = min(self._min_q.get(it.quality, it.value), it.value)

    # ---- 名字 ----
    def item(self, dafu_name: str | None) -> Item | None:
        return self.by_dafu_name.get(dafu_name) if dafu_name else None

    def shape_of(self, dafu_name: str) -> tuple[int, int] | None:
        d = self.dafu_meta.get(dafu_name)
        return (d["h"], d["w"]) if d else None

    # ---- 最低价（游戏「当前估价」口径）----
    def min_value(self, quality: str | None, rows: int | None, cols: int | None) -> int:
        """该品质 + 该形状下的最低价值；参数缺失时逐级放宽。"""
        if quality and rows and cols:
            v = self._min_q_shape.get((quality, rows, cols))
            if v is not None:
                return v
        if rows and cols:
            return self._min_shape.get((rows, cols), 0)
        if quality:
            return self._min_q.get(quality, 0)
        return 0


_LINK: ItemLink | None = None


def link(reload: bool = False) -> ItemLink:
    """进程级单例（构建约 10ms，但会被到处调用）。"""
    global _LINK
    if _LINK is None or reload:
        _LINK = ItemLink()
    return _LINK
