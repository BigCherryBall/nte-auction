# -*- coding: utf-8 -*-
"""感知层诊断工具：把"当前画面/一张截图能读到什么"全打出来。**不开 UI、不喂模型**（除非 --recommend）。

用法：
    python tools/probe.py                              # 实时截游戏窗口
    python tools/probe.py --image tests/fixtures/screenshots/对局2-第二回合.png   # 离线跑一张图
    python tools/probe.py --image tests/fixtures/screenshots/对局2-第二回合.png --draw out.png
    python tools/probe.py --image tests/fixtures/screenshots/对局2-第二回合.png --ocr
    python tools/probe.py --image tests/fixtures/screenshots/对局2-第二回合.png --recommend
    python tools/probe.py --players                    # 顺带读左侧玩家列表
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from PIL import Image, ImageDraw                      # noqa: E402

from nte_auction.perception.hud import Hud
from nte_auction.perception.settings import Settings
from nte_auction.perception.vision import Vision


def load_image(args, s: Settings) -> tuple[Image.Image, str]:
    if args.image:
        p = Path(args.image)
        img = Image.open(p).convert("RGB")
        note = f"文件 {p.name} {img.size}"
    else:
        from nte_auction.perception import screen
        img, rect, note = screen.grab_window()
        note = f"{note} {rect}"
    if not args.no_normalize and bool(s.values.get("normalize", True)) and args.image:
        from nte_auction.perception import screen as sc
        tgt = tuple(s.values.get("normalize_target") or (1920, 1080))
        img2, tf = sc.normalize(img, tgt, str(s.values.get("normalize_resample", "LANCZOS")))
        note += f" → 归一化 {img2.size}（插值 {s.values.get('normalize_resample')}，"
        note += f"缩放 {tf[0]:.3f}，偏移 {tf[1]:.0f},{tf[2]:.0f}）"
        img = img2
    return img, note


def draw(img: Image.Image, v: Vision, regs) -> Image.Image:
    out = img.copy()
    d = ImageDraw.Draw(out)
    if v.grid:
        ox, oy, cs = v.grid
        for r in range(26):
            y = oy + r * cs
            if y > out.height:
                break
            d.line([(ox, y), (min(out.width, ox + 10 * cs), y)], fill=(0, 255, 0), width=1)
            d.text((max(0, ox - 24), y - 4), str(r), fill=(0, 255, 0))
        for c in range(11):
            x = ox + c * cs
            if x > out.width:
                break
            d.line([(x, oy), (x, min(out.height, oy + 25 * cs))], fill=(0, 200, 255), width=1)
            d.text((x + 2, max(0, oy - 14)), str(c), fill=(0, 200, 255))
        for reg in regs:
            x0, y0 = ox + reg.x * cs, oy + reg.y * cs
            x1, y1 = x0 + reg.cols * cs, y0 + reg.rows * cs
            color = (255, 0, 255) if reg.item else ((255, 180, 0) if reg.quality else (150, 150, 150))
            d.rectangle([x0, y0, x1, y1], outline=color, width=2)
            tag = reg.item or reg.quality or "?"
            d.text((x0 + 4, y0 + 4), f"{tag} {reg.rows}x{reg.cols}", fill=(255, 255, 0))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image")
    ap.add_argument("--draw")
    ap.add_argument("--ocr", action="store_true", help="打印 OCR 区域原文")
    ap.add_argument("--players", action="store_true", help="读左侧玩家列表")
    ap.add_argument("--recommend", action="store_true", help="跑一遍模型")
    ap.add_argument("--no-ocr", action="store_true", help="完全不加载 OCR（只测网格识别）")
    ap.add_argument("--no-normalize", action="store_true", help="不做 1080p 归一化（测老路径）")
    args = ap.parse_args()

    s = Settings.load()
    img, note = load_image(args, s)
    print(f"图像：{note}")

    t0 = time.time()
    v = Vision(s)
    info = v.calibrate(img, force=True)
    print(f"标定 {time.time() - t0:.2f}s：{v.debug_grid(img)}  confident={info.get('confident')} "
          f"score={info.get('score')} mode={info.get('mode')}")
    print("模板：" + v.describe_set())

    t0 = time.time()
    regs = v.recognize_view(img, row_offset=0)
    print(f"识别 {time.time() - t0:.2f}s → {len(regs)} 块")
    for r in sorted(regs, key=lambda r: (r.y, r.x)):
        print(f"   ({r.y:2d},{r.x}) {r.rows}×{r.cols}  品质={r.quality or '?':4s} "
              f"物品={r.item or '—':12s} score={r.score:.2f}"
              + ("  [截断]" if r.truncated else "") + ("" if r.size_known else "  [无轮廓]"))
    if v.degraded_items:
        print("⚠ 有认出的名字没映射到图鉴：", v.degraded_items[:8])

    hud = Hud(s)
    if not args.no_ocr:
        t0 = time.time()
        ok = hud.try_load()
        print(f"OCR {'就绪' if ok else '不可用：' + str(hud.ocr_error)}  {time.time() - t0:.2f}s")
        if ok:
            t0 = time.time()
            snap = hud.read_full(img)
            print(f"HUD {time.time() - t0:.2f}s → {snap.summary()}")
            if args.ocr:
                for k, lines in snap.raw.items():
                    print(f"   [{k}] {lines}")
            if args.players:
                t0 = time.time()
                rows = hud.read_players(img, snap.tf)
                print(f"玩家列表 {time.time() - t0:.2f}s")
                for p in rows:
                    print(f"   座{p.seat} {'★我' if p.is_me else '   '} {p.name:8s} "
                          f"slots={p.slots} bids={p.bids} ranks={p.ranks}")

    if args.draw:
        out = draw(img, v, regs)
        out.save(args.draw)
        print("已输出标注图：", args.draw)

    if args.recommend:
        from nte_auction.agent.runtime import MatchRuntime
        rt = MatchRuntime(s, log=print)
        t0 = time.time()
        rt.capture(img=img)
        print(f"模型端到端 {time.time() - t0:.2f}s → phase={rt.status.phase}")
        for text, _style in rt.status.as_lines():
            print("   " + text)
        print("网格视图：")
        print(rt.grid.ascii())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
