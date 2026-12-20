"""手动网格三连采样 + 固定切片直拼图（调试脚本，独立于正式运行）。

用管理员 PowerShell 在项目根目录运行（游戏须为 1920×1080 窗口化）：

    .venv\\Scripts\\python.exe scripts\\grid_sample_debug.py

行为：
1. 仅在检测到前台、未最小化、客户区恰为 1920×1080 的异环窗口，且当前为正常
   回合页（无弹层/出价面板/公示动画）时开始；不弹确认。
2. 预滚滚动条「中 → 底 → 顶」，再依次采样顶 → 中 → 底，最后点顶部收尾。
3. 固定切片直拼：顶 R1–R8、中 R9–R18、底 R19–R25，无重叠拼成 566×1410；
   直接调用生产 ``merge_grid_pages`` 做识别/对账，不另写一套参数或对齐逻辑。
4. 输出 ``01_top_sample.png`` / ``02_middle_sample.png`` / ``03_bottom_sample.png``、
   ``stitched.png``、带行号的 ``stitched_guides.png``、``meta.json``、``run.log``。
5. 保存完成后退出，不再操作游戏。

只点击网格滚动条并抓屏；不启动对局、不点开始、不出价、不用道具。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT: Path = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from nte_auction.agent import GameHand  # noqa: E402
from nte_auction.agent.layout import GridScrollTarget  # noqa: E402
from nte_auction.app.live_eye import LiveScreenObserver  # noqa: E402
from nte_auction.app.live_platform import is_process_elevated  # noqa: E402
from nte_auction.domain.enums import DispatchStatus, PageKind  # noqa: E402
from nte_auction.perception import LocatedWindow, find_game_window  # noqa: E402
from nte_auction.perception.grid import (  # noqa: E402
    GRID_CELL_SIZE,
    GRID_ROWS,
    GRID_SLICE_BOXES,
    GRID_SLICE_ROW_RANGES,
    GRID_STITCHED_BOX,
    GRID_VIEW_BOX,
    GridCaptureResult,
    merge_grid_pages,
)
from nte_auction.perception.hud import (  # noqa: E402
    ReadOnlyInterpreter,
    RoundDisplayMode,
    RoundOverlay,
)

_SCROLL_TARGETS: tuple[GridScrollTarget, ...] = (
    GridScrollTarget.TOP,
    GridScrollTarget.MIDDLE,
    GridScrollTarget.BOTTOM,
)
_SLICE_FILES: tuple[str, ...] = (
    "01_top_sample.png",
    "02_middle_sample.png",
    "03_bottom_sample.png",
)
_SLICE_ROLES: tuple[str, ...] = ("top", "middle", "bottom")
_STITCHED_SIZE: tuple[int, int] = (
    GRID_STITCHED_BOX[2] - GRID_STITCHED_BOX[0],
    GRID_STITCHED_BOX[3] - GRID_STITCHED_BOX[1],
)


class _RunLog:
    """同时写控制台与输出目录 run.log 的轻量日志。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle = path.open("a", encoding="utf-8")
        self._started = time.monotonic()

    def __call__(self, message: str) -> None:
        line = f"[{time.monotonic() - self._started:6.2f}s] {message}"
        print(line, flush=True)
        self._handle.write(line + "\n")
        self._handle.flush()

    def close(self) -> None:
        self._handle.close()


def _new_output_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    base = time.strftime("%Y%m%d-%H%M%S")
    target = root / base
    suffix = 1
    while target.exists():
        suffix += 1
        target = root / f"{base}-{suffix}"
    target.mkdir(parents=True)
    return target


def _wait_foreground(seconds: float, log: _RunLog) -> LocatedWindow | None:
    deadline = time.monotonic() + seconds
    announced = False
    while time.monotonic() < deadline:
        window = find_game_window()
        if window is not None and window.foreground and not window.minimized:
            log(
                f"检测到游戏在前台：client={window.client_rect.width}x"
                f"{window.client_rect.height}"
            )
            return window
        if not announced:
            log(
                "请切回异环窗口（正常回合页，不要打开仪器/出价/结算弹层），"
                f"保持前台；等待最多 {seconds:.0f}s……"
            )
            announced = True
        time.sleep(0.25)
    return None


