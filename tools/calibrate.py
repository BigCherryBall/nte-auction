# -*- coding: utf-8 -*-
"""标定工具：把网格标定结果写进 runtime/calibration.json，并输出一张标注图供人眼核对。

用法：
    python tools/calibrate.py                       # 截当前游戏窗口标定
    python tools/calibrate.py --image tests/fixtures/screenshots/对局2-第二回合.png   # 用一张截图标定
    python tools/calibrate.py --image x --save      # 认可结果，写入 calibration.json
    python tools/calibrate.py --regions             # 顺带把各 OCR 区域也画出来

**为什么需要它**：网格标定在"画面里几乎没物品"时不可靠（格缝对比度太低），
这时用一张结算画面（整仓全揭示）或物品多的画面标定一次、存下来，后面一直复用。
换成别的分辨率/窗口大小后重新跑一次即可 —— 坐标全部按客户区比例换算，不写死分辨率。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw                              # noqa: E402

from nte_auction.perception import layout
from nte_auction.perception.settings import CALIBRATION, RUNTIME, Settings
from nte_auction.perception.vision import Vision


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", help="用截图文件标定（不给就截当前游戏窗口）")
    ap.add_argument("--save", action="store_true", help="把标定结果写入 calibration.json")
    ap.add_argument("--regions", action="store_true", help="同时画出 OCR 区域")
    ap.add_argument("--out", default=str(RUNTIME / "calibrate"), help="标注图输出目录")
    args = ap.parse_args()

    s = Settings.load()
    if args.image:
        img = Image.open(args.image).convert("RGB")
        src = args.image
    else:
        from nte_auction.perception import screen
        img, rect, note = screen.grab_window(titles=s.window_titles)
        src = f"实时截图 {note} {rect}"
    print(f"图像：{src}  尺寸 {img.size}")

    v = Vision(s)
    info = v.calibrate(img, force=True)
    print("标定：", {k: (round(x, 2) if isinstance(x, float) else x) for k, x in info.items()})
    print("     ", v.debug_grid(img))
    print("     ", v.describe_set())
    if not info.get("confident"):
        print("⚠ 标定置信度偏低（画面里格缝太少）。建议用「物品多」或「结算画面」的截图再标一次。")

    out = img.copy()
    d = ImageDraw.Draw(out)
    tf = layout.candidates(*img.size)[0]
    if args.regions:
        for name, box in s.regions.items():
            x0, y0, x1, y1 = layout.box_to_px(box, tf, img.size)
            d.rectangle([x0, y0, x1, y1], outline=(0, 255, 120), width=2)
            d.text((x0 + 3, max(0, y0 - 12)), name, fill=(0, 255, 120))
    if v.grid:
        ox, oy, cs = v.grid
        for r in range(26):
            y = oy + r * cs
            if y > out.height:
                break
            d.line([(ox, y), (min(out.width, ox + 10 * cs), y)], fill=(0, 200, 255), width=1)
        for c in range(11):
            x = ox + c * cs
            if x > out.width:
                break
            d.line([(x, oy), (x, min(out.height, oy + 25 * cs))], fill=(0, 200, 255), width=1)
    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    dst = outdir / "grid_check.png"
    out.save(dst)
    print("标注图：", dst)

    if args.save:
        s.grid = v.grid
        p = s.save()
        print(f"已保存标定 → {p}（当前 grid={s.grid}）")
    else:
        print(f"（未保存；确认标注图没问题后加 --save 写入 {CALIBRATION}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
