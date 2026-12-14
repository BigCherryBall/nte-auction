# -*- coding: utf-8 -*-
"""货仓"已知视图"：把一次/多次识别结果拼成 25×10 的状态，并只吐出新事实。

规则（跨帧合并，"信息只升不降"）：
1. 同一矩形 (y,x,rows,cols) 重复出现 → 合并：身份(item) > 品质(quality) > 尺寸(size_known)；
2. 新旧矩形重叠 → 新的一般更准（揭示是渐进的：先是 1×1 彩格，后来变成带框的完整矩形），
   但**已经认出的具体物品不会被"更模糊"的新结果覆盖**（防止偶发识别失败把好信息冲掉）；
3. 被视窗/页缝截断的（truncated）一律不采用，等下次完整可见；
4. 输出观测时按"事实签名"去重：同一条事实只喂给模型一次（喂重复没有信息量，还会白重采样）。

坐标系与 auction.grid 一致：y=行 0..24（上→下），x=列 0..9（左→右）。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from nte_auction.auction import config

# 单元格状态（只用于展示/自检）
UNKNOWN = 0     # 还没揭示
MARKER = 1      # 只知道这一格里有某品质的藏品（尺寸未知）
OUTLINE = 2     # 尺寸已知、品质未知（灰框）
ITEM = 3        # 已揭盲：知道具体是哪件

STATE_TEXT = {UNKNOWN: "·", MARKER: "○", OUTLINE: "□", ITEM: "●"}


@dataclass
class RegionView:
    """眼睛看到的一块"已知信息"。"""

    y: int
    x: int
    rows: int
    cols: int
    quality: str | None = None        # 品质；None = 品质未知
    item: str | None = None           # 本仓图鉴里的藏品名（已揭盲时）
    size_known: bool = True           # 尺寸是否已知（False = 只是未知大件内部的一格）
    score: float = 0.0
    partial: bool = False             # 由"露出局部"推断而来，可信度较低
    source: str = "grid"              # grid=识别 / manual=人工补录
    truncated: bool = False           # 被视窗/页缝截断，不采用
    cut: str = ""                     # 截断方向：top/bottom/both

    @property
    def state(self) -> int:
        if self.item:
            return ITEM
        if not self.size_known:
            return MARKER
        if self.quality is None:
            return OUTLINE
        return MARKER if (self.rows, self.cols) == (1, 1) else OUTLINE

    def rect(self) -> tuple[int, int, int, int]:
        return (self.y, self.x, self.rows, self.cols)

    def cells(self):
        for yy in range(self.y, self.y + self.rows):
            for xx in range(self.x, self.x + self.cols):
                yield yy, xx

    def describe(self) -> str:
        q = self.quality or "?"
        name = self.item or ""
        tag = "" if self.size_known else "(无轮廓)"
        return f"({self.y},{self.x}) {self.rows}×{self.cols} {q}{tag} {name}".strip()


def _overlap(a: RegionView, b: RegionView) -> bool:
    return not (a.x + a.cols <= b.x or b.x + b.cols <= a.x
                or a.y + a.rows <= b.y or b.y + b.rows <= a.y)


class FrameGrid:
    """跨帧累积的货仓已知信息 + 增量观测产出。"""

    def __init__(self, rows: int = config.GRID_ROWS, cols: int = config.GRID_COLS):
        self.rows = rows
        self.cols = cols
        self.regions: list[RegionView] = []
        self._emitted: set[tuple] = set()
        self.revision = 0

    # ---- 合并 ----
    def clear(self) -> None:
        self.regions = []
        self._emitted = set()
        self.revision += 1

    def merge(self, found: list[RegionView]) -> bool:
        """把一次识别的结果并进来；返回是否有变化。"""
        changed = False
        for new in found:
            if new.truncated or new.rows <= 0 or new.cols <= 0:
                continue
            if not (0 <= new.y < self.rows and 0 <= new.x < self.cols
                    and new.y + new.rows <= self.rows and new.x + new.cols <= self.cols):
                continue
            same = [r for r in self.regions if r.rect() == new.rect()]
            if same:
                if self._upgrade(same[0], new):
                    changed = True
                continue
            olds = [r for r in self.regions if _overlap(r, new)]
            # 不给"更模糊的观察"覆盖已认出的身份
            keep = [r for r in olds if r.item and not new.item]
            if keep:
                if not new.item and not any(r.rect() == new.rect() for r in olds):
                    continue        # 已有确定身份，忽略这次的低级结果
            for r in olds:
                if r in keep:
                    continue
                self.regions.remove(r)
                changed = True
            self.regions.append(new)
            changed = True
        if changed:
            self.regions.sort(key=lambda r: (r.y, r.x))
            self.revision += 1
        return changed

    def _upgrade(self, old: RegionView, new: RegionView) -> bool:
        """同一矩形：只做信息升级。"""
        item = new.item or old.item
        quality = new.quality or old.quality
        size_known = old.size_known or new.size_known
        if not new.size_known and old.size_known and not new.item:
            size_known = old.size_known     # 不给"退化"覆盖
        score = max(old.score, new.score)
        partial = old.partial and new.partial
        if (item, quality, size_known, score, partial) == (
                old.item, old.quality, old.size_known, old.score, old.partial):
            return False
        self.regions[self.regions.index(old)] = replace(
            old, item=item, quality=quality, size_known=size_known,
            score=score, partial=partial)
        return True

    # ---- 查询 ----
    def cell_state(self) -> list[list[int]]:
        grid = [[UNKNOWN] * self.cols for _ in range(self.rows)]
        for r in self.regions:
            st = r.state
            for yy, xx in r.cells():
                if grid[yy][xx] == UNKNOWN or st > grid[yy][xx]:
                    grid[yy][xx] = st
        return grid

    def ascii(self) -> str:
        st = self.cell_state()
        head = "   " + "".join(str(c % 10) for c in range(self.cols))
        lines = [head]
        for y in range(self.rows):
            lines.append(f"{y:2d} " + "".join(STATE_TEXT[st[y][x]] for x in range(self.cols)))
        return "\n".join(lines)

    def items(self) -> list[str]:
        return [r.item for r in self.regions if r.item]

    def region_summary(self) -> str:
        return "  ".join(r.describe() for r in self.regions)

    # ---- 增量观测 ----
    def _facts(self, r: RegionView) -> list[tuple]:
        """一块区域蕴含的全部事实签名（用于去重与观测生成）。"""
        out: list[tuple] = []
        if r.item:
            out.append(("id", r.item, r.y, r.x, r.rows, r.cols))
            return out                    # 已揭盲：只喂身份，另两种都被它蕴含
        if r.quality and not r.size_known:
            for yy, xx in r.cells():      # 尺寸未知：逐格彩格
                out.append(("qc", yy, xx, r.quality))
            return out
        if r.size_known:
            out.append(("ol", r.y, r.x, r.rows, r.cols, r.quality))
        return out

    def new_facts(self) -> list[tuple]:
        """本次新增的事实（不重复吐出旧事实）。"""
        fresh = []
        for r in self.regions:
            for f in self._facts(r):
                if f in self._emitted:
                    continue
                self._emitted.add(f)
                fresh.append(f)
        return fresh

    def peek_new_facts(self) -> list[tuple]:
        fresh = []
        for r in self.regions:
            for f in self._facts(r):
                if f not in self._emitted:
                    fresh.append(f)
        return fresh
