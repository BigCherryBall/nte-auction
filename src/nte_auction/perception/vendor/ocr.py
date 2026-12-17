# -*- coding: utf-8 -*-
"""
【第三方代码 · 仅本地使用】
来源：达芙计算器 v4.7.5（网络公开下载件，作者未知，随包无 LICENSE 文件）。
本文件仅做了"接线级"最小改动（去掉对 GUI/配置文件的依赖，补齐出处说明），算法本体未改。
若要对外分发本项目，**必须先取得原作者许可，或用本仓自写实现替换本目录**（见
src/nte_auction/perception/README.md §2 "开源与许可"）。

原文件头（保留以便溯源）：
---
即刻落槌 - 画面文字识别（OCR）
不依赖 GUI / 截屏 / 热键，纯粹的"给一张 1920x1080 截图 -> 输出识别到的物品列表"的逻辑。
方便单独测试、单独复用。
---
"""
import re
import threading
import time

OCR_API = 3      # engine.py 用它检查两个文件是不是同一批更新的（必须成套替换）

# ---------------------------------------------------------------------------
# 1080p 基准坐标下各文字区域 (x0, y0, x1, y1)。留了一圈余量，位置不会移动。
# 如果游戏改版 UI，可以在 config.json 里加 "ocr_regions": {"round": [x0,y0,x1,y1], ...} 覆盖。
# ---------------------------------------------------------------------------
# 本仓扩展的 OCR 区域（1080p 基准坐标）；由 perception.hud 在导入时写入。
EXTRA_REGIONS = {}

BASE_REGIONS = {
    "special": (780, 925, 1170, 980),     # 本局特殊规则：标准对局 / 加倍！ / 加倍！！！ / 闪耀之心
    "box":     (755, 980, 1165, 1040),    # 箱子类型：古典的保险箱（古董类概率提升）……
    "round":   (700, 160, 1160, 212),     # 竞拍第N回合
    "info":    (625, 245, 1245, 875),     # 中央情报窗口（最多 4 条，会上下滚动）
    "estimate": (1340, 135, 1880, 200),   # 右上角“当前估价：123,456”（进行中/结算画面同一位置）
    "ended":   (60, 135, 440, 215),       # 结算画面左上角“竞拍结束”四个字（进行中画面这里没有）
    "actual":  (470, 505, 720, 575),      # 结算画面“实际价值：1,173,232”的数字：和“当前估价”是同一个数，用来互相核对（只在结算画面读）
}

# ---------------------------------------------------------------------------
# 箱子类型 + 等级场：箱子名里的“容器字”决定场次，再用名字关键词/括号提示词确定具体箱型。
#   包裹   -> 海贝场(低级场)      宝箱   -> 珊瑚场(中级场)      保险箱 -> 真珠场(高级场)
# 返回的箱子名必须和 calculator.html 里 TIERS 的箱子名一致（计算器由箱子名反推场次，三个场次数据完全分开）。
# 每条规则：(关键词元组, 箱子名)；关键词任意命中一个即可（给 OCR 漏字/错字留余量）。
# ---------------------------------------------------------------------------
TIER_CONTAINERS = [          # (场次key, 场次名, 容器字关键词)
    ("shell", "海贝场", ("包裹",)),
    ("coral", "珊瑚场", ("宝箱",)),
    ("pearl", "真珠场", ("保险箱", "保险")),
]

TIER_BOX_RULES = {
    "shell": [
        (("浸水",), "浸水的包裹"),
        (("破损",), "破损的包裹"),
        (("完整", "中级藏品"), "完整的包裹"),
        (("无名", "高级藏品"), "无名包裹"),
        # 浸水/破损 都是“低级藏品概率提升”：名字没读出来、只读到提示词时无法区分，宁可不填也不乱猜
    ],
    "coral": [
        (("螺钿", "古董类"), "螺钿宝箱"),
        (("琉璃", "珠宝类"), "琉璃宝箱"),
        (("美食", "食品类"), "美食宝箱"),
        (("机械", "科技类"), "机械宝箱"),
        (("皮制", "高级藏品"), "皮制宝箱"),
        (("实木", "中级藏品"), "实木宝箱"),
    ],
    "pearl": [
        (("完整", "高级藏品"), "完整的保险箱"),
        (("璀璨", "宝石类"), "璀璨的保险箱"),
        (("精工", "科技类"), "精工的保险箱"),
        (("奇趣", "食品类"), "奇趣的保险箱"),
        (("古典", "古董类"), "古典的保险箱"),
        (("锈蚀", "中级藏品"), "锈蚀的保险箱"),
    ],
}

