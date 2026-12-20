"""P3 感知夹具加载辅助（仅供测试与离线回放脚本复用）。

只有这些离线辅助会为旧夹具裁剪/缩放；生产帧路径 ``frame_from_image`` 不做
任何 resize/crop，必须恰好收到 1920×1080 的客户区图像。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from nte_auction.perception.frame import (
    Frame,
    FrameQuality,
    FrameSource,
    frame_from_image,
)

FIXTURES_DIR: Path = Path(__file__).resolve().parent / "fixtures"
NEW_SHOT_DIR: Path = FIXTURES_DIR / "new_shot"
OLD_SHOT_DIR: Path = FIXTURES_DIR / "screenshots" / "真实全屏截图"

# 当前版本 QQ 截图：1922×1112 = 1px 左边框 + 1920×1080 客户区 + 1px 右边框 + 31px 标题栏 + 1px 下边框。
NEW_SHOT_CLIENT_RECT: tuple[int, int, int, int] = (1, 31, 1921, 1111)
DESIGN_SIZE: tuple[int, int] = (1920, 1080)


def load_fixture_image(path: Path) -> Image.Image:
    """读取截图夹具并返回 1920×1080 RGB 客户区图（仅离线辅助允许裁剪/缩放）。

    - 1922×1112（QQ 窗口截图）：裁出 ``(1, 31, 1921, 1111)`` 客户区；
    - 2560×1440（旧全屏截图）：等比缩放到 1920×1080；
    - 1920×1080：已是客户区，直接转 RGB 返回；
    - 其它尺寸：显式抛 ``ValueError``，不猜客户区、不缩放。
    """
    source_path: Path = Path(path)
    with Image.open(source_path) as raw:
        raw.load()
        image: Image.Image = raw.convert("RGB")
    if image.size == (1922, 1112):
        return image.crop(NEW_SHOT_CLIENT_RECT)
    if image.size == (2560, 1440):
        return image.resize(DESIGN_SIZE, Image.Resampling.LANCZOS)
    if image.size == DESIGN_SIZE:
        return image
    raise ValueError(
        f"不支持的夹具尺寸 {image.width}×{image.height}（{source_path.name}）："
        "仅支持 1922×1112、2560×1440 或 1920×1080"
    )


def load_new_shot(name: str) -> Image.Image:
    """读取当前版本截图并裁出 1920×1080 客户区（RGB）。"""
    path: Path = NEW_SHOT_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"找不到新截图夹具：{path}")
    return load_fixture_image(path)


def load_old_shot(name: str) -> Image.Image:
    """读取旧 2560×1440 全屏截图并等比缩放到 1920×1080 基准（仅离线夹具）。"""
    path: Path = OLD_SHOT_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"找不到旧截图夹具：{path}")
    return load_fixture_image(path)


def _fixture_frame(
    image: Image.Image,
    *,
    frame_id: int,
    batch_id: int,
    captured_at: datetime | None,
    stable: bool,
) -> Frame:
    captured: datetime = (
        captured_at
        if captured_at is not None
        else datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    )
    return frame_from_image(
        image,
        frame_id=frame_id,
        batch_id=batch_id,
        captured_at=captured,
        quality=FrameQuality(
            window_ok=True,
            foreground=True,
            stable=stable,
            source=FrameSource.FILE,
        ),
    )


def load_fixture_frame(
    path: Path,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    stable: bool = True,
) -> Frame:
    """加载任意受支持布局的截图夹具为 ``Frame``（1920×1080 RGB，来源 FILE）。"""
    return _fixture_frame(
        load_fixture_image(path),
        frame_id=frame_id,
        batch_id=batch_id,
        captured_at=captured_at,
        stable=stable,
    )


def load_new_shot_frame(
    name: str,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    stable: bool = True,
) -> Frame:
    """加载当前版本截图为 ``Frame``（1920×1080 客户区；可带质量标记）。"""
    return _fixture_frame(
        load_new_shot(name),
        frame_id=frame_id,
        batch_id=batch_id,
        captured_at=captured_at,
        stable=stable,
    )


def load_old_shot_frame(
    name: str,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    stable: bool = True,
) -> Frame:
    """加载旧 2560×1440 全屏截图为 1920×1080 ``Frame``（仅离线夹具辅助缩放）。"""
    return _fixture_frame(
        load_old_shot(name),
        frame_id=frame_id,
        batch_id=batch_id,
        captured_at=captured_at,
        stable=stable,
    )


def list_new_shots() -> tuple[str, ...]:
    """按文件名排序列出当前版本截图名称。"""
    return tuple(sorted(path.name for path in NEW_SHOT_DIR.glob("*.png")))


def list_old_shots() -> tuple[str, ...]:
    """按文件名排序列出旧全屏截图名称。"""
    return tuple(sorted(path.name for path in OLD_SHOT_DIR.glob("*.png")))
