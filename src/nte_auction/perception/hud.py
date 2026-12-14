# -*- coding: utf-8 -*-
"""画面文字（HUD）读取：回合 / 场地条件 / 货箱 / 当前估价 / 我的资产 / 情报窗口 / 玩家列表 / 结算。

区域坐标全部是"1080p 客户区"口径（settings.REGIONS），按实际客户区换算 —— 换分辨率不用改代码。
OCR 引擎用 vendor/ocr.py（RapidOCR，纯 pip、离线）。

设计原则：**能读到就返回，读不到就 None，绝不猜**。上层（agent）遇到 None 会提示手动补录，
或者用上一次的值。宁可少一条信息，也不要给模型喂一条错的。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

from . import layout
from .settings import Settings
from .vendor import ocr as vendor_ocr

# ---- 数值解析 ----
_FW = str.maketrans("０１２３４５６７８９．，", "0123456789.,")
_CONFUSED = {"l": "1", "I": "1", "|": "1", "!": "1", "o": "0", "O": "0"}


def _fast_texts(res) -> list[str]:
    """把"关掉检测"时的识别结果整理成文字列表（新旧两版 rapidocr 返回格式不同）。"""
    if res is None:
        return []
    txts = getattr(res, "txts", None)          # 新版 rapidocr 3.x 返回 TextRecOutput
    if txts is not None:
        return [str(t) for t in txts if str(t).strip()]
    if not res:
        return []
    out: list[str] = []
    try:
        for item in res:
            if isinstance(item, (list, tuple)) and item:
                out.append(str(item[0]))
            else:
                out.append(str(item))
    except TypeError:
        return []
    return [t for t in out if t.strip()]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).translate(_FW)


def parse_money(texts) -> int | None:
    """从一行文字里取金额。支持 229,841,303 / 229841303 / 700K / 1.25M / 12.5万。"""
    t = _norm("".join(texts) if isinstance(texts, (list, tuple)) else texts)
    if not t:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*([KkMmWw万亿])", t)
    if m:
        v = float(m.group(1))
        unit = m.group(2).upper()
        mult = {"K": 1_000, "M": 1_000_000, "W": 10_000}.get(unit)
        if unit in ("万", "亿"):
            mult = 10_000 if unit == "万" else 100_000_000
        if mult:
            return int(round(v * mult))
    for cand in re.findall(r"\d[\d,]*(?:\.\d+)?", t):
        digits = cand.replace(",", "")
        # 千分位被 OCR 读成别的字符时（1,234,999 -> 1.234.999）也认
        if re.fullmatch(r"\d+(?:\.\d+)?", digits):
            if "." in digits:
                continue
            if len(digits) >= 2:
                return int(digits)
    return None


def parse_money_grouped(texts) -> int | None:
    """严格版：必须是带千分位的 1,234,567 形式（用于「当前估价」这种必须精确的读数）。"""
    t = _norm("".join(texts) if isinstance(texts, (list, tuple)) else texts)
    m = re.search(r"\d{1,3}(?:[,.\s]\d{3})+", t)
    if m:
        digits = re.sub(r"\D", "", m.group(0))
        if 3 <= len(digits) <= 9:
            return int(digits)
    m = re.search(r"(?<!\d)(\d{4,9})(?!\d)", t)
    if m:
        return int(m.group(1))
    return None


def parse_round(texts) -> int | None:
    t = _norm("".join(texts) if isinstance(texts, (list, tuple)) else texts)
    m = re.search(r"第\s*([1-6一二三四五六])\s*回合", t)
    if m:
        g = m.group(1)
        return int({"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}.get(g, g))
    return None


def parse_ended(texts) -> bool:
    t = _norm("".join(texts) if isinstance(texts, (list, tuple)) else texts)
    return "竞拍结束" in t or "竞拍結束" in t


def parse_condition(texts) -> str | None:
    """场地条件。OCR 常把感叹号吃掉，这里用关键词 + 感叹号计数。"""
    t = _norm("".join(texts) if isinstance(texts, (list, tuple)) else texts)
    if not t:
        return None
    if "闪耀" in t:
        return "闪耀之心"
    if "福利" in t:
        return "福利多多"
    if "情报" in t:
        return "一首情报"
    if "天黑" in t:
        return "天黑了"
    if "加倍" in t:
        n = len(re.findall(r"[!！]", t[t.index("加倍"):]))
        return "加倍！！！" if n >= 2 else "加倍！"
    if "标准" in t:
        return "标准对局"
    return None


def parse_crate(texts) -> tuple[str | None, str | None]:
    """货箱 → (箱名, 会场)。规则同达芙（容器字定会场）。"""
    t = _norm("".join(texts) if isinstance(texts, (list, tuple)) else texts)
    if not t:
        return None, None
    venue = None
    if "保险箱" in t or "保险" in t:
        venue = "真珠场"
    elif "宝箱" in t:
        venue = "珊瑚场"
    elif "包裹" in t:
        venue = "海贝场"
    key = None
    for k in ("完整", "璀璨", "精工", "奇趣", "古典", "锈蚀", "螺钿", "琉璃", "美食",
              "机械", "皮制", "实木", "浸水", "破损", "无名"):
        if k in t:
            key = k
            break
    if key is None:
        return None, venue
    if venue == "真珠场":
        return f"{key}的保险箱", venue
    if venue == "珊瑚场":
        return f"{key}宝箱", venue
    if venue == "海贝场":
        return f"{key}的包裹", venue
    return key, venue


_TIER_CH = {"紫": "紫色", "金": "金色", "蓝": "蓝色", "红": "红色", "绿": "绿色", "白": "白色"}


def parse_intel(lines) -> dict[str, int]:
    """情报窗口的每一行 → 与 observe.intel_to_observations 对齐的 key。"""
    out: dict[str, int] = {}
    for raw in lines:
        t = _norm(raw)
        if not t:
            continue
        # 「本局内所有藏品/某品质藏品的总件数为 N 件」
        m = re.search(r"([紫金蓝红绿白])[色，、和]*.*品质藏品.*总件数为(\d+)", t)
        if m:
            out["set_count:紫色,金色,红色"] = int(m.group(2))
            continue
        if re.search(r"总件数为(\d+)", t) and "品质" not in t:
            out["total"] = int(re.search(r"总件数为(\d+)", t).group(1))
            continue
        # 「本局内所有藏品所占格数为 N」
        m = re.search(r"所占格数为(\d+)", t) or re.search(r"总格数(?:为)?(\d+)", t)
        if m:
            q = re.search(r"([紫金蓝红绿白])色品质", t)
            if q:
                out[f"tier_cells:{_TIER_CH[q.group(1)]}"] = int(m.group(1))
            else:
                out["total_cells"] = int(m.group(1))
            continue
        # 「本局内所有 X 品质藏品的总数量为 N 件」
        m = re.search(r"([紫金蓝红绿白])色品质(?:\S*?)数量为(\d+)", t)
        if m:
            out[f"tier_count:{_TIER_CH[m.group(1)]}"] = int(m.group(2))
            continue
        # 「本局内所有 X 品质藏品的平均价值为 N」
        m = re.search(r"([紫金蓝红绿白])色品质(?:\S*?)平均价值为([\d,\.]+)", t)
        if m:
            v = parse_money(m.group(2))
            if v is not None:
                out[f"tier_avg:{_TIER_CH[m.group(1)]}"] = v
            continue
        # 「本局内所有 X 品质藏品的总额为 N」
        m = re.search(r"([紫金蓝红绿白])色品质(?:\S*?)总额为([\d,\.]+)", t)
        if m:
            v = parse_money(m.group(2))
            if v is not None:
                out[f"tier_sum:{_TIER_CH[m.group(1)]}"] = v
            continue
        # 「N 格藏品的平均价值为 M」
        m = re.search(r"(\d+)格藏品(?:\S*?)平均价值为([\d,\.]+)", t)
        if m:
            v = parse_money(m.group(2))
            if v is not None:
                out[f"cells_avg:{int(m.group(1))}"] = v
            continue
    return out


def parse_slot(texts) -> tuple[str, int | None]:
    """玩家列表里的一个回合槽：返回 ("bid", 金额) / ("rank", 名次) / ("", None)。

    出价显示成 700K / 1.25M / 690K（有精度损失，金额只到 ±1K 级）；
    若这局是「天黑了」，槽里会显示名次而不是金额。
    """
    t = _norm("".join(texts) if isinstance(texts, (list, tuple)) else texts)
    if not t:
        return "", None
    m = re.search(r"第?([1-4一二三四])名", t)
    if m:
        g = m.group(1)
        return "rank", int({"一": 1, "二": 2, "三": 3, "四": 4}.get(g, g))
    v = parse_money(t)
    if v is not None and v >= 1000:
        return "bid", v
    return "", None


# ---- 快照 ----
@dataclass
class PlayerRow:
    seat: int
    name: str = ""
    is_me: bool = False
    slots: list[str] = field(default_factory=list)      # 每回合槽的原始文字
    bids: list[int | None] = field(default_factory=list)
    ranks: list[int | None] = field(default_factory=list)


@dataclass
class HudSnapshot:
    phase: str = "unknown"                  # playing / ended / unknown
    round: int | None = None
    condition: str | None = None
    crate: str | None = None
    venue: str | None = None
    estimate: int | None = None
    assets: int | None = None
    intel: dict[str, int] = field(default_factory=dict)
    intel_raw: list[str] = field(default_factory=list)
    players: list[PlayerRow] = field(default_factory=list)
    settlement: dict = field(default_factory=dict)
    tf: tuple | None = None
    notes: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)     # 各区域 OCR 原文（诊断/回放用）

    def summary(self) -> str:
        bits = [f"phase={self.phase}", f"R{self.round}" if self.round else "R?",
                f"条件={self.condition or '?'}", f"箱={self.crate or '?'}",
                f"估价={self.estimate:,}" if self.estimate else "估价=?",
                f"资产={self.assets:,}" if self.assets else "资产=?"]
        if self.intel:
            bits.append("情报:" + " ".join(f"{k}={v:,}" for k, v in self.intel.items()))
        if self.settlement:
            bits.append("结算:" + str(self.settlement))
        if self.notes:
            bits.append("注意:" + "；".join(self.notes))
        return "  ".join(bits)


class Hud:
    def __init__(self, settings: Settings | None = None):
        self.s = settings or Settings.load()
        self.ocr = vendor_ocr.OcrReader(min_conf=float(self.s.values.get("ocr_min_conf", 0.40)))
        self._tf: tuple | None = None
        self._tf_size: tuple | None = None
        self._register_regions()
        self._ready = False
        self.ocr_error: str | None = None

    # ---- 区域注册（把玩家列表这类"按行按列算出来的"区域也塞给 OCR 层）----
    def _register_regions(self) -> None:
        extra = dict(self.s.regions)
        for r, (name_y, bid_y) in enumerate(self.s.player_rows):
            nx0, ny0, nx1, ny1 = self.s.player_name_box
            extra[f"pname{r + 1}"] = (nx0, name_y + ny0, nx1, name_y + ny1)
            for c in range(5):
                bx = self.s.player_bid_first_x + c * self.s.player_bid_step
                ox, oy, ow, oh = self.s.player_bid_box
                extra[f"pbid{r + 1}_{c + 1}"] = (
                    int(bx + ox), int(bid_y + oy), int(bx + ox + ow), int(bid_y + oy + oh))
        vendor_ocr.EXTRA_REGIONS.update(extra)
        self._regions = extra

    def load(self) -> bool:
        """加载 OCR 引擎，并**把 onnxruntime 限制成单线程**（第一次约 2 秒）。

        为什么必须限制线程：这些模型很小，多线程的同步开销远大于收益。实测同一张
        回合横幅（本机）：默认多线程 = 0.41s 墙钟 / **7.48s CPU**；单线程 = 0.19s / 0.18s。
        也就是说默认配置下每次 OCR 都在把 18 个核的时间烧掉 —— 这就是"空闲也 100% CPU"的真凶。
        """
        if self._ready:
            return True
        with self.ocr._lock:
            if self.ocr._eng is not None:
                self._ready = True
                return True
            self.ocr._eng, self.ocr._kind = vendor_ocr.make_engine()
        self._ready = True
        return True

    def try_load(self) -> bool:
        """尝试加载 OCR；没装依赖返回 False（此时整条链路退化为"只认网格"）。"""
        if self._ready:
            return True
        if self.ocr_error is not None:
            return False
        try:
            self.load()
            return True
        except Exception as exc:            # noqa: BLE001 - 依赖缺失/模型损坏都归为"不可用"
            self.ocr_error = str(exc)
            return False

    # ---- 变换锁定 ----
    def transform_for_size(self, size: tuple[int, int], force: bool = False) -> tuple:
        """只按客户区尺寸推变换（不需要整张截图）。锁定过一次就一直用。"""
        if self._tf is not None and self._tf_size == tuple(size) and not force:
            return self._tf
        if self._tf is not None and not force:
            return self._tf                      # 换了尺寸也别反复试（试一次要 OCR 好几次）
        best = layout.candidates(*size)[0]
        self._tf, self._tf_size = best, tuple(size)
        return best

    def transform(self, img: Image.Image, force: bool = False) -> tuple:
        return self.transform_for_size(img.size, force)

    def reset_transform(self) -> None:
        self._tf = None
        self._tf_size = None

    def lock_transform(self, img: Image.Image) -> tuple:
        """用一张截图去"试"哪个平移候选对（每试一个要一次 OCR，所以最多试 3 个）。"""
        size = img.size
        if self._tf is not None and self._tf_size == size:
            return self._tf
        cands = layout.candidates(*size)
        best = cands[0]
        if self._ready:
            for tf in cands[:3]:
                self._tf, self._tf_size = tf, size
                if parse_round(self._read(img, tf, which=("round",)).get("round", [])):
                    best = tf
                    break
        self._tf, self._tf_size = best, size
        return best

    def ocr_crop_texts(self, crop: Image.Image, fast: bool = True) -> list[str]:
        """对一张小图直接做 OCR（不做区域裁剪/变换）。轮询判定回合用。

        fast=True 时**跳过文字检测**（`use_det=False`），只做识别：实测同一张回合横幅
        CPU 从 ~1300ms 降到 ~20ms（检测框在小图上纯属浪费，位置本来就是我们裁好的）。
        识别不出东西时自动回退到"带检测"的慢路径。
        """
        if not self.try_load() or crop is None:
            return []
        try:
            arr = np.ascontiguousarray(np.asarray(crop.convert("RGB"))[:, :, ::-1])
        except Exception:
            return []
        if fast:
            try:
                if self.ocr._kind == "new":       # 新版直接返回 TextRecOutput，不能按二元组拆包
                    eng = self.ocr._eng
                    # 新版 rapidocr 的 __call__ 会把 use_det/use_cls 写回实例状态；
                    # 不恢复的话，下一次完整 OCR 会一直关着检测（3.10.1 实测）。
                    old_det, old_cls = eng.use_det, eng.use_cls
                    try:
                        res = eng(arr, use_det=False, use_cls=False)
                    finally:
                        eng.use_det, eng.use_cls = old_det, old_cls
                else:
                    res, _ = self.ocr._eng(arr, use_det=False, use_cls=False)
            except Exception:
                res = None
            texts = _fast_texts(res)
            if texts:
                return texts
        try:
            padded = self.ocr._pad_for_ocr(arr)
            return [t for t, _s, _x in self.ocr._run(padded, with_boxes=True)]
        except Exception:
            return []

    # ---- 读 ----
    def _read(self, img: Image.Image, tf, which) -> dict[str, list[str]]:
        if not self._ready:
            return {name: [] for name in which}
        return self.ocr.read(img, tf, regions=self._regions, which=tuple(which))

    def read_quick(self, img: Image.Image) -> HudSnapshot:
        """相位机轮询用：只读回合（+结算标志），最省时间。"""
        self.try_load()
        tf = self.transform(img)
        raw = self._read(img, tf, which=("round",))
        snap = HudSnapshot(tf=tf, raw=raw)
        rnd = parse_round(raw.get("round", []))
        if rnd:
            snap.phase, snap.round = "playing", rnd
        else:
            raw2 = self._read(img, tf, which=("ended",))
            snap.raw.update(raw2)
            if parse_ended(raw2.get("ended", [])):
                snap.phase = "ended"
            else:
                snap.phase = "unknown"
                snap.notes.append("没读到回合/结算标志")
        return snap

    def read_full(self, img: Image.Image, which: tuple[str, ...] | None = None) -> HudSnapshot:
        """一次完整采集：状态 + 估价 + 资产 + 情报 + 条件 + 箱型。

        which 用来跳过不需要的区域（OCR 很贵：情报窗口一次就要 2~3 秒）。
        返回的快照里只有读到的东西，没读的一律 None —— 上层不要当成 0。
        """
        self.try_load()
        tf = self.transform(img)
        want = set(which or ("estimate", "assets", "special", "box", "info"))
        raw = self._read(img, tf, which=("round",))
        snap = HudSnapshot(tf=tf, raw=raw)
        snap.notes.append("OCR 不可用：" + str(self.ocr_error)) if self.ocr_error else None
        rnd = parse_round(raw.get("round", []))
        if not rnd:
            raw2 = self._read(img, tf, which=("ended",))
            snap.raw.update(raw2)
            if parse_ended(raw2.get("ended", [])):
                snap.phase = "ended"
                raw3 = self._read(img, tf, which=("actual", "final", "profit", "bonus",
                                                 "winner", "estimate"))
                snap.raw.update(raw3)
                snap.estimate = parse_money_grouped(raw3.get("estimate", []))
                snap.settlement = {
                    "final_price": parse_money_grouped(raw3.get("final", [])),
                    "true_value": parse_money_grouped(raw3.get("actual", [])) or snap.estimate,
                    "profit": parse_money(raw3.get("profit", [])),
                    "bonus": parse_money(raw3.get("bonus", [])),
                    "winner_name": _norm("".join(raw3.get("winner", []))) or None,
                }
                return snap
            snap.phase = "unknown"
            snap.notes.append("没读到回合/结算标志")
            return snap
        snap.phase, snap.round = "playing", rnd
        sel = [k for k in ("estimate", "assets", "special", "box", "info") if k in want]
        if sel:
            raw2 = self._read(img, tf, which=tuple(sel))
            snap.raw.update(raw2)
            if "estimate" in sel:
                snap.estimate = parse_money_grouped(raw2.get("estimate", []))
            if "assets" in sel:
                snap.assets = parse_money(raw2.get("assets", []))
            if "special" in sel:
                snap.condition = parse_condition(raw2.get("special", []))
            if "box" in sel:
                snap.crate, snap.venue = parse_crate(raw2.get("box", []))
            if "info" in sel:
                snap.intel_raw = [t for t in raw2.get("info", []) if t]
                snap.intel = parse_intel(snap.intel_raw)
        if snap.estimate is None:
            snap.notes.append("没读到「当前估价」")
        return snap

    def read_players(self, img: Image.Image, tf=None, upto_round: int = 0,
                     only: int | None = None) -> list[PlayerRow]:
        """读左侧玩家列表：昵称 + 每回合槽（出价/名次）+ 谁是我（橙色名牌）。

        upto_round: 只读第 1..upto_round 个回合槽；only: 只读某一列（**每个槽一次 OCR，很贵**）。
        第 r 回合开打时只有前 r-1 回合的出价是已知的，所以传 r-1 就够。
        """
        self.try_load()
        tf = tf or self.transform(img)
        cols = (only,) if only else tuple(range(1, max(0, upto_round) + 1))
        which = [f"pname{r}" for r in range(1, self.s.player_count + 1)]
        for r in range(1, self.s.player_count + 1):
            which += [f"pbid{r}_{c}" for c in cols]
        raw = self._read(img, tf, which=which) if which else {}
        rows: list[PlayerRow] = []
        for r in range(1, self.s.player_count + 1):
            name = _norm("".join(raw.get(f"pname{r}", [])))
            row = PlayerRow(seat=r, name=name)
            for c in range(1, 6):
                if c not in cols:
                    row.slots.append("")
                    row.bids.append(None)
                    row.ranks.append(None)
                    continue
                lines = raw.get(f"pbid{r}_{c}", [])
                kind, val = parse_slot(lines)
                row.slots.append("".join(lines))
                row.bids.append(val if kind == "bid" else None)
                row.ranks.append(val if kind == "rank" else None)
            row.is_me = self._banner_is_orange(img, tf, r)
            rows.append(row)
        return rows

    def _banner_is_orange(self, img: Image.Image, tf, row: int) -> bool:
        """我的名牌是橙色底（其他人是深灰）。用像素判断，比 OCR 可靠。"""
        name_y = self.s.player_rows[row - 1][0]
        nx0, ny0, nx1, ny1 = self.s.player_name_box
        box = (nx0 + 20, name_y + 6, nx1 - 20, name_y + ny1 - 6)
        sub = layout.crop(img, box, tf)
        if sub is None:
            return False
        arr = np.asarray(sub.convert("RGB")).astype(np.int16)
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        orange = (r > 150) & (g > 50) & (g < 170) & (b < 90) & (r - b > 70)
        return float(orange.mean()) > 0.25