# 没读到容器字时的兜底：只用“全局唯一”的名字关键词（“完整”在包裹/保险箱里都有，不能单独用）
_UNIQUE_NAME_KEYS = [
    ("shell", ("浸水",), "浸水的包裹"), ("shell", ("破损",), "破损的包裹"), ("shell", ("无名",), "无名包裹"),
    ("coral", ("螺钿",), "螺钿宝箱"), ("coral", ("琉璃",), "琉璃宝箱"), ("coral", ("美食",), "美食宝箱"),
    ("coral", ("机械",), "机械宝箱"), ("coral", ("皮制",), "皮制宝箱"), ("coral", ("实木",), "实木宝箱"),
    ("pearl", ("璀璨",), "璀璨的保险箱"), ("pearl", ("精工",), "精工的保险箱"),
    ("pearl", ("奇趣",), "奇趣的保险箱"), ("pearl", ("古典",), "古典的保险箱"), ("pearl", ("锈蚀",), "锈蚀的保险箱"),
]

_FW = str.maketrans("０１２３４５６７８９", "0123456789")
_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5}


def _clean(s):
    return re.sub(r"\s+", "", str(s or "")).translate(_FW)


def _int_after_wei(t):
    """取最后一个“为”之后的数字（去掉千分位逗号/句号等一切非数字字符）；没有数字返回 None。"""
    i = t.rfind("为")
    if i < 0:
        return None
    tail = t[i + 1:]
    m = re.match(r"[0-9,，.、]+", tail)
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(0))
    if not digits or len(digits) > 7:
        return None
    return int(digits)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def parse_special(texts, marks=None):
    """本局特殊规则 -> {'purpleDouble':True} / {'goldDouble':True} / {'shining':True} / {}。
    “加倍！”=紫翻倍，“加倍！！！”=金翻倍，“闪耀之心”=闪耀；“标准对局”无需改变。
    marks：由像素测量得到的“加倍”后面的感叹号个数（OCR 常把拉开间距的感叹号漏掉，所以取 OCR 与像素测量里较大的那个）。"""
    t = _clean("".join(texts))
    if "闪耀" in t:
        return {"shining": True}
    if "加倍" in t:
        n = len(re.findall(r"[!！]", t[t.index("加倍"):]))
        if marks is not None:
            n = max(n, int(marks))
        if n >= 2:
            return {"goldDouble": True}
        if n == 1:
            return {"purpleDouble": True}
        return {"_unsure": "识别到“加倍”但数不清感叹号个数"}
    return {}


def count_marks(crop_bgr, scale, text_x0):
    """数“加倍”后面有几条窄竖条（感叹号）。crop_bgr 是送去 OCR 的同一张图，scale 是它相对 1080p 的缩放，
    text_x0 是 OCR 找到的“加倍”文字框的左边界（用来排除左边的图标）。
    原理：白字的最小通道亮度高 -> 按列聚类；“加”“倍”是宽笔画簇(≈19px@1080p)，感叹号是窄簇(≈6px)，数最后一个宽簇之后的窄簇。
    读不出来返回 None。"""
    import numpy as np
    g = crop_bgr.min(axis=2).astype(np.int32)
    x_start = max(0, int(text_x0 - 6 * scale))
    sub = g[:, x_start:]
    if sub.size == 0:
        return None
    mx = int(sub.max())
    if mx < 150:
        return None
    mask = sub > 0.8 * mx
    cols = np.where(mask.sum(axis=0) > 0)[0]
    if len(cols) == 0:
        return None
    clusters, st, pv = [], cols[0], cols[0]
    for c in cols[1:]:
        if c - pv > max(1, int(round(1.5 * scale))):
            clusters.append((st, pv)); st = c
        pv = c
    clusters.append((st, pv))
    wide_w = 12 * scale
    wide_idx = [i for i, (a, b) in enumerate(clusters) if (b - a + 1) >= wide_w]
    if not wide_idx:
        return None
    last = wide_idx[-1]
    return sum(1 for a, b in clusters[last + 1:] if (b - a + 1) < wide_w)


