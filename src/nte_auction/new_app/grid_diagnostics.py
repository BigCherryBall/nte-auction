"""新中枢网格调试/失败诊断落盘。

沿用旧中枢的产物习惯（只作诊断，不参与识别/对账/出价；任何保存异常都不影响运行）：

- ``data/debug_grid/<token>-<tag>-r<round>-<UTC时间>/``：debug 模式每次网格合并都保存
  三页纯网格采样图（566×564 可视窗）、固定切片 ``stitched.png``（566×1409）、
  ``meta.json``（对账/识别条目/页信息）。
- ``data/logs/failures/<token>-<tag>-r<round>.json`` + ``-p1/p2/p3.png`` + HUD 帧：
  网格对账/完整性未通过时保存；``token`` 含 ``<run_id>-new_app``，与旧中枢
  ``<run_id>-eye`` 产物区分。

本模块不导入旧 ``app.live_*``/旧 ``automation``，只复用共享 ``perception`` 的
网格结果/序列化辅助。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from nte_auction.common.log import get_logger
from nte_auction.perception.frame import Frame
from nte_auction.perception.grid import (
    GRID_STITCHED_BOX,
    GRID_VIEW_BOX,
    GridCaptureResult,
    grid_item_debug_dict,
)

from .ports import RuntimeClockPort

_LOGGER = get_logger("new_app.grid_diagnostics")
_SAFE_TOKEN_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_token(run_id: str) -> str:
    token: str = _SAFE_TOKEN_RE.sub("_", f"{run_id}-new_app").strip("._")
    return token[:80] if token else "run-new_app"


def _reconciliation_payload(grid: GridCaptureResult) -> dict[str, object]:
    recon = grid.reconciliation
    return {
        "status": recon.status.value,
        "system_estimate": recon.system_estimate,
        "lower_bound": recon.lower_bound,
        "delta": recon.delta,
        "detail": recon.detail,
        "known_value": recon.known_value,
        "unknown_value": recon.unknown_value,
        "counted_items": recon.counted_items,
        "uncounted_items": recon.uncounted_items,
        "uncounted_reasons": list(recon.uncounted_reasons),
    }


def _pages_payload(
    frames: Sequence[Frame], grid: GridCaptureResult
) -> list[dict[str, object]]:
    pages: list[dict[str, object]] = []
    for index, page in enumerate(grid.pages):
        frame_id: int = page.frame_id
        if not page.has_frame_id and index < len(frames):
            frame_id = frames[index].frame_id
        pages.append(
            {
                "index": page.page_index,
                "role": page.role.value,
                "sampled_rows": list(page.sampled_rows),
                "frame_id": frame_id,
            }
        )
    return pages


class GridDiagnostics:
    """按需把网格采样/失败证据写入 data；所有方法都是 best-effort。"""

    _run_id: str
    _grid_debug_dir: Path | None
    _failure_dir: Path | None
    _clock: RuntimeClockPort | None

    def __init__(
        self,
        *,
        run_id: str,
        grid_debug_dir: Path | None,
        failure_dir: Path | None,
        clock: RuntimeClockPort | None = None,
    ) -> None:
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id 必须是非空 str")
        for label, path in (
            ("grid_debug_dir", grid_debug_dir),
            ("failure_dir", failure_dir),
        ):
            if path is not None and not isinstance(path, Path):
                raise TypeError(f"{label} 必须是 Path 或 None")
        if clock is not None and not isinstance(clock, RuntimeClockPort):
            raise TypeError("clock 必须是 RuntimeClockPort 或 None")
        self._run_id = run_id
        self._grid_debug_dir = grid_debug_dir
        self._failure_dir = failure_dir
        self._clock = clock

    def _utc_now(self) -> datetime:
        if self._clock is not None:
            return self._clock.utc_now()
        return datetime.now(timezone.utc)

    def record_merged(
        self,
        frames: Sequence[Frame],
        grid: GridCaptureResult,
        *,
        base_frame: Frame | None,
        tag: str,
        round_no: int,
        system_estimate: int,
        buff: str,
    ) -> None:
        """debug 模式每次采样落调试图；未通过对账/完整性时再落失败诊断。"""
        if self._grid_debug_dir is not None:
            self.save_debug(
                frames,
                grid,
                base_frame=base_frame,
                tag=tag,
                round_no=round_no,
                system_estimate=system_estimate,
                buff=buff,
            )
        if not grid.verified or not grid.complete:
            self.save_failure(
                frames,
                grid,
                base_frame=base_frame,
                tag=tag,
                round_no=round_no,
                system_estimate=system_estimate,
                buff=buff,
            )

    def save_debug(
        self,
        frames: Sequence[Frame],
        grid: GridCaptureResult,
        *,
        base_frame: Frame | None,
        tag: str,
        round_no: int,
        system_estimate: int,
        buff: str,
    ) -> Path | None:
        """保存三页纯网格采样图 + stitched.png + meta.json（仅 debug 模式调用）。"""
        directory: Path | None = self._grid_debug_dir
        if directory is None:
            return None
        try:
            timestamp = self._utc_now().strftime("%Y%m%d-%H%M%S")
            stamp: str = f"{_safe_token(self._run_id)}-{tag}-r{round_no}-{timestamp}"
            target_dir: Path = directory / stamp
            suffix: int = 1
            while target_dir.exists():
                suffix += 1
                target_dir = directory / f"{stamp}-{suffix}"
            target_dir.mkdir(parents=True, exist_ok=True)

            sample_box: tuple[int, int, int, int] = GRID_VIEW_BOX
            stitched_box: tuple[int, int, int, int] = GRID_STITCHED_BOX
            for index, (frame, page) in enumerate(
                zip(frames, grid.pages, strict=True), start=1
            ):
                frame.image.crop(sample_box).save(
                    target_dir / f"{index:02d}_{page.role.value}_grid.png"
                )
            stitched: Image.Image | None = None
            if grid.canvas is not None:
                stitched = grid.canvas.crop(stitched_box)
                stitched.save(target_dir / "stitched.png")
            payload: dict[str, object] = {
                "tag": tag,
                "round_no": round_no,
                "base_frame_id": base_frame.frame_id if base_frame is not None else 0,
                "frame_ids": [frame.frame_id for frame in frames],
                "batch_id": frames[0].batch_id if frames else 0,
                "sample_box": list(sample_box),
                "stitched_box": list(stitched_box),
                "sample_size": (
                    [stitched.width, stitched.height]
                    if stitched is not None
                    else [0, 0]
                ),
                "system_estimate": system_estimate,
                "buff": buff,
                "complete": grid.complete,
                "verified": grid.verified,
                "issues": list(grid.issues),
                "reconciliation": _reconciliation_payload(grid),
                "pages": _pages_payload(frames, grid),
                "items": [grid_item_debug_dict(item) for item in grid.items],
            }
            (target_dir / "meta.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            _LOGGER.info(
                "调试模式：已保存网格采样与拼接图 %s（%sx%s，rows=%s）",
                target_dir,
                stitched.width if stitched is not None else 0,
                stitched.height if stitched is not None else 0,
                [list(page.sampled_rows) for page in grid.pages],
            )
            return target_dir
        except Exception:
            _LOGGER.exception("保存网格调试图失败（不影响运行）")
            return None

    def save_failure(
        self,
        frames: Sequence[Frame],
        grid: GridCaptureResult,
        *,
        base_frame: Frame | None,
        tag: str,
        round_no: int,
        system_estimate: int,
        buff: str,
    ) -> None:
        """保存失败三页原图 + HUD 帧 + 识别/对账 JSON（best-effort）。"""
        directory: Path | None = self._failure_dir
        if directory is None:
            return
        try:
            directory.mkdir(parents=True, exist_ok=True)
            token: str = _safe_token(self._run_id)
            stamp: str = f"{token}-{tag}-r{round_no}"
            for index, frame in enumerate(frames, start=1):
                frame.image.save(directory / f"{stamp}-p{index}.png")
            if base_frame is not None:
                base_frame.image.save(
                    directory
                    / f"{token}-f{base_frame.frame_id:05d}-{tag}.png"
                )
            payload: dict[str, object] = {
                "tag": tag,
                "round_no": round_no,
                "system_estimate": system_estimate,
                "buff": buff,
                "complete": grid.complete,
                "verified": grid.verified,
                "issues": list(grid.issues),
                "reconciliation": _reconciliation_payload(grid),
                "items": [grid_item_debug_dict(item) for item in grid.items],
            }
            (directory / f"{stamp}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            _LOGGER.warning(
                "已保存网格失败诊断：%s；uncounted=%s；items=%s；issues=%s",
                directory / stamp,
                list(grid.reconciliation.uncounted_reasons),
                len(grid.items),
                list(grid.issues),
            )
        except Exception:
            _LOGGER.exception("保存网格失败诊断失败（不影响运行）")


__all__: list[str] = ["GridDiagnostics"]
