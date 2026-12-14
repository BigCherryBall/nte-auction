# -*- coding: utf-8 -*-
"""识别核心的接线层：截图 → (网格标定) → 分块识别 → RegionView。

vendor/ 里的算法是达芙计算器的（见 vendor/grid_recognizer.py 文件头）；
本模块只做三件事：
1. 把"分辨率无关"的坐标交给它（直接给它屏幕像素的 (ox, oy, cs)）；
2. 把它的 RecognizedItem 翻译成本仓的 RegionView（含"达芙物品名 → 本仓图鉴名"）；
3. 管模板集（按画面等效高度选最接近的一套，缺失的从别处缩放借用）。
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image

_HERE = Path(__file__).resolve().parent

from . import layout
from .catalog_link import link
from .frame_grid import RegionView
from .settings import BASE_H, BASE_W, Settings
from .vendor import grid_recognizer as gr

VIEW_ROWS = gr.VIEW_ROWS


def _overlap(a: RegionView, b: RegionView) -> bool:
    return not (a.x + a.cols <= b.x or b.x + b.cols <= a.x
                or a.y + a.rows <= b.y or b.y + b.rows <= a.y)


def _priority(r: RegionView) -> tuple:
    """越大越可信：认出具体物品 > 非局部匹配 > 分数高 > 面积大。"""
    return (1 if r.item else 0, 0 if r.partial else 1, r.score, r.rows * r.cols)


def _dedupe(found: list[RegionView]) -> list[RegionView]:
    """两遍识别（refine 关/开）的结果合并：同一矩形取更可信的，重叠的只留一个。"""
    merged: dict[tuple, RegionView] = {}
    for r in found:
        old = merged.get(r.rect())
        if old is None:
            merged[r.rect()] = r
            continue
        if _priority(r) > _priority(old):
            merged[r.rect()] = r
        else:
            # 同一个矩形两次都认出来了：把互相缺失的信息补上
            if old.item is None and r.item is not None:
                old.item = r.item
            if old.quality is None and r.quality is not None:
                old.quality = r.quality
            old.score = max(old.score, r.score)
            old.partial = old.partial and r.partial
    cands = sorted(merged.values(), key=_priority, reverse=True)
    out: list[RegionView] = []
    for r in cands:
        if any(_overlap(r, kept) for kept in out):
            continue
        out.append(r)
    out.sort(key=lambda r: (r.y, r.x))
    return out


def equiv_height(size: tuple[int, int]) -> float:
    """画面"等效界面高度"：窗口化/超宽屏都按实际缩放折算（用于挑模板集）。"""
    w, h = size
    return BASE_H * min(w / BASE_W, h / BASE_H)


class Vision:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings.load()
        self.db = gr.load_default_db(str(_HERE / "vendor" / "assets"))
        self.link = link()
        self._set_for: float | None = None
        self.grid: tuple[float, float, float] | None = self.s.grid   # 屏幕像素
        self.grid_size: tuple[int, int] | None = self.s.grid_res    # 该 grid 是在多大画面上标的
        self.calib_info: dict | None = None
        self.degraded_items: list[str] = []     # 认出了但映射不到图鉴的名字（诊断用）
        self.last_uncovered_gray: list = []     # 判成灰框但没被任何矩形覆盖的格子（诊断用）
        self.last_dropped: int = 0              # 本次被"逐格判色"判为误报而丢掉的块数（诊断用）

    # ---- 模板集 ----
    def ensure_template_set(self, size: tuple[int, int]) -> str:
        eh = equiv_height(size)
        if self._set_for is not None and abs(self._set_for - eh) < 1.0:
            return self.db.active_set or "?"
        name = self.db.pick_set(eh)
        if name:
            self.db.use_set(name)
        self._set_for = eh
        return self.db.active_set or "?"

    # ---- 标定 ----
    @staticmethod
    def grid_fits(grid, size: tuple[int, int]) -> bool:
        """网格是否完整落在画面里（10 列 × 25 行，允许 2px 误差）。"""
        if not grid:
            return False
        ox, oy, cs = grid
        w, h = size
        return (ox >= -2 and oy >= -2 and cs > 4
                and ox + 10 * cs <= w + 2.5 and oy + 10 * cs <= h + 2.5)

    def rescale_grid(self, size: tuple[int, int]) -> tuple[float, float, float] | None:
        """把已标定的网格按画面尺寸等比缩放（宽高比一致时才做）。

        这是"标定值跟着分辨率走"的关键：calibration.json 里的 grid 是在**某个具体画面尺寸**
        上标的（grid_res），换分辨率/窗口大小后不能直接拿来用 —— 否则坐标会越界。
        """
        if self.grid is None or not self.grid_size:
            return None
        w0, h0 = self.grid_size
        w1, h1 = size
        if w0 <= 0 or h0 <= 0 or abs(w0 * h1 - h0 * w1) > 0.01 * w0 * h1:
            return None                        # 宽高比变了：缩放不可靠，老老实实重标
        sx, sy = w1 / w0, h1 / h0
        ox, oy, cs = self.grid
        return (ox * sx, oy * sy, cs * (sx + sy) / 2.0)

    def calibrate(self, img: Image.Image, force: bool = False) -> dict:
        """在截图上标定 25×10 网格。结果缓存到 self.grid（屏幕像素）与 settings.grid。"""
        self.ensure_template_set(img.size)
        size = img.size
        if self.grid is not None and not force:
            g = self.grid if self.grid_size == size else self.rescale_grid(size)
            if g is not None and self.grid_fits(g, size):
                if g is not self.grid:
                    self.grid, self.grid_size = g, size
                    self.s.grid, self.s.grid_res = g, size
                    self.calib_info = {"rescaled": True, "grid": g}
                    try:
                        self.s.save()          # 把缩放后的标定写回去，下次开机即用
                    except Exception:
                        pass
                return self.calib_info or {"cached": True, "grid": self.grid}
            # 尺寸对不上、又缩放不了 → 这份标定作废
            self.grid = None
            self.grid_size = None
        r = gr.calibrate_grid(img, self.db)
        if r and r.get("confident"):
            self.grid = (r["ox"], r["oy"], r["cs"])
            self.calib_info = r
        else:
            # 兜底：按 1080p 基准常量等比缩放
            w, h = img.size
            sx, sy = w / BASE_W, h / BASE_H
            self.grid = (gr.GRID_ORIGIN_X * sx, gr.GRID_ORIGIN_Y * sy,
                         gr.CELL_SIZE * (sx + sy) / 2.0)
            self.calib_info = dict(r or {}, fallback=True, grid=self.grid)
        if not self.grid_fits(self.grid, size):        # 标定结果不可用 → 硬退到基准常量
            w, h = img.size
            sx, sy = w / BASE_W, h / BASE_H
            self.grid = (gr.GRID_ORIGIN_X * sx, gr.GRID_ORIGIN_Y * sy,
                         gr.CELL_SIZE * (sx + sy) / 2.0)
        self.grid_size = size
        self.s.grid = self.grid
        self.s.grid_res = size
        try:
            self.s.save()                      # 存下来：同一分辨率的下一局直接复用
        except Exception:
            pass
        return self.calib_info

    def grid_base(self) -> tuple[float, float, float] | None:
        """网格在 1080p 基准坐标下的位置（用于写进 calibration.json 复用）。"""
        if self.grid is None:
            return None
        return self.grid

    # ---- 识别 ----
    def _to_regions(self, items) -> list[RegionView]:
        out: list[RegionView] = []
        for r in items:
            quality = r.color                      # 达芙的"轮廓"会给出 color=None
            item_name = None
            if r.item_name:
                it = self.link.item(r.item_name)
                if it is not None:
                    item_name = it.name
                    quality = quality or it.quality
                else:
                    self.degraded_items.append(r.item_name)
            # 形状/尺寸是否可信：
            #   no_shape=True  → 只是"未知大件内部的一格彩格"
            #   被视窗/页缝截断 → 尺寸不可信，交给上层丢弃
            size_known = not r.no_shape
            out.append(RegionView(
                y=int(r.y), x=int(r.x), rows=int(r.h), cols=int(r.w),
                quality=quality, item=item_name, size_known=size_known,
                score=float(r.score), partial=bool(r.partial),
                source="grid", truncated=bool(r.truncated), cut=r.cut or "",
            ))
        return out

    def recognize_view(self, img: Image.Image, row_offset: int = 0,
                       refine: bool | None = None) -> list[RegionView]:
        """识别"当前视图"（10 行）。row_offset = 视图首行的绝对行号。

        默认**跑两遍**（refine 关/开）再合并：实测网格有 1~2px 偏差时，
        refine 关能救回最上面一行、refine 开能救回并排的大件，两者互补（成本 +0.9s）。
        最后用逐格判色兜底：判出颜色却没有任何矩形覆盖的格子，按"品质彩格"补上
        （最保守、绝不会错的那种解释）。
        """
        self.ensure_template_set(img.size)
        if self.grid is None or not self.grid_fits(self.grid, img.size):
            self.grid = None
            self.calibrate(img)
        if refine is None:
            mode = str(self.s.values.get("grid_refine", "dual")).lower()
            if "dual" in mode:
                runs = [False, True]
            elif mode in ("on", "true", "1"):
                runs = [True]
            else:
                runs = [False]
        else:
            runs = [False, True] if refine else [False]
        found: list[RegionView] = []
        for rf in runs:
            items, _ = gr.recognize_frame(
                img, self.db, min_match_score=self.s.min_match_score,
                row_offset=row_offset, grid=self.grid, refine=rf, rows=VIEW_ROWS)
            found += self._to_regions(items)
        regs = _dedupe(found)
        regs = self._verify_by_cellmap(img, regs, row_offset)
        if bool(self.s.values.get("cell_fill", True)):
            regs = self._fill_uncovered(img, regs, row_offset)
        return regs

    def _verify_by_cellmap(self, img: Image.Image, regs: list[RegionView],
                           row_offset: int = 0) -> list[RegionView]:
        """用逐格判色校验分块结果：整块每一格都判成"空"的，说明是误报（暗边/图标残影），丢掉。

        只丢"整块全空"这一种情况——真物品内部可能有个别格子判不出颜色（大图标、纯黑细节），
        那种情况必须保留。实测能去掉 1×1 的假灰框（价值 99 的白菜件会让对账差出 +99）。
        """
        from . import cellscan
        if self.grid is None or not regs:
            return regs
        try:
            colors = cellscan.cell_colors(img, self.grid, rows=VIEW_ROWS)
        except Exception:
            return regs
        keep: list[RegionView] = []
        for r in regs:
            if r.item:                     # 已认出具体物品：绝不动
                keep.append(r)
                continue
            hit = 0
            for y in range(r.y, r.y + r.rows):
                for x in range(r.x, r.x + r.cols):
                    yy = y - row_offset
                    if 0 <= yy < len(colors) and 0 <= x < len(colors[yy]) and colors[yy][x]:
                        hit += 1
            keep.append(r) if hit else None
        dropped = len(regs) - len(keep)
        if dropped:
            self.last_dropped = dropped
        return keep

    def _fill_uncovered(self, img: Image.Image, regs: list[RegionView],
                        row_offset: int = 0) -> list[RegionView]:
        """兜底：分块算法漏掉的彩色格，按 1×1 品质彩格补进来（坐标要加上页内偏移）。"""
        from . import cellscan
        if self.grid is None:
            return regs
        try:
            colors = cellscan.cell_colors(img, self.grid, rows=VIEW_ROWS)
            colored, gray = cellscan.uncovered_cells(colors, regs, rows=VIEW_ROWS,
                                                     y_offset=row_offset)
        except Exception:
            return regs
        for y, x, q in colored:
            regs.append(RegionView(y=y, x=x, rows=1, cols=1, quality=q,
                                   size_known=False, score=0.0, source="cellmap"))
        self.last_uncovered_gray = gray
        return regs

    def recognize_three_pages(self, pages: list[Image.Image]) -> list[RegionView]:
        """滚到顶/中/底三页拼成 25 行整仓再识别（跨页大件也能认全）。"""
        self.ensure_template_set(pages[0].size)
        if self.grid is None:
            self.calibrate(pages[0])
        items, _info = gr.recognize_pages(
            pages, self.db, min_match_score=self.s.min_match_score, grid=self.grid)
        return self._to_regions(items)

    # ---- 诊断 ----
    def describe_set(self) -> str:
        counts = self.db.set_counts()
        own, borrowed = self.db.active_info
        return (f"模板集 {self.db.active_set}（本套 {own} 张 / 借用 {borrowed} 张；"
                f"可用 {counts}）")

    def debug_grid(self, img: Image.Image) -> str:
        if self.grid is None:
            return "未标定"
        ox, oy, cs = self.grid
        return f"grid=({ox:.1f},{oy:.1f}) 格宽 {cs:.2f}px 缩放×{cs / gr.CELL_SIZE:.3f}"
