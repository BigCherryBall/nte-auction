"""新中枢稳定抓屏使用的纯图像稳定性判定。

从当前版本已验证的抓屏稳定性口径独立实现到 ``new_app`` 中（不依赖旧
``app.live_eye``/旧神经中枢）：

- 普通整帧：两帧逐通道平均绝对差 ≤0.75/255；
- 网格 ROI：允许已揭示藏品的轮廓微光，但拒绝真实滚动、换页、白斑或全局
  亮度变化；判据是原差 ≤6.0、存在 ≥1px 平移使匹配明显更优（原位差
  ≤ 最佳非零位移匹配×0.75），且 ≥90% 差异能量集中在强梯度边缘带 2px 带内、
  带外平均差 ≤0.20。

本模块只做纯计算：不抓屏、不 OCR、不发送输入。
"""

from __future__ import annotations

from PIL import Image, ImageChops, ImageStat

MEAN_ABS_DIFF_STABLE_THRESHOLD: float = 0.75
"""整帧稳定阈值（逐通道平均绝对像素差，0..255）。"""

_GRID_MAX_SHIFT_PX: int = 3
_GRID_SHIMMER_MAX_MEAN_ABS_DIFF: float = 6.0
_GRID_ZERO_SHIFT_MAX_RATIO: float = 0.75
_GRID_EDGE_GRADIENT: float = 32.0
_GRID_EDGE_BAND_RADIUS: int = 2
_GRID_EDGE_ENERGY_MIN: float = 0.90
_GRID_OUTSIDE_EDGE_MAD_MAX: float = 0.20


def mean_abs_image_difference(first: Image.Image, second: Image.Image) -> float:
    """两帧逐通道平均绝对像素差（0..255）；尺寸/模式不一致视为最大差异。"""
    if first.size != second.size or first.mode != second.mode:
        return 255.0
    difference: Image.Image = ImageChops.difference(first, second)
    means: list[float] = ImageStat.Stat(difference).mean
    if not means:
        return 255.0
    return sum(means) / len(means)


def _shifted_mean_abs_image_difference(
    first: Image.Image,
    second: Image.Image,
    dx: int,
    dy: int,
) -> float:
    """``first`` 平移 (dx,dy) 后与 ``second`` 在重叠区逐通道平均绝对差。"""
    if first.size != second.size or first.mode != second.mode:
        return 255.0
    width: int
    height: int
    width, height = first.size
    left: int = max(0, dx)
    top: int = max(0, dy)
    right: int = min(width, width + dx)
    bottom: int = min(height, height + dy)
    if right <= left or bottom <= top:
        return 255.0
    aligned_first: Image.Image = first.crop(
        (left - dx, top - dy, right - dx, bottom - dy)
    )
    aligned_second: Image.Image = second.crop((left, top, right, bottom))
    return mean_abs_image_difference(aligned_first, aligned_second)


def _outline_localized_change(
    first_image: Image.Image,
    second_image: Image.Image,
) -> tuple[float, float]:
    """返回（强梯度边缘带内差异能量占比，边缘带外逐通道平均绝对差）。

    轮廓微光只改变已有藏品边界的亮度：差异能量集中在强梯度边缘附近，图案
    内部、空格与网格线几乎不变。换回合、白斑或全局亮度变化不满足局域性。
    """
    import cv2
    import numpy as np

    first: np.ndarray = np.asarray(first_image, dtype=np.uint8)
    second: np.ndarray = np.asarray(second_image, dtype=np.uint8)
    absolute: np.ndarray = np.abs(
        first.astype(np.int16) - second.astype(np.int16)
    ).astype(np.float32)
    total: float = float(absolute.sum())
    if total <= 0.0:
        return (1.0, 0.0)
    first_gray: np.ndarray = cv2.cvtColor(first, cv2.COLOR_RGB2GRAY).astype(
        np.float32
    )
    second_gray: np.ndarray = cv2.cvtColor(second, cv2.COLOR_RGB2GRAY).astype(
        np.float32
    )
    first_gradient: np.ndarray = cv2.magnitude(
        cv2.Sobel(first_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(first_gray, cv2.CV_32F, 0, 1, ksize=3),
    )
    second_gradient: np.ndarray = cv2.magnitude(
        cv2.Sobel(second_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(second_gray, cv2.CV_32F, 0, 1, ksize=3),
    )
    strong_edges: np.ndarray = (
        np.maximum(first_gradient, second_gradient) > _GRID_EDGE_GRADIENT
    )
    radius: int = _GRID_EDGE_BAND_RADIUS
    kernel: np.ndarray = np.ones(
        (radius * 2 + 1, radius * 2 + 1), dtype=np.uint8
    )
    edge_band: np.ndarray = (
        cv2.dilate(strong_edges.astype(np.uint8), kernel) > 0
    )
    inside_energy: float = float(absolute[edge_band].sum())
    outside: np.ndarray = ~edge_band
    outside_mean: float = (
        float(absolute[outside].mean()) if bool(outside.any()) else 0.0
    )
    return (inside_energy / total, outside_mean)


def grid_roi_is_stable(first_image: Image.Image, second_image: Image.Image) -> bool:
    """判断两帧网格 ROI 是否无位移；允许已揭示轮廓的亮度微光。"""
    raw_diff: float = mean_abs_image_difference(first_image, second_image)
    if raw_diff <= MEAN_ABS_DIFF_STABLE_THRESHOLD:
        return True
    best_diff: float = 255.0
    for dy in range(-_GRID_MAX_SHIFT_PX, _GRID_MAX_SHIFT_PX + 1):
        for dx in range(-_GRID_MAX_SHIFT_PX, _GRID_MAX_SHIFT_PX + 1):
            if dx == 0 and dy == 0:
                continue
            shifted_diff: float = _shifted_mean_abs_image_difference(
                first_image, second_image, dx, dy
            )
            if shifted_diff < best_diff:
                best_diff = shifted_diff
    edge_energy_fraction: float
    outside_edge_mad: float
    edge_energy_fraction, outside_edge_mad = _outline_localized_change(
        first_image, second_image
    )
    return (
        raw_diff <= _GRID_SHIMMER_MAX_MEAN_ABS_DIFF
        and best_diff > 0.0
        and raw_diff <= best_diff * _GRID_ZERO_SHIFT_MAX_RATIO
        and edge_energy_fraction >= _GRID_EDGE_ENERGY_MIN
        and outside_edge_mad <= _GRID_OUTSIDE_EDGE_MAD_MAX
    )


__all__: list[str] = [
    "MEAN_ABS_DIFF_STABLE_THRESHOLD",
    "grid_roi_is_stable",
    "mean_abs_image_difference",
]
