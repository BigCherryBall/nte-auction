# -*- coding: utf-8 -*-
"""坐标变换：1080p 基准坐标 ↔ 截图像素。**这里是"分辨率无关"的唯一实现点。**

游戏界面按 `s = min(客户区宽/1920, 客户区高/1080)` 等比缩放；平移量取决于画面怎么对齐
（16:9 无黑边时 tx=ty=0；16:10 / 4:3 / 超宽屏会有黑边或留白，居中/贴顶/贴底都可能）。
所以给出**多个候选变换**，由"能否解析出文字/能否认出物品"来选定，选定后缓存。

传入的 `w, h` 一直是**客户区**尺寸（screen.py 已经裁好），所以这里不需要显示器偏移。
"""

from __future__ import annotations

from PIL import Image

from .settings import BASE_H, BASE_W

Transform = tuple[float, float, float, float]      # (sx, sy, tx, ty)


def candidates(w: int, h: int) -> list[Transform]:
    """按可能性从高到低的候选变换。"""
    s = min(w / BASE_W, h / BASE_H)
    if s <= 0:
        return [(1.0, 1.0, 0.0, 0.0)]
    sx = w / BASE_W
    sy = h / BASE_H
    spare_x, spare_y = w - BASE_W * s, h - BASE_H * s
    out: list[Transform] = []
    # 1) 完全 16:9（最常见的全屏/无边框）：两轴同缩放、无平移
    if abs(sx - sy) < 0.005:
        out.append((sx, sy, 0.0, 0.0))
    # 2) 等比 + 各种对齐
    ys = [("center", spare_y / 2.0), ("top", 0.0), ("bottom", spare_y)]
    xs = [("center", spare_x / 2.0), ("left", 0.0), ("right", spare_x)]
    if spare_x < 2:
        xs = [("center", 0.0)]
    if spare_y < 2:
        ys = [("center", 0.0)]
    for _yn, ty in ys:
        for _xn, tx in xs:
            t = (s, s, tx, ty)
            if not any(abs(t[0] - o[0]) < 1e-6 and abs(t[2] - o[2]) < 1.0
                       and abs(t[3] - o[3]) < 1.0 for o in out):
                out.append(t)
    # 3) 两轴各自拉伸（老式 resize 全屏）
    out.append((sx, sy, 0.0, 0.0))
    return out


def box_to_px(box: tuple[int, int, int, int], tf: Transform,
              size: tuple[int, int]) -> tuple[int, int, int, int]:
    """1080p 基准坐标 (x0,y0,x1,y1) → 截图像素，并夹到图内。"""
    sx, sy, tx, ty = tf
    w, h = size
    x0 = int(round(box[0] * sx + tx))
    y0 = int(round(box[1] * sy + ty))
    x1 = int(round(box[2] * sx + tx))
    y1 = int(round(box[3] * sy + ty))
    x0, x1 = max(0, min(x0, w)), max(0, min(x1, w))
    y0, y1 = max(0, min(y0, h)), max(0, min(y1, h))
    return (x0, y0, x1, y1)


def crop(img: Image.Image, box: tuple[int, int, int, int], tf: Transform) -> Image.Image | None:
    x0, y0, x1, y1 = box_to_px(box, tf, img.size)
    if x1 - x0 < 6 or y1 - y0 < 6:
        return None
    return img.crop((x0, y0, x1, y1))


def scale_of(tf: Transform) -> float:
    """界面相对 1080p 的缩放倍数（用于判断 OCR 是否要放大、以及提示用户）。"""
    return min(tf[0], tf[1])


def grid_to_screen(grid: tuple[float, float, float], tf: Transform) -> tuple[float, float, float]:
    """1080p 基准下的网格标定 (ox, oy, cs) → 截图像素。"""
    sx, sy, tx, ty = tf
    ox, oy, cs = grid
    s = (sx + sy) / 2.0
    return (ox * sx + tx, oy * sy + ty, cs * s)


def screen_to_grid(grid_px: tuple[float, float, float], tf: Transform) -> tuple[float, float, float]:
    sx, sy, tx, ty = tf
    ox, oy, cs = grid_px
    s = (sx + sy) / 2.0
    return ((ox - tx) / sx, (oy - ty) / sy, cs / s)