def parse_box_tier(texts):
    """箱子类型文字 -> (场次key, 箱子名)。场次读不出为 (None, None)；场次读出但箱型不确定为 (key, None)。"""
    t = _clean("".join(texts))
    tier = None
    for key, _name, conts in TIER_CONTAINERS:
        if any(c in t for c in conts):
            tier = key
            break
    if tier:
        for keys, box in TIER_BOX_RULES[tier]:
            if any(k in t for k in keys):
                return tier, box
        return tier, None
    for key, keys, box in _UNIQUE_NAME_KEYS:      # 容器字漏读：靠唯一名字反推场次
        if any(k in t for k in keys):
            return key, box
    return None, None


def parse_box(texts):
    return parse_box_tier(texts)[1]


def parse_round(texts):
    t = _clean("".join(texts))
    m = re.search(r"第([1-5一二三四五])回合", t)
    return _CN_NUM[m.group(1)] if m else None


def parse_ended(texts):
    """结算画面左上角是否有“竞拍结束”四个字（OCR 偶尔漏字，容许缺一个字）。"""
    t = _clean("".join(texts))
    return any(k in t for k in ("竞拍结束", "拍结束", "竞拍结", "竞结束"))


_SEP_CH = ",，.、"
_CONFUSED = "lI|!"           # OCR 常把逗号读成这些字符
_GROUPED = re.compile(r"\d{1,3}(,\d{3})*")


def _dedupe_label_digit(lines):
    """OCR 有时把“当前估价：1,173,232”切成两行：“当前估价：1” 和 “1,173,232”——标签行末尾的数字是下一行开头数字的重复。
    判断：标签行“估价”后面只有数字，且下一行单独就是一个带千分位的合法金额、并且第一组数字就是这几个数字 -> 去掉标签行末尾那个重复数字。"""
    for j, ln in enumerate(lines[:-1]):
        i = ln.find("估价")
        if i < 0:
            continue
        d = ln[i + 2:].strip("：:　 ")
        if d.isdigit():
            nxt = lines[j + 1]
            v, q = _money_from_text(nxt)
            g0 = re.split(r"[,，.、]", nxt.lstrip("：: "))[0]
            # 重复的恰好是下一行的第一组数字；或下一行第一组以它开头、且两行硬拼起来恰好也是合法金额（拼起来不合法说明更像是真的被切开了）
            if v is not None and q >= 1 and (g0 == d or (g0.startswith(d) and _money_from_text(d + nxt)[1] == 2)):
                return lines[:j] + [ln[:i + 2]] + lines[j + 1:]
        break
    return lines


def parse_money_q(texts):
    """游戏里的金额都带千分位（1,173,232）。读出 (数值, 可信度)，读不到返回 (None, 0)。
    可信度 2=分组格式完全正确；1=格式不对但能唯一纠正（把读成 1/l/I/| 的逗号还原）；0=没有任何分隔符的纯数字（逗号全被丢了，无法校验）。
    格式不对又无法唯一纠正（如 OCR 多读/漏读了数字）时返回 (None, 0)——宁可读不到，也不给一个错的数。"""
    lines = [_clean(x) for x in texts]
    return _money_from_text("".join(_dedupe_label_digit(lines)))


def _money_from_text(t):
    i = t.find("估价")
    tail = t[i + 2:] if i >= 0 else t
    m = re.search(r"\d(?:[\d" + re.escape(_SEP_CH) + r"]|[" + re.escape(_CONFUSED) + r"](?=\d))*", tail)
    if not m:
        return None, 0
    tok = m.group(0)
    for c in _SEP_CH + _CONFUSED:
        tok = tok.replace(c, ",")
    tok = re.sub(r",{2,}", ",", tok).strip(",")
    if "," not in tok:
        if not tok.isdigit() or len(tok) > 9:
            return None, 0
        return int(tok), 0
    if _GROUPED.fullmatch(tok):
        return int(tok.replace(",", "")), 2
    # 格式不对：试着把其中一个 '1' 还原成逗号（如 "11173,232" -> "1,173,232"），只有恰好一种改法成立才采用
    cands = set()
    for k, ch in enumerate(tok):
        if ch == "1" and 0 < k < len(tok) - 1 and tok[k - 1].isdigit() and tok[k + 1].isdigit():      # 只改数字中间的 1，不动首尾
            c2 = tok[:k] + "," + tok[k + 1:]
            if _GROUPED.fullmatch(c2):
                cands.add(c2)
    if len(cands) == 1:
        return int(cands.pop().replace(",", "")), 1
    # 只是漏了某个逗号（剩下的每个逗号右边的数字个数都是 3 的倍数，如 1,173232）：数字本身没错，按纯数字处理
    parts = tok.split(",")
    if all(p.isdigit() and len(p) % 3 == 0 for p in parts[1:]) and parts[0].isdigit():
        d = "".join(parts)
        if len(d) <= 9:
            return int(d), 0
    return None, 0


