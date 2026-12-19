"""P3 感知夹具加载辅助（仅供测试与离线回放脚本复用）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from nte_auction.perception.frame import (
    Frame,
    FrameQuality,
    FrameSource,
    PixelRect,
    load_frame_file,
)

FIXTURES_DIR: Path = Path(__file__).resolve().parent / "fixtures"
NEW_SHOT_DIR: Path = FIXTURES_DIR / "new_shot"
OLD_SHOT_DIR: Path = FIXTURES_DIR / "screenshots" / "真实全屏截图"

# 当前版本 QQ 截图：1922×1112 = 1px 左边框 + 1920×1080 客户区 + 1px 右边框 + 31px 标题栏 + 1px 下边框。
NEW_SHOT_CLIENT_RECT: tuple[int, int, int, int] = (1, 31, 1921, 1111)
DESIGN_SIZE: tuple[int, int] = (1920, 1080)


def load_new_shot(name: str) -> Image.Image:
    """读取当前版本截图并裁出 1920×1080 客户区（RGB）。"""
    path: Path = NEW_SHOT_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"找不到新截图夹具：{path}")
    image: Image.Image = Image.open(path).convert("RGB")
    if image.size != (1922, 1112):
        raise ValueError(f"新截图 {name} 尺寸应为 1922×1112，实际 {image.size}")
    return image.crop(NEW_SHOT_CLIENT_RECT)


def load_old_shot(name: str) -> Image.Image:
    """读取旧 2560×1440 全屏截图并等比缩放到 1920×1080 基准。"""
    path: Path = OLD_SHOT_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"找不到旧截图夹具：{path}")
    image: Image.Image = Image.open(path).convert("RGB")
    if image.size != (2560, 1440):
        raise ValueError(f"旧截图 {name} 尺寸应为 2560×1440，实际 {image.size}")
    return image.resize(DESIGN_SIZE, Image.Resampling.LANCZOS)


def load_new_shot_frame(
    name: str,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    stable: bool = True,
) -> Frame:
    """加载当前版本截图为 ``Frame``（1920×1080 客户区；可带质量标记）。"""
    captured: datetime = (
        captured_at
        if captured_at is not None
        else datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    )
    return load_frame_file(
        NEW_SHOT_DIR / name,
        PixelRect(1, 31, 1920, 1080),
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


def load_old_shot_frame(
    name: str,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    stable: bool = True,
) -> Frame:
    """加载旧 2560×1440 全屏截图为归一化 ``Frame``。"""
    captured: datetime = (
        captured_at
        if captured_at is not None
        else datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    )
    return load_frame_file(
        OLD_SHOT_DIR / name,
        PixelRect(0, 0, 2560, 1440),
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


def list_new_shots() -> tuple[str, ...]:
    """按文件名排序列出当前版本截图名称。"""
    return tuple(sorted(path.name for path in NEW_SHOT_DIR.glob("*.png")))


def list_old_shots() -> tuple[str, ...]:
    """按文件名排序列出旧全屏截图名称。"""
    return tuple(sorted(path.name for path in OLD_SHOT_DIR.glob("*.png")))
