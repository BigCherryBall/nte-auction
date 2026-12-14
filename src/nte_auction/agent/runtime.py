# -*- coding: utf-8 -*-
"""手（神经与手）：把感知层的读数喂给模型，把模型的结果交给悬浮窗。

运行模型：**后台线程 + 看门狗**。原因是模型在"观测自相矛盾"时会退化到最坏情况
（实测 15~57 秒），不能让它卡住 UI；超过 round_timeout 就放弃这次计算、保留上一次建议，
并把"读数可能矛盾"提示出来（矛盾的读数比没有读数更危险）。
"""

from __future__ import annotations

import queue
import random
import threading
import time
import traceback
from dataclasses import dataclass, field

from nte_auction.auction import config
from nte_auction.auction.catalog import Catalog
from nte_auction.auction.match import MatchContext
from nte_auction.auction.records import RecordStore
from nte_auction.auction.rules import MULTIPLIERS
from nte_auction.auction.schema import BidsReveal, MatchSetup, PlayerSeat, Recommendation, RoundIntel, Settlement
from nte_auction.auction.session import MatchSession, SessionConfig
from nte_auction.auction.spawn import SpawnModel

from nte_auction.perception import layout
from nte_auction.perception.catalog_link import link as item_link
from nte_auction.perception.frame_grid import FrameGrid
from nte_auction.perception.hud import Hud, HudSnapshot, PlayerRow, parse_ended, parse_round
from nte_auction.perception.observe import grid_observations, intel_to_observations
from nte_auction.perception.selfcheck import estimate_from_regions, reconcile
from nte_auction.perception.settings import FRAMES_DIR, RECORDS_DIR, Settings
from nte_auction.perception.vision import Vision

# 场地条件 → 价值倍率（与 auction.match.VALUE_BUFFS 一致，供自检对账用）
VALUE_BUFFS = {"加倍！": {"紫色": 2.0}, "加倍！！！": {"金色": 2.0}}


@dataclass
class Status:
    """给悬浮窗看的"当前状态"（纯数据，跨线程传递）。

    —— 注意：这里刻意只放"能不能显示"的东西，模型的内部状态不往 UI 里塞。
    """

    phase: str = "idle"                 # idle/capturing/computing/ready/ended/error
    match_no: int = 0
    round: int | None = None
    round_multiplier: float | None = None
    amount: int | None = None
    intent: str = ""
    raw_amount: int | None = None
    value_mean: float | None = None
    p10: int | None = None
    p50: int | None = None
    p90: int | None = None
    p_rich: float | None = None
    rich_threshold: int = 2_000_000
    win_prob: float | None = None
    expected_profit: float | None = None
    alternatives: list = field(default_factory=list)
    contingency: list = field(default_factory=list)
    rationale: str = ""
    estimate: int | None = None            # 屏幕上的「当前估价」
    selfcheck: str = ""                    # 对账结论
    selfcheck_ok: bool | None = None
    hud: str = ""                          # HUD 读数摘要
    readouts: list = field(default_factory=list)   # 本轮喂给模型的观测（人话）
    grid_ascii: str = ""
    elapsed: float | None = None
    notes: list = field(default_factory=list)
    particles: int = 0
    degraded: bool = False
    items_seen: int = 0
    keypad_hint: str = ""                  # 建议价 → 出价面板的按键序列
    message: str = ""

    def as_lines(self) -> list[tuple[str, str]]:
        """→ [(内容, 样式)]，样式交给悬浮窗上色。"""
        L: list[tuple[str, str]] = []
        if self.phase == "idle":
            return [("待机：进入竞拍后按 F7 采集", "dim")]
        if self.phase == "capturing":
            return [("正在采集画面…", "dim")]
        if self.phase == "computing":
            return [(f"R{self.round} 计算中…（{self.elapsed or 0:.1f}s）", "warn")]
        if self.phase == "error":
            return [(f"出错：{self.message}", "bad")]
        head = f"R{self.round}"
        if self.round_multiplier:
            head += f"  ×{self.round_multiplier:g}"
        head += f"   第{self.match_no}局"
        L.append((head, "dim"))
        if self.amount is not None:
            L.append((f"{self.amount:,}", "big"))
            L.append((f"[{self.intent}]  " + (f"引擎原始 {self.raw_amount:,}" if self.raw_amount else ""), "dim"))
        if self.value_mean is not None:
            L.append((f"E[V] {self.value_mean / 1e4:,.1f}w   "
                      f"P10 {self.p10 / 1e4:,.1f}w / P50 {self.p50 / 1e4:,.1f}w / P90 {self.p90 / 1e4:,.1f}w", ""))
        if self.p_rich is not None:
            L.append((f"P(富仓≥{self.rich_threshold / 1e4:.0f}w) {self.p_rich:.0%}"
                      + (f"   本口胜率 {self.win_prob:.0%}" if self.win_prob is not None else ""), ""))
        if self.estimate is not None:
            L.append((f"系统估价 {self.estimate:,}   " + self.selfcheck,
                      "ok" if self.selfcheck_ok else ("bad" if self.selfcheck_ok is False else "dim")))
        if self.alternatives:
            alts = "  ".join(f"{c:,}({e:.4f})" for c, e in self.alternatives[:3])
            L.append((f"备选 {alts}", "dim"))
        if self.keypad_hint:
            L.append((f"键位 {self.keypad_hint}", "dim"))
        for line in self.contingency[:3]:
            L.append((f"预案 {line}", "dim"))
        if self.readouts:
            L.append(("读数 " + " ".join(self.readouts[:8]), "dim"))
        if self.hud:
            L.append((self.hud, "dim"))
        if self.degraded:
            L.append(("⚠ 粒子退化：本轮后验不可靠", "warn"))
        for n in self.notes[:3]:
            L.append((f"⚠ {n}", "warn"))
        return L


