# -*- coding: utf-8 -*-
"""整仓多页扫描：可视区只有 10 行，货仓是 25 行 → 至少需要 2.5 屏。

本模块解决三件事（全部基于"逐格判色"的内容对齐，不靠固定滚动量）：

1. **实测页间偏移**：`best_row_offset()` 用两页的判色图对齐，找出真实滚了几行。
   为什么不用像素拼接：画面大部分是空的暗格，暗/亮图在空画面里"处处都对"，
   会把偏移配错（实测达芙默认的"第2页 8 行"在本作实际是 5 行，接缝因此错位）。
   判色图只在有东西的格子上比较，空画面不会骗人。
2. **跨页合并矩形**：每页各自识别，按实测偏移换算成绝对行号，再按矩形去重
   （认到具体物品的、分数高的优先）。
3. **产出整仓判色图**：给自检（对账「当前估价」）和悬浮窗的可视化用。

页数不必是 3：给定任意多页，偏移按相邻两页累加；没有内容的页会自动被忽略。
"""

from __future__ import annotations

from PIL import Image

from .cellscan import cell_colors
from .frame_grid import RegionView


def _cmp(a, b) -> tuple[int, int]:
    """比较两张判色图的共同区域（b 的第 0 行对齐 a 的第 k 行）。返回 (不一致数, 比较数)。"""
    bad = tot = 0
    n = min(len(a), len(b))
    for r in range(n):
        for c in range(min(len(a[r]), len(b[r]))):
            x, y = a[r][c], b[r][c]
            if x is None and y is None:
                continue
            tot += 1
            if x != y:
                bad += 1
    return bad, tot


def best_row_offset(map_a, map_b, min_cells: int = 8) -> int | None:
    """b 相对 a 向下滚了几行（整数）。对齐数据太少或 b 几乎是空的 → None。"""
    content_b = sum(1 for row in map_b for q in row if q is not None)
    if content_b < 2:
        return None                      # 这一页基本是空的：偏移无所谓
    best = None
    for k in range(0, 10):
        rows_a = map_a[k:]
        rows_b = map_b[:len(rows_a)]
        bad, tot = _cmp(rows_a, rows_b)
        if tot < min_cells:
            continue
        rate = bad / tot
        if best is None or rate < best[1]:
            best = (k, rate)
    if best is None:
        return None
    return best[0]


def scan_pages(pages: list[Image.Image], vision, rows: int = 25,
               view_rows: int = 10) -> tuple[list[RegionView], list[int], list[list]]:
    """多页 → (整仓矩形列表, 每页的绝对起始行, 整仓判色图)。"""
    maps = [cell_colors(p, vision.grid, rows=view_rows) for p in pages]
    offsets = [0]
    for i in range(1, len(pages)):
        k = best_row_offset(maps[i - 1], maps[i])
        offsets.append(offsets[-1] + (k or 0))

    found: list[RegionView] = []
    for page, off in zip(pages, offsets):
        regs = vision.recognize_view(page, row_offset=off)
        for r in regs:
            if r.truncated:
                continue                 # 被页边截断的：上一页/下一页有完整版本
            if r.y + r.rows > rows:
                continue
            found.append(r)
    regions = _merge_by_rect(found)

    # 整仓判色图（越靠后面的页覆盖越新，但不覆盖已有内容）
    canvas: list[list] = [[None] * 10 for _ in range(rows)]
    for m, off in zip(maps, offsets):
        for r, line in enumerate(m):
            y = off + r
            if not (0 <= y < rows):
                continue
            for c, q in enumerate(line):
                if q is not None and canvas[y][c] is None:
                    canvas[y][c] = q
    return regions, offsets, canvas


def _merge_by_rect(found: list[RegionView]) -> list[RegionView]:
    best: dict[tuple, RegionView] = {}
    for r in found:
        old = best.get(r.rect())
        if old is None:
            best[r.rect()] = r
            continue
        if (1 if r.item else 0, r.score) > (1 if old.item else 0, old.score):
            best[r.rect()] = r
    out = sorted(best.values(), key=lambda r: (r.y, r.x))
    # 完全重叠且形状不同的（跨页拼接抖动产生的重复）：留下更大的
    dedup: list[RegionView] = []
    for r in out:
        clash = [o for o in dedup
                 if not (r.x + r.cols <= o.x or o.x + o.cols <= r.x
                         or r.y + r.rows <= o.y or o.y + o.rows <= r.y)]
        if clash:
            keep = max(clash + [r], key=lambda x: (1 if x.item else 0, x.rows * x.cols))
            for o in clash:
                dedup.remove(o)
            if keep is r:
                dedup.append(r)
            else:
                dedup.append(keep) if keep not in dedup else None
            continue
        dedup.append(r)
    dedup.sort(key=lambda r: (r.y, r.x))
    return dedup
