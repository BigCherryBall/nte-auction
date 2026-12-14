# -*- coding: utf-8 -*-
"""感知层的全部可配置项（**不写死任何分辨率**）。

坐标口径：所有区域都写成"**1080p 客户区**"下的像素坐标 (x0, y0, x1, y1)。
运行时按实际客户区尺寸换算（见 layout.py 的三候选变换），所以 1280×720 / 1920×1080 /
2560×1440 / 2560×1600 / 3440×1440 / 窗口化任意大小都能用同一套表。

上层可用 runtime/calibration.json 覆盖任意字段（标定向导 tools/calibrate.py 会写它）：
    {"regions": {"estimate": [...], ...}, "hotkeys": {...}, "grid": {...}}
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

# ---- 路径 ----
PACKAGE_ROOT = Path(__file__).resolve().parents[1]         # .../src/nte_auction
SRC = PACKAGE_ROOT                                         # 兼容旧名字
REPO = PACKAGE_ROOT.parents[1]                             # 仓库根


def _pick_runtime() -> Path:
    """运行时产物目录（截图/日志/记录/标定）。

    优先 <repo>/data/agent（和源码分开，方便整体拷走/开源时排除）；
    源码目录不可写（比如装在 Program Files）时退化到临时目录。
    """
    env = os.environ.get("NTE_AUCTION_RUNTIME")
    cands = [Path(env)] if env else []
    cands += [REPO / "data" / "agent", Path(os.environ.get("LOCALAPPDATA", ".")) / "nte-auction"]
    for c in cands:
        try:
            c.mkdir(parents=True, exist_ok=True)
            probe = c / ".writable"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return c
        except Exception:
            continue
    import tempfile
    return Path(tempfile.gettempdir()) / "nte-auction"


RUNTIME = _pick_runtime()
FRAMES_DIR = RUNTIME / "frames"
RECORDS_DIR = RUNTIME / "records"
CALIBRATION = RUNTIME / "calibration.json"

# ---- 窗口 ----
# 游戏窗口标题关键字（按顺序尝试；无边框全屏时通常就一个 16:9 的大窗口）
WINDOW_TITLES = ("异环", "Neverness", "NTE")

# ---- 基准分辨率（只是"坐标基准"，不是"要求的分辨率"）----
BASE_W, BASE_H = 1920, 1080

# ---- OCR 区域（1080p 客户区坐标）----
# 标 ✓ 的沿用达芙计算器作者在真机上验证过的区域；其余为本仓按截图实测补充。
REGIONS: dict[str, tuple[int, int, int, int]] = {
    # 局内（进行中）
    "round":     (700, 150, 1190, 220),      # ✓ 竞拍第N回合
    "special":   (760, 915, 1190, 990),      # ✓ 场地条件：标准对局 / 加倍！/ 加倍！！！/ 闪耀之心
    "box":       (740, 970, 1190, 1050),     # ✓ 货箱：完整的保险箱（高级藏品概率提升）
    "info":      (610, 235, 1250, 885),      # ✓ 中央情报窗口（拍卖师情报 + 我的技能 + 仪器）
    "estimate":  (1330, 125, 1900, 210),     # ✓ 右上「当前估价：378,426」
    "assets":    (1400, 20, 1900, 115),      # 右上「我的资产 229,619,316」
    # 结算画面
    "ended":     (50, 130, 450, 220),        # ✓ 左上「竞拍结束」
    "actual":    (455, 495, 740, 585),       # ✓ 「实际价值」数字（与当前估价同值，可互相核对）
    "final":     (90, 495, 330, 585),        # 「最终成交价」
    "profit":    (740, 495, 1080, 585),      # 「收益」
    "bonus":     (780, 965, 1060, 1030),     # 「奖励金获取」
    "winner":    (150, 255, 420, 330),       # 结算面板里的胜者昵称
}

# ---- 左侧玩家列表（1080p 客户区坐标）----
# 四行，每行：昵称横幅 + 5 个回合槽（槽内是仪器图标，槽下是出价/名次）
PLAYER_ROWS = (
    (184, 298),      # 第 1 行：昵称 y 带 / 出价 y 带
    (343, 457),
    (502, 616),
    (661, 775),
)
PLAYER_NAME_BOX = (140, 0, 400, 34)          # 相对每行：昵称框（x0,y0,x1,y1）
PLAYER_BID_STEP = 82.5                       # 回合槽水平间距（1080p 基准）
PLAYER_BID_FIRST_X = 148                     # 第 1 个回合槽的左边界
PLAYER_BID_BOX = (0, 0, 76, 24)              # 相对每个槽：出价/名次框
PLAYER_COUNT = 4

# 整仓采集时的滚轮落点（1080p 基准坐标；要落在货仓面板内部，不要落到滚动条外面）
SCROLL_POINT = (1860, 300)

# ---- 阈值 ----
DEFAULTS = {
    "min_match_score": 0.42,     # 图标模板匹配采信阈值（颜色对但认不出名字时仍会用颜色+尺寸）
    "ocr_min_conf": 0.40,
    "poll_interval": 1.0,        # 相位机轮询间隔（秒）；轮询只截很小一条并比指纹，很便宜
    "ocr_min_interval": 2.0,     # 轮询 OCR 的最小间隔（秒）：画面一直在动也不会吃满 CPU
    "full_check_interval": 15.0, # "整屏+慢速OCR"兜底检查的最小间隔（秒）
    "round_timeout": 12.0,       # 一轮模型计算的看门狗上限（秒）
    "n_particles": 800,          # 会话粒子数（1000 约 6s；800 约 4s）
    "auto_capture": True,        # 回合变化时是否自动采集
    "three_page": False,         # 是否用"滚到顶/中/底"三页拼整仓（会动滚轮）
    "scale_min": 0.35,           # 界面缩放小于这个值时提示用户（OCR 会不可靠）
    "dual_refine": True,         # 网格识别跑两遍（refine 关/开）再合并，救回漏块
    "cell_fill": True,           # 逐格判色兜底：分块漏掉的彩色格按"品质彩格"补上
    "feed_numeric_obs": False,   # 是否把"件数/均价/总额"这类读数也喂给模型
                                 # （当前会掉粒子并触发退化重生成，M1 补齐后再打开）
    "save_frames": False,        # 每次采集把截图存一份（回放/排错用；会占磁盘）
    "wheel_page": 20,            # 整仓采集：第 2 页向下滚多少格（真实偏移由 pagescan 实测）
    "scroll_settle": 0.35,       # 滚动后等画面稳定的秒数
    # —— 画面归一化（把任意分辨率的客户区变成 1080p 再识别，见 perception/screen.py）——
    "normalize": True,           # 关掉则退回"把模板缩放到屏幕尺寸"的老路径（小窗口可试）
    "normalize_target": [1920, 1080],          # 归一化目标尺寸（与素材库一致，别改）
    "normalize_resample": "LANCZOS",           # 插值：LANCZOS/BICUBIC/BILINEAR/HAMMING/BOX/NEAREST
    "grid_refine": "dual",       # 网格逐帧微调：dual（关+开各跑一遍再合并）/ off / on
}

# ---- 全局热键（Windows 虚拟键名；可用 runtime/calibration.json 覆盖）----
HOTKEYS = {
    "capture": "F7",      # 采集本回合并计算
    "my_bid": "F8",       # 记录我方实际出价（影子模式 = 建议价）
    "reveal": "F9",       # 读本回合公示（出价或名次）
    "toggle": "F10",      # 显示/隐藏悬浮窗
    "manual": "F11",      # 手动补录读数
    "settle": "F12",      # 结算回填
    "hide": "ESC",        # 隐藏悬浮窗（不退出）
}


# ---- 配置自描述（给将来的"启动界面"用）----
# 启动界面可以直接读 calibration.json 里的 _schema，据此渲染开关/下拉框/输入框，
# 不需要在 UI 里再写一遍字段定义。
CONFIG_SCHEMA: dict[str, dict] = {
    "normalize": {"type": "bool", "default": True,
                  "desc": "把任意分辨率/窗口的游戏画面缩放成 1920×1080 再识别（推荐开）"},
    "normalize_target": {"type": "list[int]", "default": [1920, 1080],
                         "desc": "归一化目标尺寸（与素材库一致，不要改）"},
    "normalize_resample": {"type": "enum", "default": "LANCZOS",
                           "choices": ["LANCZOS", "BICUBIC", "BILINEAR", "HAMMING", "BOX", "NEAREST"],
                           "desc": "归一化的插值算法；LANCZOS 质量最好，BILINEAR 更快"},
    "grid_refine": {"type": "enum", "default": "dual", "choices": ["dual", "off", "on"],
                    "desc": "网格逐帧微调：dual=两遍都跑再合并（最稳）"},
    "min_match_score": {"type": "float", "default": 0.42,
                        "desc": "图标模板匹配阈值；调高更严（认错少、认不出多）"},
    "ocr_min_conf": {"type": "float", "default": 0.40, "desc": "OCR 置信度下限"},
    "n_particles": {"type": "int", "default": 800,
                    "desc": "会话粒子数：越大越准越慢（800≈4s，1500≈8s）"},
    "poll_interval": {"type": "float", "default": 1.0, "desc": "轮询间隔（秒）"},
    "auto_capture": {"type": "bool", "default": True, "desc": "回合变化时自动采集"},
    "three_page": {"type": "bool", "default": False,
                   "desc": "整仓采集（会短暂移动鼠标滚轮，覆盖 25 行）"},
    "wheel_page": {"type": "int", "default": 20, "desc": "整仓采集第 2 页下滚格数"},
    "scroll_settle": {"type": "float", "default": 0.35, "desc": "滚动后等待画面稳定的秒数"},
    "save_frames": {"type": "bool", "default": False, "desc": "保存每次采集的截图（排错用）"},
    "feed_numeric_obs": {"type": "bool", "default": False,
                         "desc": "把件数/均价/总额也喂给模型（当前会掉粒子，等模型 M1）"},
    "ocr_min_interval": {"type": "float", "default": 2.0, "desc": "轮询 OCR 最小间隔（秒）"},
    "full_check_interval": {"type": "float", "default": 15.0,
                            "desc": "整屏兜底检查的最小间隔（秒）"},
    "round_timeout": {"type": "float", "default": 12.0, "desc": "单轮模型计算的看门狗上限（秒）"},
}


@dataclass
class Settings:
    regions: dict[str, tuple[int, int, int, int]] = field(
        default_factory=lambda: dict(REGIONS))
    player_rows: tuple = PLAYER_ROWS
    player_name_box: tuple = PLAYER_NAME_BOX
    player_bid_step: float = PLAYER_BID_STEP
    player_bid_first_x: float = PLAYER_BID_FIRST_X
    player_bid_box: tuple = PLAYER_BID_BOX
    player_count: int = PLAYER_COUNT
    hotkeys: dict[str, str] = field(default_factory=lambda: dict(HOTKEYS))
    window_titles: tuple = WINDOW_TITLES
    grid: tuple[float, float, float] | None = None   # (ox, oy, cs) 屏幕像素；None = 自动标定
    grid_res: tuple[int, int] | None = None          # 上面这份 grid 是在多大的画面上标的
    scroll_point: tuple[int, int] = SCROLL_POINT     # 整仓采集时滚轮的落点（1080p 基准）
    values: dict = field(default_factory=lambda: dict(DEFAULTS))
    my_seat: int | None = None                       # 1..4，None = 自动检测（橙色名牌）
    my_character: str = ""
    venue: str = "真珠场"

    @property
    def min_match_score(self) -> float:
        return float(self.values.get("min_match_score", 0.42))

    @property
    def n_particles(self) -> int:
        return int(self.values.get("n_particles", 800))

    @property
    def round_timeout(self) -> float:
        return float(self.values.get("round_timeout", 12.0))

    # ---- 持久化 ----
    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        s = cls()
        p = Path(path or CALIBRATION)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return s
            for k, v in (data.get("regions") or {}).items():
                if k in s.regions:
                    s.regions[k] = tuple(int(x) for x in v)
            s.hotkeys.update(data.get("hotkeys") or {})
            s.values.update(data.get("values") or {})
            if data.get("grid"):
                s.grid = tuple(float(x) for x in data["grid"])
            if data.get("grid_res"):
                s.grid_res = tuple(int(x) for x in data["grid_res"])
            s.my_seat = data.get("my_seat", s.my_seat)
            s.my_character = data.get("my_character", s.my_character)
            s.venue = data.get("venue", s.venue)
        return s

    def save(self, path: Path | None = None) -> Path:
        p = Path(path or CALIBRATION)
        p.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "_comment": "本文件可直接编辑，也可由将来的启动界面读写。_schema 是字段说明。",
            "_schema": CONFIG_SCHEMA,
            "regions": {k: list(v) for k, v in self.regions.items()},
            "hotkeys": self.hotkeys,
            "values": self.values,
            "grid": list(self.grid) if self.grid else None,
            "grid_res": list(self.grid_res) if self.grid_res else None,
            "my_seat": self.my_seat,
            "my_character": self.my_character,
            "venue": self.venue,
        }
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return p