def parse_estimate(texts):
    """右上角“当前估价：1,550,671” -> 1550671；读不到（或格式明显读错且无法纠正）返回 None。"""
    v, _q = parse_money_q(texts)
    if v is not None and len(str(v)) > 9:
        return None
    return v


def merge_money(a, b):
    """“当前估价”(a) 与 结算画面“实际价值”(b) 是同一个数：两个 (数值, 可信度) 合并成一个值。
    一致 -> 直接用；不一致 -> 取可信度高的；可信度相同则以“当前估价”为准。"""
    (va, qa), (vb, qb) = a, b
    if va is None:
        return vb
    if vb is None or va == vb:
        return va
    return vb if qb > qa else va


def parse_info(texts):
    """情报窗口里的所有文字行 -> 计算器字段。可能同时出现多条，也可能一条也没有。
    返回 dict，可能的键：total / purpleCount / goldCount / purplePrice / goldPrice / purpleCells / goldCells。"""
    out = {}
    for raw in texts:
        t = _clean(raw)
        if "本局内" not in t and "品质藏品" not in t:
            continue
        v = _int_after_wei(t)
        if v is None:
            continue
        if "总件数" in t:                       # 本局内紫色，金色和红色品质藏品的总件数为14件。
            out["total"] = v
            continue
        m = re.search(r"([紫金])色品质", t)
        if not m:
            continue
        c = "purple" if m.group(1) == "紫" else "gold"
        if "总数量" in t:                       # 本局内所有紫色品质藏品的总数量为7件。
            out[c + "Count"] = v
        elif "平均价值" in t:                   # 本局内所有金色品质藏品的平均价值为45,500。
            out[c + "Price"] = v
        elif "格数" in t:                       # 本局内所有金色品质藏品的所占格数为57。
            out[c + "Cells"] = v
    return out


# ---------------------------------------------------------------------------
# OCR 引擎
# ---------------------------------------------------------------------------
# 新版 rapidocr（3.x，Python 3.14 目标环境）的构造参数：
# - 单线程：模型很小，多线程同步开销远大于收益（见 hud.py 线程说明）；
# - 关掉它内置的竖向内边距：本文件自己会用 _pad_for_ocr 把窄横幅补成近似方形，
#   两套 padding 叠加会把回合横幅读错（3.10.1 实测：完整文字变成 "20"）；
# - 压低日志级别，避免每次初始化都在控制台刷 INFO。
RAPIDOCR3_PARAMS = {
    "Global.log_level": "warning",
    "Global.use_vertical_padding": False,
    "EngineConfig.onnxruntime.intra_op_num_threads": 1,
    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
}


def make_engine():
    """创建 OCR 引擎，返回 (engine, kind)。

    优先新版 rapidocr（3.x）；没装则退回旧包 rapidocr_onnxruntime。
    """
    try:
        from rapidocr import RapidOCR
        try:
            return RapidOCR(params=RAPIDOCR3_PARAMS), "new"
        except Exception:                      # 参数键不兼容时退回默认构造
            return RapidOCR(), "new"
    except ImportError:
        pass
    try:
        from rapidocr_onnxruntime import RapidOCR
        return RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1), "old"
    except ImportError as exc:
        raise RuntimeError(
            "没有安装 OCR 依赖：请运行  pip install rapidocr onnxruntime"
            "（旧版 Python 也可用 rapidocr_onnxruntime）") from exc


