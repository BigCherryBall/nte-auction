# -*- coding: utf-8 -*-
"""逐格判色：不管分块算法怎么想，先把 25×10 每一格的"卡片底色"判出来。

用途有两个：
1. **兜底**：分块算法（vendor）在网格有 1~2px 偏差时会漏掉个别块；逐格判色不会漏，
   漏掉的彩色格会以"品质彩格"（QualityCell，最保守的解释）补进观测；
2. **自检**：每个被认出的矩形，其内部每格的颜色都应该与矩形品质一致；
   不一致说明分块切错了（比如把相邻两件同色物品并成一件）。

判色方法：取该格内缩 15% 区域的像素，只保留最亮的 20%（避开图标本身的暗色），
取中位色后交给 vendor 的 classify_color。实测比"取边界框中位色"稳（图标占比大时后者会误判）。
"""

from __future__ import annotations

import numpy as np
from PIL import Image

from .vendor.grid_recognizer import classify_color

GRAY = "轮廓"          # classify_color 对"灰框（尺寸已知、品质未知）"的返回值


def cell_colors(img: Image.Image, grid: tuple[float, float, float],
                rows: int = 25, cols: int = 10, inset: float = 0.15) -> list[list[str | None]]:
    """返回 rows×cols 的判色结果：品质字符串 / "轮廓" / None（空）。"""
    arr = np.asarray(img.convert("RGB"))
    ox, oy, cs = grid
    H, W = arr.shape[:2]
    out: list[list[str | None]] = []
    for r in range(rows):
        line: list[str | None] = []
        for c in range(cols):
            y0 = int(round(oy + (r + inset) * cs))
            y1 = int(round(oy + (r + 1 - inset) * cs))
            x0 = int(round(ox + (c + inset) * cs))
            x1 = int(round(ox + (c + 1 - inset) * cs))
            if y1 - y0 < 4 or x1 - x0 < 4 or y0 >= H or x0 >= W or y1 <= 0 or x1 <= 0:
                line.append(None)
                continue
            y0, x0 = max(0, y0), max(0, x0)
            y1, x1 = min(H, y1), min(W, x1)
            sub = arr[y0:y1, x0:x1].reshape(-1, 3)
            if sub.size == 0:
                line.append(None)
                continue
            mx = sub.max(axis=1)
            thr = np.percentile(mx, 80)
            top = sub[mx >= thr]
            med = np.median(top, axis=0)
            line.append(classify_color(med))
        out.append(line)
    return out


def covered(x: int, y: int, regions) -> bool:
    for reg in regions:
        if reg.x <= x < reg.x + reg.cols and reg.y <= y < reg.y + reg.rows:
            return True
    return False


def uncovered_cells(colors, regions, rows: int = 10,
                    y_offset: int = 0) -> tuple[list[tuple[int, int, str]], list]:
    """找出"判出颜色但没有任何矩形覆盖"的格子。返回 (彩色格列表, 灰格列表)。

    y_offset: 这一页首行的绝对行号（整仓多页扫描时用），返回的 y 是绝对行号。
    """
    colored, gray = [], []
    for y in range(min(rows, len(colors))):
        for x in range(len(colors[y])):
            q = colors[y][x]
            if q is None:
                continue
            if covered(x, y + y_offset, regions) or covered(x, y, regions):
                continue
            (gray if q == GRAY else colored).append((y + y_offset, x, q))
    return colored, gray


def rect_is_consistent(colors, reg) -> float:
    """矩形内部的格子颜色与矩形品质一致的比例（1.0 = 完全一致）。"""
    hit = tot = 0
    for y in range(reg.y, min(reg.y + reg.rows, len(colors))):
        for x in range(reg.x, min(reg.x + reg.cols, len(colors[y]))):
            q = colors[y][x]
            if q is None:
                continue
            tot += 1
            if reg.item is not None or reg.quality == q or (reg.quality is None and q == GRAY):
                hit += 1
    return 1.0 if tot == 0 else hit / tot