def keypad_hint(amount: int) -> str:
    """把建议价转成出价面板上的按键序列（面板有 0/00/0000 三个省事键）。

    例：1,234,999 → 1·2·3·4·999（面板没有 999，所以退化为 1·2·3·4·9·9·9）。
    """
    if amount <= 0:
        return ""
    s = f"{amount:,}".replace(",", "")
    out = []
    i = 0
    while i < len(s):
        if s[i] == "0":
            # 连续 0 用 0000 / 00 压缩
            run = 0
            while i + run < len(s) and s[i + run] == "0":
                run += 1
            while run >= 4:
                out.append("0000")
                run -= 4
            while run >= 2:
                out.append("00")
                run -= 2
            if run == 1:
                out.append("0")
            i += (0 if run else 0)
            while i < len(s) and s[i] == "0":
                i += 1
        else:
            out.append(s[i])
            i += 1
    return "·".join(out)


class MatchRuntime:
    """一局的生命周期编排。线程模型：UI 线程只读 self.status；本对象在后台线程跑。"""

    def __init__(self, settings: Settings | None = None, log=None):
        self.s = settings or Settings.load()
        self.log = log or (lambda msg: None)
        self.status = Status()
        self.vision = Vision(self.s)
        self.hud = Hud(self.s)
        self.grid = FrameGrid()
        self.catalog = Catalog.load()
        self.spawn = SpawnModel(self.catalog)
        self.session: MatchSession | None = None
        self.setup: MatchSetup | None = None
        self.seed = 0
        self.match_no = 0
        self.intel_seen: dict[str, int] = {}
        self.my_bids: dict[int, int] = {}
        self.revealed: dict[int, BidsReveal] = {}
        self.last_snapshot: HudSnapshot | None = None
        self.players: list[PlayerRow] = []
        self.store = RecordStore(RECORDS_DIR)
        self.cmds: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_round_key: tuple | None = None
        self._last_round_sig: bytes | None = None      # 回合区域的像素指纹（省 OCR）
        self._last_ocr_ts: float = 0.0                 # 上次轮询 OCR 的时间（限频）
        self._round_misses: int = 0
        self._last_full_check_ts: float = 0.0
        self._no_window_logged: bool = False
        self._pinned_hwnd: int | None = None           # 验证通过的游戏窗口句柄（避免每轮重找）
        self._skip_logged: dict[int, float] = {}       # 各窗口"读不到回合"日志的节流时间
        self._poll_count: int = 0
        self.page_offsets: list[int] = []
        self.last_tf: tuple | None = None              # 归一化返回的 (s, tx, ty)
        self.last_client = None                        # 最近一次截取的客户区矩形

    # ------------------------------------------------------------------ 线程
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="nte-auction", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def post(self, cmd: str, **kw) -> None:
        self.cmds.put((cmd, kw))

    def _loop(self) -> None:
        interval = float(self.s.values.get("poll_interval", 1.0))
        auto = bool(self.s.values.get("auto_capture", True))
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self._drain_commands()
                if auto:
                    self._poll_phase()
            except Exception:
                self.status.phase = "error"
                self.status.message = traceback.format_exc(limit=2)
                self.log(self.status.message)
            self._poll_count += 1
            if self._poll_count % 60 == 0:          # 约每分钟一条心跳，方便判断"到底还活着吗"
                self.log(f"[心跳] 轮询 {self._poll_count} 次 | 窗口={self._pinned_hwnd} "
                         f"| 阶段={self.status.phase} 回合={self.status.round} "
                         f"| 建议={self.status.amount}")
            dt = time.time() - t0
            self._stop.wait(max(0.2, interval - dt))

    def _drain_commands(self) -> None:
        while True:
            try:
                cmd, kw = self.cmds.get_nowait()
            except queue.Empty:
                return
            try:
                {
                    "capture": self.capture,
                    "my_bid": self.record_my_bid,
                    "reveal": self.read_reveal,
                    "settle": self.settle,
                    "reset": self.reset_match,
                    "probe": self.probe,
                }[cmd](**kw)
            except Exception:
                self.status.phase = "error"
                self.status.message = traceback.format_exc(limit=3)
                self.log(self.status.message)

    # ------------------------------------------------------------------ 采集
    def _snap(self, win) -> tuple:
        """截某个窗口的客户区并归一化成 1080p。返回 (图, tf, 客户区矩形)。"""
        from nte_auction.perception import screen
        raw, rect, _note = screen.grab_window(win)
        if bool(self.s.values.get("normalize", True)):
            tgt = tuple(self.s.values.get("normalize_target") or (1920, 1080))
            img, tf = screen.normalize(raw, tgt,
                                       str(self.s.values.get("normalize_resample", "LANCZOS")))
        else:
            img, tf = raw, None
        if self.s.values.get("save_frames"):
            try:
                screen.save_frame(raw, f"raw_{int(time.time())}", FRAMES_DIR)
            except Exception:
                pass
        return img, tf, rect

    def _round_crop(self, img, tf):
        """从（已归一化的）画面里裁出「竞拍第N回合」那一条。"""
        size = img.size
        htf = ((1.0, 1.0, 0.0, 0.0) if tf is not None and size == tuple(
            self.s.values.get("normalize_target") or (1920, 1080))
            else self.hud.transform_for_size(size))
        x0, y0, x1, y1 = layout.box_to_px(self.s.regions["round"], htf, size)
        w, h = x1 - x0, y1 - y0
        return img.crop((x0 + int(w * 0.10), y0 + int(h * 0.10),
                         x1 - int(w * 0.10), y1 - int(h * 0.10)))

    def _pick_window(self):
        """挑出真正的游戏窗口：候选按"像游戏"排序，逐个用画面内容验证。

        只按标题+面积挑是不可靠的：本项目自己的网页标题就带"异环"，
        而且它比游戏窗口还大，会把游戏挤掉 —— 表现就是"程序完全没反应"。
        验证方法：真游戏窗口的「竞拍第N回合」/「竞拍结束」一定读得出来。
        """
        from nte_auction.perception import screen
        if self._pinned_hwnd is not None:
            for win in screen.window_candidates(self.s.window_titles):
                if win.hwnd == self._pinned_hwnd:
                    return win
            self.log("已锁定的游戏窗口不见了，重新找")
            self._pinned_hwnd = None
        cands = screen.window_candidates(self.s.window_titles)
        if not cands:
            return None
        # 前台窗口优先（截屏抓的是屏幕像素：不在前台的窗口，抓到的往往是盖在上面的东西）
        cands.sort(key=lambda w: (0 if screen.is_foreground(w) else 1))
        if len(cands) > 1:
            self.log("候选窗口：" + "；".join(
                f"[{w.title.strip()}] {w.client}" + ("(前台)" if screen.is_foreground(w) else "")
                for w in cands[:5]))
        for win in cands[:5]:
            try:
                img, tf, rect = self._snap(win)
                crop = self._round_crop(img, tf)
                texts = self.hud.ocr_crop_texts(crop)
                rnd = parse_round(texts)
                ended = not rnd and parse_ended(texts)
                if rnd or ended:
                    self._pinned_hwnd = win.hwnd
                    self.log(f"锁定游戏窗口：[{win.title.strip()}] 客户区 {rect}"
                             + (f"（读到 第{rnd}回合）" if rnd else "（结算画面）"))
                    return win
                now = time.time()
                if now - self._skip_logged.get(win.hwnd, 0) > 30:      # 别刷屏
                    self._skip_logged[win.hwnd] = now
                    self.log(f"窗口[{win.title.strip()[:20]}]里读不到竞拍回合"
                             f"（OCR={texts[:2]}）→ 可能不在前台/还没开局")
            except Exception as exc:
                self.log(f"验证窗口[{win.title[:20]}]失败：{exc}")
        return None

    # ------------------------------------------------------------------ 采集
    def _grab(self):
        """截游戏客户区，并按配置**归一化成 1080p**（识别侧从此只有一种画面尺寸）。"""
        from nte_auction.perception import screen
        win = self._pick_window()
        if win is None:
            win = screen.Window(0, "(整屏)", screen.screen_rect())
            self.log("没找到可用的游戏窗口 → 这次退化为整屏截图")
        img, tf, rect = self._snap(win)
        self.last_tf, self.last_client = tf, rect
        return img, rect, f"[{win.title}] {rect}"

    def probe(self) -> None:
        """只读不喂模型：把当前画面能读到的一切打进日志（标定/排错用）。"""
        img, rect, note = self._grab()
        snap = self.hud.read_full(img)
        self.vision.calibrate(img, force=True)
        regs = self.vision.recognize_view(img)
        self.log(f"[probe] {note} {img.size} | {self.vision.debug_grid(img)}")
        self.log(f"[probe] {snap.summary()}")
        self.log(f"[probe] 识别 {len(regs)} 块：" + "  ".join(r.describe() for r in regs[:14]))
        self.status.hud = snap.summary()
        self.status.message = "probe 完成（见日志）"

    # ------------------------------------------------------------------ 相位机
    def _poll_phase(self) -> None:
        """轮询"回合有没有变"。

        关键：OCR 一次要 0.3~1 秒，**绝不能每秒做一次**（否则单核跑满）。
        所以先只截「回合」那一条小区域，比像素指纹；画面没变就直接返回（≈40ms），
        只有指纹变了才做一次 OCR。检测到新回合才去整屏采集。
        """
        from nte_auction.perception import screen
        win = self._pick_window()
        if win is None:
            if not self._no_window_logged:
                self._no_window_logged = True
                self.log("没找到游戏窗口 → 暂停自动轮询"
                         "（进游戏后自动恢复；也可按 F7 / 点悬浮窗「采集」）")
            return
        if self._no_window_logged:
            self._no_window_logged = False
            self.log("检测到游戏窗口，恢复自动轮询")
        # 轮询也要走同一条归一化路径：先截整块再缩，后面全是 1080p 世界
        try:
            img, tf, rect = self._snap(win)
            crop = self._round_crop(img, tf)
        except Exception as exc:
            self.log(f"截画面失败：{exc}")
            return
        self.last_tf, self.last_client = tf, rect
        sig = screen.signature(crop)
        if self._last_round_sig is not None and not screen.sig_changed(self._last_round_sig, sig):
            return                                     # 画面没变：不做 OCR（省 0.5s/次）
        # 就算画面一直在动（动画/弹窗），也限制 OCR 频率，避免吃满 CPU
        now = time.time()
        if now - self._last_ocr_ts < float(self.s.values.get("ocr_min_interval", 1.5)):
            return
        self._last_ocr_ts = now
        self._last_round_sig = sig
        rnd = parse_round(self.hud.ocr_crop_texts(crop))
        if rnd is None:
            self._round_misses = getattr(self, "_round_misses", 0) + 1
            if self._round_misses < 4:
                self._last_round_sig = None           # 可能截到淡入动画：下次重试
                return
            # 反复读不到 → 隔一段时间才做一次"整屏 + 慢速 OCR"的检查（很贵，别频繁做）
            now2 = time.time()
            if now2 - self._last_full_check_ts < float(self.s.values.get("full_check_interval", 15.0)):
                return
            self._last_full_check_ts = now2
            snap = self.hud.read_quick(img)          # 用已经截好的那张，不再重复截屏
            if (snap.phase == "ended" and self.session is not None
                    and self._last_round_key != ("ended",)):
                self._last_round_key = ("ended",)
                self.log("检测到结算画面，自动回填")
                self.settle(img=img)
            return
        self._round_misses = 0
        key = ("playing", rnd)
        if key != self._last_round_key:
            self._last_round_key = key
            self.log(f"检测到 R{rnd}，自动采集")
            self.capture()

    # ------------------------------------------------------------------ 主流程
    def capture(self, img=None, manual_intel: dict | None = None,
                force: bool = False) -> None:
        t_start = time.time()
        self.status.phase = "capturing"
        self.status.notes = []
        try:
            if img is None:
                img, _rect, note = self._grab()
            else:
                note = "已给图"
            t_grab = time.time()

            # —— 闸门：先确认这确实是"竞拍画面"，否则绝不喂模型 ——
            # 抓错窗口/游戏被遮挡/还没开局时，分块算法照样会"认出"一堆花格子，
            # 不拦的话会得到一份 garbage 建议（实测：上层窗口的画面被读出 41 条假观测）。
            try:
                round_texts = self.hud.ocr_crop_texts(self._round_crop(img, self.last_tf))
            except Exception:
                round_texts = []
            rnd_now = parse_round(round_texts)
            ended_now = parse_ended(round_texts)
            if not force and rnd_now is None and not ended_now:
                from nte_auction.perception import screen as _sc
                front = _sc.is_foreground(self.last_client and
                                          _sc.Window(0, "", self.last_client))
                msg = ("没读到「竞拍第N回合」，本次不喂模型。可能原因："
                       + ("游戏窗口不在前台（被别的窗口盖住了）→ 请切回游戏再按 F7；"
                          if not front else "")
                       + "还没进入竞拍画面；或 OCR 区域需要重新标定（tools/calibrate.py）")
                self.status.phase = "error"
                self.status.message = msg
                self.status.notes = [msg]
                self.log(f"[capture] {note} {img.size} | {msg}"
                         + f" | 回合区OCR={round_texts[:2]}")
                return

            # 每局第一拍读全部区域；之后只读"每轮会变"的（估价 + 情报），省 2~3 秒
            first = self.session is None
            want = (("estimate", "assets", "special", "box", "info") if first
                    else ("estimate", "info"))
            prev = self.last_snapshot
            snap = self.hud.read_full(img, which=want)
            if prev is not None:                       # 继承上一拍的不变项
                snap.condition = snap.condition or prev.condition
                snap.crate = snap.crate or prev.crate
                snap.venue = snap.venue or prev.venue
                snap.assets = snap.assets or prev.assets
            self.last_snapshot = snap

            # 网格：标定 + 识别（整仓多页 or 当前视图）
            self.vision.calibrate(img)
            t_cal = time.time()
            if self.s.values.get("three_page"):
                regs = self._capture_pages()
            else:
                regs = self.vision.recognize_view(img, row_offset=0)
            t_rec = time.time()

            # 玩家列表（含"谁是我"）：一局只读一次名字；出价槽只读"已经公示过"的那几列
            if first or not self.players:
                upto = max(0, (snap.round or 1) - 1)
                players = self.hud.read_players(img, snap.tf, upto_round=upto)
                if players:
                    self.players = players
            players = self.players

            # 首帧：先建会话（它会重置网格），再把这次识别结果并进去
            if self.session is None:
                self._begin_match(snap, players or self.players)
            self.grid.merge(regs)

            # 观测
            obs = grid_observations(self.grid)
            intel_obs = self._new_intel_obs(snap, manual_intel)
            obs = obs + intel_obs

            # 对账
            buffs = VALUE_BUFFS.get(snap.condition or "", None)
            verdict = reconcile(self.grid, snap.estimate, item_link(), buffs,
                                partial_view=not bool(self.s.values.get("three_page")))

            # 喂模型
            self.status.phase = "computing"
            self.status.round = snap.round or (self.session.current_round + 1)
            self.status.elapsed = time.time() - t_start
            r = self.status.round
            health = self.session.on_intel(RoundIntel(
                round=r, public=[], private=obs, system_estimate=snap.estimate))
            rec = self.session.recommend()
            t_rec2 = time.time()

            self._fill_status(rec, snap, verdict, obs, health)
            self.status.elapsed = time.time() - t_start
            self.status.phase = "ready"
            self.log(f"[capture] R{r} 采集 {t_grab - t_start:.2f}s 标定 {t_cal - t_grab:.2f}s "
                     f"识别 {t_rec - t_cal:.2f}s 模型 {t_rec2 - t_rec:.2f}s | 建议 {rec.amount:,} "
                     f"[{rec.intent}] | 观测 {len(obs)} 条 | {verdict}")
        except Exception:
            self.status.phase = "error"
            self.status.message = traceback.format_exc(limit=3)
            self.log(self.status.message)

    def _capture_pages(self) -> list:
        """整仓采集：滚到顶 → 截 → 下滚约一屏 → 截 → 滚到底 → 截 → 滚回顶。

        可视区只有 10 行、货仓 25 行 → 至少要 2.5 屏；三张图足够，偏移量由
        perception.pagescan 用"逐格判色"实测（不依赖滚轮格数与行数的换算）。
        """
        from nte_auction.perception import pagescan, screen
        # 滚轮落点是 1080p 基准坐标；归一化过就用 tf 换算回客户区像素，没归一化就按网格换算
        px, py = self.s.scroll_point
        if self.last_tf is not None and self.last_client is not None:
            cx, cy = screen.base_to_client((px, py), self.last_tf)
            point = (self.last_client.left + cx, self.last_client.top + cy)
        elif self.vision.grid:
            ox, oy, cs = self.vision.grid
            point = (ox + 9.5 * cs, oy + 0.5 * cs)
        else:
            point = (0, 0)
        settle = float(self.s.values.get("scroll_settle", 0.35))
        page_notches = int(self.s.values.get("wheel_page", 20))
        screen.scroll_at(point, -60, settle)                 # 滚到顶
        pages = [self._grab()[0]]
        screen.scroll_at(point, page_notches, settle)        # 下滚约一屏
        pages.append(self._grab()[0])
        screen.scroll_at(point, page_notches * 2, settle)    # 滚到底
        pages.append(self._grab()[0])
        screen.scroll_at(point, -(page_notches * 3 + 60), settle)   # 还原到顶
        regs, offsets, _canvas = pagescan.scan_pages(pages, self.vision)
        self.page_offsets = offsets
        self.log(f"[pages] 整仓采集 3 页，实测页首行 = {offsets}，合并后 {len(regs)} 块")
        return regs

    # ------------------------------------------------------------------ 会话
    def _begin_match(self, snap: HudSnapshot, players: list[PlayerRow]) -> None:
        my_seat = next((p.seat for p in players if p.is_me), self.s.my_seat)
        if my_seat is None:
            my_seat = 1
            self.status.notes.append("没认出我的座位（橙色名牌），暂按第1位")
        if len(players) < 2:
            # 玩家列表没读到：退化为"只有我一个座位"的占位设置（模型仍能算，读心层无输入）
            players = [PlayerRow(seat=my_seat, name="我", is_me=True)] + [
                PlayerRow(seat=i, name=f"玩家{i}") for i in range(1, 5) if i != my_seat]
            self.status.notes.append("玩家列表没读全，对手按占位处理")
        seats = tuple(PlayerSeat(seat=p.seat, character=p.name or f"座{p.seat}", name=p.name)
                      for p in sorted(players, key=lambda p: p.seat))
        self.match_no += 1
        self.seed = random.randrange(1, 10 ** 6)
        cond = (snap.condition,) if snap.condition else ()
        self.setup = MatchSetup(
            venue=snap.venue or self.s.venue,
            players=seats, my_seat=my_seat,
            my_character=self.s.my_character or (players[my_seat - 1].name if players else "我"),
            my_assets=snap.assets or 10_000_000,
            conditions=cond, crate=snap.crate or "",
        )
        cfg = SessionConfig(n_particles=self.s.n_particles, seed=self.seed,
                            rich_threshold=2_000_000)
        self.session = MatchSession(cfg, self.setup, self.spawn)
        self.grid = FrameGrid()
        self.intel_seen.clear()
        self.my_bids.clear()
        self.revealed.clear()
        self.store = RecordStore(RECORDS_DIR)
        self.log(f"[match] 第{self.match_no}局开始：{self.setup.venue} "
                 f"条件{self.setup.conditions} 箱{self.setup.crate} 我=座{my_seat} "
                 f"资产{self.setup.my_assets:,} seed={self.seed}")

    def _new_intel_obs(self, snap: HudSnapshot, manual: dict | None = None):
        intel = dict(snap.intel)
        if manual:
            intel.update(manual)
        fresh = {k: v for k, v in intel.items() if self.intel_seen.get(k) != v}
        self.intel_seen.update(fresh)
        if fresh:
            self.log("[intel] 新情报：" + " ".join(f"{k}={v:,}" for k, v in fresh.items()))
        safe_only = not bool(self.s.values.get("feed_numeric_obs", False))
        return intel_to_observations(fresh, safe_only=safe_only)

    # ------------------------------------------------------------------ 出价/公示/结算
    def record_my_bid(self, amount: int | None = None) -> None:
        if self.session is None:
            return
        r = self.status.round or self.session.current_round
        if amount is None:
            amount = self.status.amount or 0
        self.my_bids[r] = int(amount)
        self.session.on_my_bid(int(amount))
        self.log(f"[bid] R{r} 我方出价记录 {amount:,}")

    def read_reveal(self, round_no: int | None = None) -> None:
        if self.session is None:
            return
        img, _rect, _note = self._grab()
        snap = self.hud.read_full(img, which=("round",))
        r = round_no or (snap.round or self.session.current_round)
        target = r - 1 if (snap.round == r and snap.phase == "playing" and r > 1) else r
        # 只读需要的那一列（每列 4 个 OCR，别再读全部 5 列）
        players = self.hud.read_players(img, snap.tf, only=target)
        bids: dict[int, int] = {}
        ranks: dict[int, int] = {}
        for p in players:
            idx = target - 1
            if 0 <= idx < len(p.slots):
                if p.bids[idx] is not None:
                    bids[p.seat] = p.bids[idx]
                elif p.ranks[idx] is not None:
                    ranks[p.seat] = p.ranks[idx]
        if bids and self.setup and self.setup.my_seat in bids and self.my_bids.get(target):
            bids[self.setup.my_seat] = self.my_bids[target]     # 我方用精确值覆盖 OCR 的近似值
        if not bids and not ranks:
            self.status.notes.append(f"R{target} 公示没读到")
            self.log(f"[reveal] R{target} 没读到公示")
            return
        reveal = BidsReveal(round=target, bids=bids or None, ranks=ranks or None)
        self.revealed[target] = reveal
        self.session.on_reveal(reveal)
        self.log(f"[reveal] R{target} " + ("出价 " + str(bids) if bids else "名次 " + str(ranks)))

    def settle(self, img=None) -> None:
        if self.session is None:
            return
        if img is None:
            img, _rect, _note = self._grab()
        snap = self.hud.read_full(img)
        self.vision.calibrate(img)
        regs = self.vision.recognize_view(img, row_offset=0)
        self.grid.merge(regs)
        items = []
        for name in self.grid.items():
            it = next((x for x in self.catalog.items if x.name == name), None)
            if it is not None:
                items.append(it)
        st = snap.settlement or {}
        winner_name = st.get("winner_name")
        winner_seat = None
        if winner_name:
            for p in self.players:
                if p.name and (p.name in winner_name or winner_name in p.name):
                    winner_seat = p.seat
                    break
        settlement = Settlement(
            true_items=items or None,
            true_value=st.get("true_value"),
            final_price=st.get("final_price"),
            winner_seat=winner_seat,
        )
        regret = self.session.on_settle(settlement)
        path = self.session.export(self.store)
        self.status.phase = "ended"
        self.status.message = f"已结算并落盘：{path.name}"
        if regret and regret.get("ok"):
            self.status.notes = [f"事后最优 R{regret['best_round']['round']} "
                                 f"成本 {regret['best_round']['cost']:,}" if regret.get("best_round") else "",
                                 f"遗憾 {regret.get('regret')}"]
        self.log(f"[settle] 真值 {settlement.true_value} 成交 {settlement.final_price} "
                 f"胜者 座{winner_seat} → {path}")
        # 本局结束：清空会话，下一次采集自动开新局（网格/情报/出价全部重置）
        self.session = None
        self._last_round_key = ("ended",)

    def reset_match(self) -> None:
        self.session = None
        self.setup = None
        self.grid = FrameGrid()
        self.intel_seen.clear()
        self.my_bids.clear()
        self.player_names = []
        self._last_round_key = None
        self.status = Status()
        self.log("[reset] 已清空，等待下一局")

    # ------------------------------------------------------------------ 状态
    def _fill_status(self, rec: Recommendation, snap: HudSnapshot, verdict,
                     obs, health: float) -> None:
        s = self.status
        v = rec.value
        s.match_no = self.match_no
        s.round = rec.round
        s.round_multiplier = MULTIPLIERS.get(rec.round, 1.0)
        s.amount = rec.amount
        s.intent = rec.intent
        s.raw_amount = rec.raw_amount
        s.value_mean = v.mean
        s.p10, s.p50, s.p90 = v.p10, v.p50, v.p90
        s.p_rich = v.p_rich
        s.rich_threshold = v.rich_threshold
        s.win_prob = rec.win_prob
        s.expected_profit = rec.expected_profit
        s.alternatives = list(rec.alternatives[:3])
        s.contingency = list(rec.contingency)
        s.rationale = rec.rationale
        s.estimate = snap.estimate
        s.selfcheck = str(verdict)
        s.selfcheck_ok = (None if verdict.partial or snap.estimate is None else verdict.ok)
        s.hud = snap.summary()
        s.readouts = [o.describe() for o in obs]
        s.grid_ascii = self.grid.ascii()
        s.particles = v.n_particles
        s.degraded = self.session.belief.degraded if self.session else False
        s.items_seen = len(self.grid.items())
        s.keypad_hint = keypad_hint(rec.amount)
        if self.session is not None:
            est = estimate_from_regions(self.grid.regions, item_link(),
                                       VALUE_BUFFS.get(snap.condition or "", None))
            s.notes = list(dict.fromkeys(s.notes + verdict.note.split("；") if verdict.note else s.notes))
            s.notes.append("自检明细：" + est.describe(3)) if not verdict.ok else None


def _scroll(notches: int) -> None:
    """给"整仓三页"用：在仓库区域滚动滚轮。"""
    try:
        from nte_auction.perception.vendor import inputctl  # 可选依赖，没有就跳过
        inputctl.wheel(notches)
    except Exception:
        pass