class OcrReader:
    CACHE_TTL = 20.0          # 秒
    def __init__(self, min_conf=0.45):
        self._eng = None
        self._kind = None
        self._lock = threading.Lock()
        self.min_conf = min_conf
        self.extra = {}           # 最近一次 read() 的附加测量值，如 {'special': {'marks': 3}}
        self._cache = {}          # 区域名 -> (缩略图, 文字行, 附加测量)：区域画面没变就直接复用上次的 OCR 结果

    def clear_cache(self):
        """新的一局/清空时调用：丢弃所有区域缓存，避免上一局的 OCR 结果被复用。"""
        self._cache = {}

    def load(self):
        """加载 OCR 引擎（第一次约几秒）。成功返回 True，没装依赖则抛 RuntimeError。"""
        with self._lock:
            if self._eng is not None:
                return True
            self._eng, self._kind = make_engine()
            return True

    def _run(self, bgr, with_boxes=False):
        """对一张 BGR 图做 OCR，返回按从上到下排序的 [(文字, 置信度)]；with_boxes=True 时多返回文字框左边界。"""
        self.load()
        if self._kind == "old":
            res, _ = self._eng(bgr)
            items = [(r[0], r[1], float(r[2])) for r in (res or [])]      # (box, text, score)
        else:
            r = self._eng(bgr)
            boxes = getattr(r, "boxes", None)
            txts = getattr(r, "txts", None) or []
            scores = getattr(r, "scores", None) or []
            items = [(boxes[i] if boxes is not None else [[0, i]], txts[i], float(scores[i])) for i in range(len(txts))]
        items.sort(key=lambda it: (min(p[1] for p in it[0]), min(p[0] for p in it[0])))
        if with_boxes:
            return [(t, s, min(p[0] for p in b)) for b, t, s in items if s >= self.min_conf]
        return [(t, s) for _, t, s in items if s >= self.min_conf]

    @staticmethod
    def _crop(img, box, tf):
        """img: PIL RGB；box: 1080p 基准坐标；tf=(sx, sy, tx, ty) 基准->图像像素。返回 BGR ndarray。"""
        import numpy as np
        import cv2
        if isinstance(tf, list):
            tf = tf[0]
        sx, sy, tx, ty = tf
        x0, y0, x1, y1 = box
        px0, py0 = int(max(0, x0 * sx + tx)), int(max(0, y0 * sy + ty))
        px1, py1 = int(min(img.width, x1 * sx + tx)), int(min(img.height, y1 * sy + ty))
        if px1 - px0 < 8 or py1 - py0 < 8:
            return None, 1.0
        arr = np.asarray(img.crop((px0, py0, px1, py1)).convert("RGB"))[:, :, ::-1]
        s = min(sx, sy)
        if s < 0.95:                                  # 分辨率低于 1080p：放大到接近 1080p 的字号再识别
            f = min(1.0 / s, 2.5)
            arr = cv2.resize(arr, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
            s *= f
        return np.ascontiguousarray(arr), s

    def read(self, img, tf, regions=None, which=None):
        """裁剪各区域并 OCR。返回 {区域名: [文字行,...]}。tf 可以是单个变换，也可以是候选列表(依次试，读到能解析的就停)。"""
        regs = dict(BASE_REGIONS)
        regs.update({k: tuple(v) for k, v in (regions or {}).items()})
        regs.update({k: tuple(v) for k, v in EXTRA_REGIONS.items() if k not in regs})
        tfs = tf if isinstance(tf, list) else [tf]
        out = {}
        self.extra = {}
        for name, box in regs.items():
            if which and name not in which:
                continue
            best = []
            for i, t in enumerate(tfs):
                crop, eff = self._crop(img, box, t)
                if crop is None:
                    continue
                texts, ex = self._read_cached((name, i), crop, eff, name)
                if name in ("estimate", "actual") and not self._parsable(name, texts):
                    texts = self._reread_number(crop, name) or texts       # 数字格式读错/没读到：放大后重读
                if texts and not best:
                    best = texts
                    if ex:
                        self.extra[name] = ex
                if self._parsable(name, texts):
                    best = texts
                    if ex:
                        self.extra[name] = ex
                    break
            out[name] = best
        return out

    def _reread_number(self, crop, name):
        """金额读不出合法格式时，把区域放大(1.5x / 2x)再读一次；返回能解析的文字行，否则 None。"""
        import cv2
        for f in (1.5, 2.0):
            big = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
            texts = [t for t, _s, _x in self._run(self._pad_for_ocr(big), with_boxes=True)]
            if texts and self._parsable(name, texts):
                return texts
        return None

    @staticmethod
    def _parsable(name, texts):
        """这个区域读到的文字能不能解析出有用内容（用来决定要不要换下一个候选位置）。"""
        if name == "round":
            return parse_round(texts) is not None
        if name == "box":
            return parse_box(texts) is not None
        if name == "special":
            return any(k in _clean("".join(texts)) for k in ("标准", "加倍", "闪耀"))
        if name in ("estimate", "actual"):
            return parse_estimate(texts) is not None
        if name == "ended":
            return parse_ended(texts)
        if name == "info":
            return bool(parse_info(texts))
        return bool(texts)          # 自定义区域（出价/名次/资产/结算…）：读到字就算可解析

    @staticmethod
    def _pad_for_ocr(crop):
        """窄条形图(55px 高的横幅)上下补背景色，让高度≈宽度。
        RapidOCR 默认把图的短边放大到 736px，55px 高的横幅会被放大十几倍、变得巨大，实测每个小区域 2.2s；补边后同样的文字 0.2~0.4s，识别结果不变。
        只上下补边，x 方向不变，所以 count_marks 用的横坐标仍然有效。"""
        import numpy as np
        h, w = crop.shape[:2]
        th = int(w * 1.0)
        if th <= h:
            return crop
        top = (th - h) // 2
        col = np.median(np.concatenate([crop[0], crop[-1]]), axis=0).astype(np.uint8)
        out = np.empty((th, w, 3), np.uint8)
        out[:] = col
        out[top:top + h] = crop
        return np.ascontiguousarray(out)

    def _read_cached(self, key, crop, eff=1.0, name=None):
        import numpy as np
        import cv2
        name = name or key
        old = None
        if name == "info":      # 只有情报窗口(大区域、较慢)用缓存；回合/箱型/特殊规则每次重读——它们只差一个数字或感叹号，缩略图比较分辨不出
            thumb = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), (192, 48), interpolation=cv2.INTER_AREA).astype(np.float32)
            old = self._cache.get(key)
            # 缓存只在“同一局、短时间内”有效：超过 TTL 秒、或画面变化超过 0.2% 就重读（旧阈值 0.4% 会把下一局相似的情报窗口当成没变）
            if old is not None and (time.time() - old[3]) < self.CACHE_TTL and float((np.abs(old[0] - thumb) > 25).mean()) < 0.002:
                return list(old[1]), dict(old[2])
        items = self._run(self._pad_for_ocr(crop), with_boxes=True)
        texts = [t for t, _, _ in items]
        extra = {}
        if name == "special":          # 感叹号个数：OCR 会漏掉间距拉开的“！”，用像素测量
            for t, _, x0 in items:
                if "加倍" in _clean(t):
                    extra["marks"] = count_marks(crop, eff, x0)
                    break
        if texts and name == "info":   # 空结果不缓存，下次重试
            self._cache[key] = (thumb, texts, extra, time.time())
        return texts, extra

    def analyze(self, img, tf, regions=None):
        """整套流程：先判断画面阶段，再 OCR 对应区域 -> 解析 -> (给计算器的操作 dict, 各区域原始文字)。
        阶段判断：
          - 中央上方读到“竞拍第N回合” -> 进行中(phase='playing')：读 特殊规则/箱型/情报，并读右上角“当前估价”；
          - 否则看左上角有没有“竞拍结束” -> 结算(phase='ended')：回合/箱子信息都已消失，只读“当前估价”；
          - 两者都没有(横幅淡入淡出的中间帧等)：按原来的方式把所有区域都读一遍，phase 留空。
        操作 dict 里没有出现的键 = 这次没读到，计算器保持原样。"""
        raw = self.read(img, tf, regions, which=("round",))
        rd = parse_round(raw.get("round", []))
        phase = "playing" if rd else None
        if not rd:
            raw.update(self.read(img, tf, regions, which=("ended",)))
            if parse_ended(raw.get("ended", [])):
                phase = "ended"
                raw.update(self.read(img, tf, regions, which=("estimate", "actual")))
                act = {"phase": "ended"}
                est = merge_money(parse_money_q(raw.get("estimate", [])), parse_money_q(raw.get("actual", [])))
                if est is not None:
                    act["estimate"] = est
                return act, raw, None
        raw.update(self.read(img, tf, regions, which=("special", "box", "info", "estimate")))
        act = {}
        if phase:
            act["phase"] = phase
        est = parse_estimate(raw.get("estimate", []))
        if est is not None and phase == "playing":
            act["estimate"] = est
        sp = parse_special(raw.get("special", []), (self.extra.get("special") or {}).get("marks"))
        act.update({k: v for k, v in sp.items() if not k.startswith("_")})
        tier, box = parse_box_tier(raw.get("box", []))
        if tier:
            act["tierName"] = {k: n for k, n, _c in TIER_CONTAINERS}[tier]      # 仅用于日志显示；计算器由箱子名自己反推场次
        if box:
            act["box"] = box
        if rd:
            act["round"] = rd
        act.update(parse_info(raw.get("info", [])))
        return act, raw, sp.get("_unsure")