def _load_font(size: int = 12) -> ImageFont.ImageFont:
    for name in ("arial.ttf", "msyh.ttc", "simhei.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _save_row_guides(stitched: Image.Image, target: Path) -> None:
    """保存带行号与淡色行界的检查图；不改变 stitched.png 本身。"""
    left, top = 50, 18
    canvas = Image.new(
        "RGB", (stitched.width + left + 8, stitched.height + top + 8), (24, 24, 24)
    )
    canvas.paste(stitched, (left, top))
    draw = ImageDraw.Draw(canvas)
    font = _load_font(11)
    labels_font = _load_font(10)
    for row in range(GRID_ROWS):
        y = top + int(round(row * GRID_CELL_SIZE))
        major = row % 5 == 0
        draw.line(
            [(left - 8, y), (left + stitched.width, y)],
            fill=(255, 96, 96) if major else (90, 155, 235),
            width=2 if major else 1,
        )
        center_y = top + int(round((row + 0.5) * GRID_CELL_SIZE))
        draw.text((4, center_y - 6), f"R{row + 1}", fill=(235, 245, 255), font=labels_font)
        if major:
            draw.text(
                (left + 4, center_y - 6),
                f"row {row + 1}",
                fill=(255, 220, 150),
                font=font,
            )
    y_end = top + int(round(GRID_ROWS * GRID_CELL_SIZE))
    draw.line([(left - 8, y_end), (left + stitched.width, y_end)], fill=(255, 96, 96), width=2)
    draw.text((4, y_end - 6), "end", fill=(235, 245, 255), font=labels_font)
    canvas.save(target)


def _capture_grid_frame(
    observer: LiveScreenObserver,
    *,
    frame_seq: int,
    batch_id: int,
    log: _RunLog,
    label: str,
) -> Any | None:
    """抓一张可信稳定网格帧；失败重试一次（与正式采样相同节奏）。"""
    for attempt in range(2):
        frame = observer.capture_stable(
            frame_id=frame_seq, batch_id=batch_id, roi=GRID_VIEW_BOX
        )
        if frame is not None and frame.quality.is_trustworthy:
            log(f"{label} 抓图成功：frame={frame.frame_id} grid_roi={GRID_VIEW_BOX}")
            return frame
        log(f"{label} 第 {attempt + 1} 次抓图失败：{observer.last_error or '网格区域不稳定'}")
        if attempt == 0:
            time.sleep(0.18)
    return None


def _grid_meta(result: GridCaptureResult) -> dict[str, Any]:
    recon = result.reconciliation
    return {
        "complete": result.complete,
        "verified": result.verified,
        "issues": list(result.issues),
        "reconciliation": {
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
        },
        "pages": [
            {
                "index": page.page_index,
                "role": page.role.value,
                "sampled_rows": list(page.sampled_rows),
                "frame_id": page.frame_id,
            }
            for page in result.pages
        ],
        "items": [
            {
                "row": item.pos.row if item.pos is not None else None,
                "col": item.pos.col if item.pos is not None else None,
                "shape": [item.shape.rows, item.shape.cols] if item.shape is not None else None,
                "quality": item.quality.value,
                "item_id": item.item_id,
                "value": item.value,
                "item_type": item.item_type.value,
            }
            for item in result.items
        ],
    }


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="异环网格三连采样 + 固定切片直拼图（手动调试脚本）")
    parser.add_argument(
        "--out-root",
        type=Path,
        default=ROOT / "data" / "debug_grid_manual",
        help="输出根目录（默认 data/debug_grid_manual）",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=120.0,
        help="等待游戏窗口进入前台的最长秒数（默认 120）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(list(sys.argv[1:] if argv is None else argv))
    out_dir = _new_output_dir(args.out_root.resolve())
    log = _RunLog(out_dir / "run.log")
    meta: dict[str, Any] = {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "sample_box": list(GRID_VIEW_BOX),
        "stitched_box": list(GRID_STITCHED_BOX),
        "stitched_size": list(_STITCHED_SIZE),
        "slices": [
            {
                "role": role,
                "rows_1based": [start + 1, stop],
                "crop_box": list(box),
            }
            for role, (start, stop), box in zip(
                _SLICE_ROLES, GRID_SLICE_ROW_RANGES, GRID_SLICE_BOXES, strict=True
            )
        ],
        "output_dir": str(out_dir),
        "receipts": {},
    }
    try:
        log(f"输出目录：{out_dir}")
        log(f"固定切片：顶 R1–R8 + 中 R9–R18 + 底 R19–R25 → {_STITCHED_SIZE[0]}×{_STITCHED_SIZE[1]}")
        if not is_process_elevated():
            log(
                "当前进程不是管理员权限；游戏若以管理员运行，输入会被 Windows 拒绝。"
                "请用管理员 PowerShell 运行本脚本；本次未发送任何输入。"
            )
            return 2
        if args.wait_seconds <= 0:
            log("--wait-seconds 必须大于 0")
            return 2
        window = _wait_foreground(args.wait_seconds, log)
        if window is None:
            log("等待超时：未检测到异环窗口在前台；未发送任何输入。")
            return 2
        if window.client_rect.width != 1920 or window.client_rect.height != 1080:
            log(
                "游戏客户区不是 1920×1080："
                f"实际 {window.client_rect.width}×{window.client_rect.height}；"
                "本程序只支持 1920×1080 窗口化，未发送任何输入。"
            )
            return 2

        interpreter = ReadOnlyInterpreter()
        observer = LiveScreenObserver(interpreter)
        log("读取当前页面（只读全图 OCR，约 4s；用于确认不误点其它页面）……")
        obs = observer.observe(frame_id=1, batch_id=1)
        if obs is None or not obs.frame.quality.is_trustworthy:
            log("当前画面未能稳定读取：" + (observer.last_error or "未知原因") + "；未发送任何输入。")
            return 2
        read = obs.read
        hud = read.round_hud
        meta["page"] = {
            "page": read.page.page.value,
            "round_no": read.page.round_no,
            "overlay": hud.overlay.value if hud is not None else None,
            "display_mode": hud.display_mode.value if hud is not None else None,
            "issues": list(read.issues),
        }
        log(
            f"当前页面：page={read.page.page.value} round={read.page.round_no} "
            f"overlay={meta['page']['overlay']} display_mode={meta['page']['display_mode']}"
        )
        if (
            read.page.page is not PageKind.AUCTION_ROUND
            or not 1 <= read.page.round_no <= 6
            or hud is None
            or hud.overlay is not RoundOverlay.NONE
            or hud.display_mode is not RoundDisplayMode.NORMAL
        ):
            log(
                "当前不是可采样的正常回合页（需要：正常回合页、无弹层、无公示动画）。"
                "请关闭出价面板/仪器窗口并等回合稳定后再运行；本次未发送任何输入。"
            )
            return 2
        round_no = read.page.round_no
        meta["round_no"] = round_no
        meta["hud"] = {
            "system_estimate": hud.system_estimate,
            "buff": hud.buff.value if hud.buff is not None else None,
            "venue": hud.venue.value if hud.venue is not None else None,
            "countdown_seconds": hud.countdown_seconds,
            "history_complete": hud.history_complete,
            "issues": list(hud.issues),
        }
        if hud.system_estimate <= 0:
            log("提示：当前估价未读到（system_estimate=0）；仍继续采样，仅影响对账。")

        hand = GameHand()
        binding = hand.bind_window()
        if not binding.ok:
            log(f"绑定游戏窗口失败：{binding.message}；未发送任何输入。")
            return 2
        log("窗口已绑定；开始采样（检测到前台后不等待确认）。")
        attempt_seq = 0

        def next_attempt(tag: str) -> str:
            nonlocal attempt_seq
            attempt_seq += 1
            return f"grid-sample-r{round_no}-a{attempt_seq:04d}-{tag}"

        def record_receipt(name: str, receipt: Any) -> bool:
            meta["receipts"][name] = {
                "status": receipt.dispatch_status.value,
                "target": receipt.target,
                "error": receipt.error,
            }
            log(
                f"{name}: status={receipt.dispatch_status.value}"
                + (f" error={receipt.error}" if receipt.error else "")
            )
            return receipt.dispatch_status is DispatchStatus.SENT

        pre_started = time.monotonic()
        pre_receipt = hand.flush_grid_scrollbar(next_attempt("flush-grid"))
        meta["pre_roll_elapsed_seconds"] = round(time.monotonic() - pre_started, 3)
        log(f"快速预滚（中→底→顶）耗时 {meta['pre_roll_elapsed_seconds']:.2f}s")
        if not record_receipt("pre_roll", pre_receipt):
            log("预滚没有确定发出，停止后续采样（未抓正式三页）。")
            return 1

        batch_id = 2
        frames: list[Any] = []
        frame_ids: list[int] = []
        for index, target in enumerate(_SCROLL_TARGETS, start=2):
            scroll_started = time.monotonic()
            receipt = hand.scroll_grid(next_attempt(f"scroll-{target.value}"), target)
            scroll_elapsed = time.monotonic() - scroll_started
            if not record_receipt(f"scroll_{target.value}", receipt):
                log(f"滚动到 {target.value} 没有确定发出；停止后续采样。")
                return 1
            frame = _capture_grid_frame(
                observer,
                frame_seq=index,
                batch_id=batch_id,
                log=log,
                label=f"{target.value}（滚动 {scroll_elapsed:.2f}s 后）",
            )
            if frame is None:
                log(f"{target.value} 未取得可信稳定网格帧；停止后续采样。")
                return 1
            frames.append(frame)
            frame_ids.append(frame.frame_id)
        meta["frame_ids"] = frame_ids

        top_sent = record_receipt(
            "return_top", hand.scroll_grid(next_attempt("return-top"), GridScrollTarget.TOP)
        )
        log(f"采样完成，回顶={top_sent}；开始固定切片直拼与识别（只读，不再发送输入）。")

        result = merge_grid_pages(
            [frame.image for frame in frames],
            system_estimate=hud.system_estimate,
            buff=hud.buff,
            round_no=round_no,
            frame_ids=frame_ids,
        )
        for filename, box, frame in zip(_SLICE_FILES, GRID_SLICE_BOXES, frames, strict=True):
            slice_image = frame.image.crop(box)
            slice_image.save(out_dir / filename)
            log(f"已保存固定切片：{filename}（{slice_image.width}×{slice_image.height}）")
        stitched = result.canvas.crop(GRID_STITCHED_BOX)
        stitched.save(out_dir / "stitched.png")
        _save_row_guides(stitched, out_dir / "stitched_guides.png")
        meta["grid"] = _grid_meta(result)
        meta["files"] = [*_SLICE_FILES, "stitched.png", "stitched_guides.png", "meta.json", "run.log"]
        (out_dir / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        log(
            f"固定切片直拼：{stitched.width}×{stitched.height}；识别/对账："
            f"items={len(result.items)} complete={result.complete} verified={result.verified} "
            f"status={result.reconciliation.status.value} delta={result.reconciliation.delta}"
        )
        if result.issues:
            log("网格 issues：" + "；".join(result.issues[:5]))
        if not top_sent:
            log("警告：顶部收尾点击未确认成功，请手动滚回网格顶部。")
            return 1
        log("完成：采样图与拼接图已保存，脚本退出，不再操作游戏。")
        return 0
    except KeyboardInterrupt:
        log("用户中断；脚本退出。")
        return 130
    except Exception as exc:
        log(f"脚本异常：{type(exc).__name__}: {exc}")
        return 1
    finally:
        try:
            if "meta" in locals() and not (out_dir / "meta.json").exists():
                (out_dir / "meta.json").write_text(
                    json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
                )
        except Exception:
            pass
        log.close()


if __name__ == "__main__":
    raise SystemExit(main())
