"""P4 真实手：固定动作 → 受窗口守卫保护的原语 → ``InputReceipt``。

只做固定动作、不读屏、不判断游戏效果、不等待页面变化、不自动重试。固定动作的
输入序列由 [layout.py](layout.py) 的集中布局与步骤编排决定；是否继续/重试由
神经中枢依据眼睛确认决定。

重要安全语义：
- 每个原语发送前都重新过 ``WindowGuard``；前台不是游戏、窗口/进程身份改变、
  客户区尺寸与标定不符、DPI 感知不可用时绝不发送输入；
- 不可撤销的 ``submit_bid`` / ``confirm_exit`` 等只发送一次确认点击；中途失败
  返回 ``UNCERTAIN`` 而不是重试；
- 出价面板的“打开一次”状态只用于避免在已打开面板上重复点后面的「出价」按钮；
  面板是否真的显示、金额是否一致仍由眼睛/中枢确认。
"""

from __future__ import annotations

import re
from typing import Protocol

from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import (
    ActionKind,
    DispatchStatus,
    InstrumentGroup,
    InstrumentId,
    Venue,
)

from .input import (
    ActionRun,
    GuardedInput,
    InputDriver,
    SystemClock,
    Win32InputDriver,
)
from .layout import (
    DEFAULT_CALIBRATION,
    CalibrationProfile,
    DesignPoint,
    GridScrollTarget,
    UiTarget,
    city_life_scroll_plan,
    instrument_group_navigation,
    map_key_vk,
)
from .window import (
    GuardCheck,
    WindowGuard,
    Win32WindowBackend,
)

_ATTEMPT_ROUND_RE: re.Pattern[str] = re.compile(r"-r([0-6])-a\d+-")


class _HandClock(Protocol):
    """仅用于构造默认对象；实际传 ``SystemClock``/假时钟。"""

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class GameHand:
    """当前游戏版本的固定动作手（P4 标定 2026-12-20，1920×1080 窗口化）。

    使用前可通过 ``bind_window()`` 绑定窗口；否则第一次动作会自动定位并绑定当前
    ``HTGame.exe`` 窗口。若游戏重启换了 HWND，必须显式重新 ``bind_window()``。
    """

    def __init__(
        self,
        *,
        calibration: CalibrationProfile = DEFAULT_CALIBRATION,
        guard: WindowGuard | None = None,
        driver: InputDriver | None = None,
        clock: _HandClock | None = None,
        instrument_group: InstrumentGroup | None = None,
        initial_round: int = 0,
    ) -> None:
        if not isinstance(calibration, CalibrationProfile):
            raise ValueError("calibration 必须是 CalibrationProfile")
        if instrument_group is not None and not isinstance(
            instrument_group, InstrumentGroup
        ):
            raise ValueError("instrument_group 必须是 InstrumentGroup 或 None")
        if (
            not isinstance(initial_round, int)
            or isinstance(initial_round, bool)
            or not 0 <= initial_round <= 6
        ):
            raise ValueError("initial_round 必须在 0..6")
        effective_clock: _HandClock = clock if clock is not None else SystemClock()
        effective_guard: WindowGuard
        if guard is None:
            effective_guard = WindowGuard(
                Win32WindowBackend(), calibration=calibration
            )
        else:
            if not isinstance(guard, WindowGuard):
                raise ValueError("guard 必须是 WindowGuard")
            if guard.calibration != calibration:
                raise ValueError("guard 的标定配置必须与 GameHand 一致")
            effective_guard = guard
        effective_driver: InputDriver
        if driver is None:
            effective_driver = Win32InputDriver()
        else:
            effective_driver = driver
        self._calibration: CalibrationProfile = calibration
        self._guard: WindowGuard = effective_guard
        self._clock: _HandClock = effective_clock
        self._guarded: GuardedInput = GuardedInput(
            effective_guard,
            effective_driver,
            calibration=calibration,
            clock=effective_clock,
        )
        self._instrument_group: InstrumentGroup | None = instrument_group
        self._round_context: int = initial_round
        self._bid_panel_open: bool = False
        self._bid_panel_round: int = -1
        self._entered_amount: int = 0
        self._entered_round: int = -1
        self._submitted_rounds: set[int] = set()
        self._confirmed_exit_rounds: set[int] = set()

    # ── 只读上下文/绑定 ──────────────────────────────────────────────────────
    @property
    def calibration(self) -> CalibrationProfile:
        return self._calibration

    @property
    def guard(self) -> WindowGuard:
        return self._guard

    @property
    def guarded_input(self) -> GuardedInput:
        return self._guarded

    @property
    def instrument_group(self) -> InstrumentGroup | None:
        return self._instrument_group

    def bind_window(self, handle: int | None = None) -> GuardCheck:
        """定位/绑定游戏窗口（只读）；不会发送输入或激活窗口。"""
        return self._guard.bind(handle)

    def set_instrument_group(self, group: InstrumentGroup) -> None:
        """显式设置当前已核对的仪器组（供 P7 按 RunConfig 接线）。"""
        if not isinstance(group, InstrumentGroup):
            raise ValueError("group 必须是 InstrumentGroup")
        self._instrument_group = group

    def set_round_context(self, round_no: int) -> None:
        """没有 ``-rN-aXXXX-`` attempt_id 时使用的回合上下文。"""
        if (
            not isinstance(round_no, int)
            or isinstance(round_no, bool)
            or not 0 <= round_no <= 6
        ):
            raise ValueError("round_no 必须在 0..6")
        self._round_context = round_no

    def _round_for(self, attempt_id: str) -> int:
        # 自动化中枢生成的 attempt_id 形如 run-g1-r2-a0007-enter_bid_amount。
        matches: list[str] = _ATTEMPT_ROUND_RE.findall(attempt_id)
        if matches:
            return int(matches[-1])
        return self._round_context

    def _begin(
        self, attempt_id: str, action: ActionKind, target: str
    ) -> ActionRun:
        if not isinstance(attempt_id, str) or not attempt_id:
            raise ValueError("attempt_id 必须是非空 str")
        return ActionRun(
            self._guarded,
            attempt_id=attempt_id,
            action=action,
            target=target,
            round_no=self._round_for(attempt_id),
            clock=self._clock,
        )

    def _refused(
        self,
        attempt_id: str,
        action: ActionKind,
        target: str,
        error: str,
    ) -> InputReceipt:
        if not isinstance(attempt_id, str) or not attempt_id:
            raise ValueError("attempt_id 必须是非空 str")
        return InputReceipt(
            attempt_id=attempt_id,
            action=action,
            target=target,
            round_no=self._round_for(attempt_id),
            dispatch_status=DispatchStatus.NOT_SENT,
            sent_at=0.0,
            error=error,
        )

    def _click_target(self, run: ActionRun, target: UiTarget) -> bool:
        return run.click(self._calibration.target(target))

    def _reset_bid_state(self) -> None:
        self._bid_panel_open = False
        self._bid_panel_round = -1
        self._entered_amount = 0
        self._entered_round = -1

    # ── 导航/准备 ───────────────────────────────────────────────────────────
    def open_auction_home(self, attempt_id: str) -> InputReceipt:
        """大世界主画面 → M 打开地图 → 都市闲趣 → 滚到底 → 即刻落槌 → 拍卖主页。

        仅从已确认的“大世界主画面（地图未打开）”使用；从结算/退出返回主页的流程
        由中枢等待眼睛确认页面，不在本动作里猜测。
        """
        run: ActionRun = self._begin(
            attempt_id, ActionKind.OPEN_AUCTION_HOME, "auction_home"
        )
        run.press_key(map_key_vk())
        run.pause(0.95)
        run.click(self._calibration.target(UiTarget.MAP_CITY_LIFE_BUTTON))
        run.pause(1.0)
        scroll_point: DesignPoint
        notches: int
        card_point: DesignPoint
        scroll_point, notches, card_point = city_life_scroll_plan()
        run.scroll(scroll_point, notches)
        run.pause(0.8)
        run.click(card_point)
        run.pause(1.7)
        return run.finish()

    def select_venue(self, attempt_id: str, venue: Venue) -> InputReceipt:
        if not isinstance(venue, Venue):
            return self._refused(
                attempt_id,
                ActionKind.SELECT_VENUE,
                "invalid_venue",
                f"venue 必须是 Venue：{venue!r}",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SELECT_VENUE, venue.value
        )
        self._click_target(run, UiTarget.HOME_SELECT_VENUE)
        run.pause(0.8)
        run.click(self._calibration.venue_point(venue))
        run.pause(0.85)
        return run.finish()

    def select_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        """主页 → 仪器组弹层 → 定位目标组 → 底部按钮 → 二级确认。

        目标组已有剩余次数时底部是「使用」，没有二级确认；购买时是
        「购买并使用」并弹确认框。两者底部按钮坐标相同；动作尾部固定点击确认
        位置：有确认框时确认购买，没有确认框时该点落在主页空白处（无害）。
        这是保留的完整盲操作兼容入口；实时 P7 编排走 ``open_instrument_panel``
        → ``scroll_instrument_group_list`` → ``select_instrument_group_row`` →
        ``activate_instrument_group``，每一步都由眼睛确认后再继续。
        """
        if not isinstance(group, InstrumentGroup):
            return self._refused(
                attempt_id,
                ActionKind.SELECT_INSTRUMENT_GROUP,
                "invalid_instrument_group",
                f"group 必须是 InstrumentGroup：{group!r}",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SELECT_INSTRUMENT_GROUP, group.value
        )
        self._click_target(run, UiTarget.HOME_INSTRUMENT_CARD)
        run.pause(0.85)
        self._append_group_navigation(run, group)
        self._click_target(run, UiTarget.INSTRUMENT_GROUP_ACTION)
        run.pause(1.25)
        self._click_target(run, UiTarget.DIALOG_CONFIRM)
        run.pause(0.7)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is DispatchStatus.SENT:
            self._instrument_group = group
        return receipt

    def refill_instruments(
        self, attempt_id: str, instrument_ids: tuple[InstrumentId, ...]
    ) -> InputReceipt:
        """主页 → 当前仪器组弹层（部分使用时置顶）→ 一键补全 → 确认。

        调用前提：眼睛已确认**页面当前装备组**有已使用仪器（情况2），中枢传入
        该组的缺失仪器列表。手不判断“缺少”、也不自行核对组名（P7 首次换组规则
        允许先补全主页上的旧组再切换，旧组未必等于配置组）；补全效果以眼睛
        复核为准。仍只做一次固定的“一键补全 → 确认”，绝不重复购买。
        """
        if not isinstance(instrument_ids, tuple) or not instrument_ids:
            return self._refused(
                attempt_id,
                ActionKind.REFILL_INSTRUMENTS,
                "refill:none",
                "refill_instruments 需要非空的 missing InstrumentId 元组",
            )
        for item in instrument_ids:
            if not isinstance(item, InstrumentId):
                return self._refused(
                    attempt_id,
                    ActionKind.REFILL_INSTRUMENTS,
                    "invalid_instrument",
                    f"missing 元素必须是 InstrumentId：{item!r}",
                )
        group: InstrumentGroup | None = self._instrument_group
        if group is None:
            return self._refused(
                attempt_id,
                ActionKind.REFILL_INSTRUMENTS,
                "refill:none",
                "未配置当前仪器组，拒绝补全",
            )
        target: str = ",".join(item.value for item in instrument_ids)
        run: ActionRun = self._begin(
            attempt_id, ActionKind.REFILL_INSTRUMENTS, target
        )
        self._click_target(run, UiTarget.HOME_INSTRUMENT_CARD)
        run.pause(0.85)
        self._append_refill_steps(run)
        return run.finish()

    def refill_instruments_in_open_panel(
        self, attempt_id: str, group_label: str
    ) -> InputReceipt:
        """面板已打开且底部为「一键补全」时：点补全 → 确认（不再点卡片）。

        用于 P7 实时编排复用已经打开并核对过的面板，避免“开→关→再开”。
        ``group_label`` 只用于回执/诊断（可为不在支持枚举中的旧组原始组名），
        不参与判断是否补全；调用方必须先由画面确认“一键补全”存在。
        """
        if not isinstance(group_label, str) or not group_label.strip():
            return self._refused(
                attempt_id,
                ActionKind.REFILL_INSTRUMENTS,
                "refill:none",
                "group_label 必须是非空字符串",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.REFILL_INSTRUMENTS, group_label.strip()
        )
        self._append_refill_steps(run)
        return run.finish()

    def _append_refill_steps(self, run: ActionRun) -> None:
        self._click_target(run, UiTarget.INSTRUMENT_GROUP_ACTION)
        run.pause(0.9)
        self._click_target(run, UiTarget.DIALOG_CONFIRM)
        run.pause(1.25)

    def _append_group_navigation(
        self, run: ActionRun, group: InstrumentGroup
    ) -> None:
        """把左侧列表定位到目标组并点击目标卡（仅预览，不点底部按钮）。"""
        navigation = instrument_group_navigation(group)
        for point, notches in navigation.scrolls:
            run.scroll(point, notches)
            run.pause(0.55)
        run.click(self._calibration.group_row_point(group))
        run.pause(0.5)

    def scroll_instrument_group_list(
        self, attempt_id: str, notches: int
    ) -> InputReceipt:
        """在仪器组弹层左侧列表滚动（+ 到顶 / - 到底；最多 80 格）。

        与 ``scroll_instrument_panel``（右侧仪器行清单）区分：本动作只动左侧
        组列表。实时编排先滚动 → 眼睛核对目标组名出现 → 再单独点击目标行。
        """
        target_text: str = f"group_list:{notches}"
        if (
            not isinstance(notches, int)
            or isinstance(notches, bool)
            or notches == 0
            or abs(notches) > 80
        ):
            return self._refused(
                attempt_id,
                ActionKind.SCROLL_INSTRUMENT_PANEL,
                target_text,
                "notches 必须是 -80..-1 或 1..80 的非零整数",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SCROLL_INSTRUMENT_PANEL, target_text
        )
        run.scroll(
            self._calibration.target(UiTarget.HOME_INSTRUMENT_GROUP_LIST_SCROLL_AREA),
            notches,
        )
        run.pause(0.35)
        return run.finish()

    def select_instrument_group_row(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        """左侧列表已定位后，点击目标组卡片仅预览（不点底部使用/购买/补全）。"""
        if not isinstance(group, InstrumentGroup):
            return self._refused(
                attempt_id,
                ActionKind.PREVIEW_INSTRUMENT_GROUP,
                "invalid_instrument_group",
                f"group 必须是 InstrumentGroup：{group!r}",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.PREVIEW_INSTRUMENT_GROUP, group.value
        )
        run.click(self._calibration.group_row_point(group))
        run.pause(0.4)
        return run.finish()

    def activate_instrument_group(
        self,
        attempt_id: str,
        group: InstrumentGroup,
        *,
        needs_purchase: bool,
    ) -> InputReceipt:
        """预览已核对为目标组后：点底部「使用/购买并使用」；仅购买时点确认。

        ``needs_purchase`` 必须由眼睛读到的底部文案决定（含「购买」），手不
        自行猜测；「使用」路径不再盲点确认位置，少一次多余输入。
        """
        if not isinstance(group, InstrumentGroup):
            return self._refused(
                attempt_id,
                ActionKind.SELECT_INSTRUMENT_GROUP,
                "invalid_instrument_group",
                f"group 必须是 InstrumentGroup：{group!r}",
            )
        if not isinstance(needs_purchase, bool):
            return self._refused(
                attempt_id,
                ActionKind.SELECT_INSTRUMENT_GROUP,
                group.value,
                "needs_purchase 必须是 bool",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SELECT_INSTRUMENT_GROUP, group.value
        )
        self._click_target(run, UiTarget.INSTRUMENT_GROUP_ACTION)
        run.pause(0.85)
        if needs_purchase:
            self._click_target(run, UiTarget.DIALOG_CONFIRM)
            run.pause(0.8)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is DispatchStatus.SENT:
            self._instrument_group = group
        return receipt

    def start_game(self, attempt_id: str) -> InputReceipt:
        """主页「开始匹配」→ 确认扣入场费；不等待匹配/加载，由眼睛确认进局。"""
        run: ActionRun = self._begin(
            attempt_id, ActionKind.START_GAME, "start_game"
        )
        self._click_target(run, UiTarget.HOME_START_MATCH)
        run.pause(0.95)
        self._click_target(run, UiTarget.DIALOG_CONFIRM)
        run.pause(0.5)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            # 开始匹配已发出（含 UNCERTAIN）即进入新一局事务：清掉上一局的
            # 同回合一次性锁，否则下一局会被旧回合锁安全但无谓地拒绝。
            self._reset_bid_state()
            self._submitted_rounds.clear()
            self._confirmed_exit_rounds.clear()
            self._round_context = 1
        return receipt

    # ── 只读核对辅助（P7）：打开/滚动/关闭仪器组弹层；不点组、不购买、不补全 ──
    def open_instrument_panel(self, attempt_id: str) -> InputReceipt:
        """在拍卖主页打开当前仪器组弹层，仅用于读取可用仪器。"""
        run: ActionRun = self._begin(
            attempt_id, ActionKind.OPEN_INSTRUMENT_PANEL, "instrument_panel"
        )
        self._click_target(run, UiTarget.HOME_INSTRUMENT_CARD)
        run.pause(0.9)
        return run.finish()

    def preview_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        """打开弹层并把列表预览到指定仪器组；**不点底部使用/购买/补全、不做确认**。

        主页“仪器组弹层”打开时左侧列表位置可能回到顶部（例如刚补全后不再置顶），
        直接读会读到初级组。本动作复用 ``select_instrument_group`` 的左侧滚动与
        行点击坐标：点击行只是预览，不是装备/购买；装备仍只由 bottom action 发生。
        P7 只在 HUD 已确认当前装备组 == ``group`` 时用它读取该组可用仪器。
        """
        if not isinstance(group, InstrumentGroup):
            return self._refused(
                attempt_id,
                ActionKind.PREVIEW_INSTRUMENT_GROUP,
                "invalid_instrument_group",
                f"group 必须是 InstrumentGroup：{group!r}",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.PREVIEW_INSTRUMENT_GROUP, group.value
        )
        self._click_target(run, UiTarget.HOME_INSTRUMENT_CARD)
        run.pause(0.85)
        self._append_group_navigation(run, group)
        run.pause(0.85)
        return run.finish()

    def scroll_instrument_panel(
        self, attempt_id: str, notches: int
    ) -> InputReceipt:
        """在弹层右侧清单区域滚动（正数向上、负数向下；最多 80 格）。"""
        target_text: str = f"notches={notches}"
        if (
            not isinstance(notches, int)
            or isinstance(notches, bool)
            or notches == 0
            or abs(notches) > 80
        ):
            return self._refused(
                attempt_id,
                ActionKind.SCROLL_INSTRUMENT_PANEL,
                target_text,
                "notches 必须是 -80..-1 或 1..80 的非零整数",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SCROLL_INSTRUMENT_PANEL, target_text
        )
        run.scroll(
            self._calibration.target(UiTarget.HOME_INSTRUMENT_PANEL_SCROLL_AREA),
            notches,
        )
        run.pause(0.8)
        return run.finish()

    def close_instrument_panel(self, attempt_id: str) -> InputReceipt:
        """关闭当前仪器组弹层；只读核对流程收尾用，不选择/购买仪器。"""
        run: ActionRun = self._begin(
            attempt_id, ActionKind.CLOSE_INSTRUMENT_PANEL, "instrument_panel_close"
        )
        self._click_target(run, UiTarget.HOME_INSTRUMENT_PANEL_CLOSE)
        run.pause(0.7)
        return run.finish()

    # ── 回合内：道具/举报/退出 ──────────────────────────────────────────────
    def use_instrument(
        self, attempt_id: str, instrument_id: InstrumentId
    ) -> InputReceipt:
        """回合页 → 「仪器」→ 选择当前配置组的指定仪器行 → 「使用」。

        只有 6 件组的局内仪器列表带滚动条：第 6 行先滚到底，前 5 行先滚到顶
        （游戏会记住上次滚动位置）。3 件/5 件组直接可见、没有滚动条，不能点
        滚动条列——点在列表空白会被游戏当作点弹层外面而直接关闭仪器窗口。
        """
        if not isinstance(instrument_id, InstrumentId):
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                "invalid_instrument",
                f"instrument_id 必须是 InstrumentId：{instrument_id!r}",
            )
        if self._instrument_group is None:
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                instrument_id.value,
                "未配置当前仪器组，不能按位置点击局内仪器行",
            )
        if instrument_id not in self._instrument_group.instruments:
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                instrument_id.value,
                f"{instrument_id.value} 不属于当前配置的 {self._instrument_group.value}，拒绝盲点",
            )
        try:
            row_point: DesignPoint = self._calibration.round_instrument_point(
                self._instrument_group, instrument_id
            )
        except ValueError as exc:
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                instrument_id.value,
                f"没有已完成实机标定的仪器行：{exc}",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.USE_INSTRUMENT, instrument_id.value
        )
        self._click_target(run, UiTarget.ROUND_INSTRUMENT_BUTTON)
        run.pause(0.8)
        if self._calibration.round_instrument_requires_scroll(
            self._instrument_group, instrument_id
        ):
            # 第 6 行位于列表底部以下；先点滚动条底部箭头把列表滚到底再点该行。
            self._click_target(run, UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_BOTTOM)
            run.pause(0.7)
        elif self._calibration.round_instrument_uses_scrollbar(
            self._instrument_group
        ):
            # 游戏会记住仪器列表上次的滚动位置（P4 实机曾滚到底用第 6 行）；若
            # 不归零，第 2 行坐标会命中滚动后上移的列表行。先点顶部箭头到顶，
            # 再按固定标定行点击。只有 6 件组有滚动条，3/5 件组绝不能点这一列。
            self._click_target(run, UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_TOP)
            run.pause(0.45)
        run.click(row_point)
        run.pause(0.4)
        self._click_target(run, UiTarget.INSTRUMENT_USE_BUTTON)
        run.pause(0.7)
        return run.finish()

    def open_report(self, attempt_id: str) -> InputReceipt:
        run: ActionRun = self._begin(
            attempt_id, ActionKind.OPEN_REPORT, "report"
        )
        self._click_target(run, UiTarget.ROUND_REPORT_BUTTON)
        run.pause(0.8)
        return run.finish()

    def close_report(self, attempt_id: str) -> InputReceipt:
        run: ActionRun = self._begin(
            attempt_id, ActionKind.CLOSE_REPORT, "report"
        )
        self._click_target(run, UiTarget.REPORT_CLOSE_BUTTON)
        run.pause(0.8)
        return run.finish()

    def open_exit_confirm(self, attempt_id: str) -> InputReceipt:
        round_no: int = self._round_for(attempt_id)
        if round_no in self._confirmed_exit_rounds:
            return self._refused(
                attempt_id,
                ActionKind.OPEN_EXIT_CONFIRM,
                "round_exit",
                "本回合的退出确认已经发出过，不重复打开/确认退出",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.OPEN_EXIT_CONFIRM, "round_exit"
        )
        self._click_target(run, UiTarget.ROUND_EXIT_BUTTON)
        run.pause(0.85)
        return run.finish()

    def confirm_exit(self, attempt_id: str) -> InputReceipt:
        round_no: int = self._round_for(attempt_id)
        if round_no in self._confirmed_exit_rounds:
            return self._refused(
                attempt_id,
                ActionKind.CONFIRM_EXIT,
                "exit_confirm",
                "本回合的退出确认已经发出过；手不重复点击确认退出",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.CONFIRM_EXIT, "exit_confirm"
        )
        self._click_target(run, UiTarget.DIALOG_CONFIRM)
        run.pause(0.8)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self._confirmed_exit_rounds.add(round_no)
            self._reset_bid_state()
            self._round_context = 0
        return receipt

    # ── 出价 ────────────────────────────────────────────────────────────────
    def clear_bid_amount(self, attempt_id: str) -> InputReceipt:
        """确保出价输入层已打开并点「清空」。

        中枢首次调用时输入层尚未打开（正常回合页）；若金额回读不一致重试，输入层
        仍开着，后续调用只点「清空」，不在遮罩下重复点「出价」。
        """
        round_no: int = self._round_for(attempt_id)
        if round_no in self._submitted_rounds:
            return self._refused(
                attempt_id,
                ActionKind.CLEAR_BID_AMOUNT,
                "bid_amount",
                "本回合的出价提交已经发出过，不再打开/清空出价面板",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.CLEAR_BID_AMOUNT, "bid_amount"
        )
        panel_known_open: bool = (
            self._bid_panel_open and self._bid_panel_round == round_no
        )
        if not panel_known_open:
            self._click_target(run, UiTarget.ROUND_BID_BUTTON)
            run.pause(0.8)
        self._click_target(run, UiTarget.BID_CLEAR_BUTTON)
        run.pause(0.5)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is DispatchStatus.SENT:
            # 只有整条“打开+清空”SENT 才把面板记为可输入状态；首击 UNCERTAIN
            # 或清空失败后都不允许 enter/submit，避免向尚未确认的面板盲点。
            self._bid_panel_open = True
            self._bid_panel_round = round_no
            self._entered_amount = 0
            self._entered_round = -1
        else:
            self._reset_bid_state()
        return receipt

    def enter_bid_amount(self, attempt_id: str, amount: int) -> InputReceipt:
        target: str = (
            str(amount) if isinstance(amount, int) and not isinstance(amount, bool) else "invalid_amount"
        )
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            return self._refused(
                attempt_id,
                ActionKind.ENTER_BID_AMOUNT,
                target,
                f"出价金额必须是正整数：{amount!r}",
            )
        digits: str = str(amount)
        if len(digits) > self._calibration.max_bid_digits:
            return self._refused(
                attempt_id,
                ActionKind.ENTER_BID_AMOUNT,
                target,
                f"金额位数 {len(digits)} 超过当前标定的输入位数上限 "
                f"{self._calibration.max_bid_digits}",
            )
        round_no: int = self._round_for(attempt_id)
        if round_no in self._submitted_rounds:
            return self._refused(
                attempt_id,
                ActionKind.ENTER_BID_AMOUNT,
                target,
                "本回合的出价提交已经发出过，不再输入金额",
            )
        if not (self._bid_panel_open and self._bid_panel_round == round_no):
            return self._refused(
                attempt_id,
                ActionKind.ENTER_BID_AMOUNT,
                target,
                "出价输入层未处于已打开状态；必须先 clear_bid_amount 成功后再输入",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.ENTER_BID_AMOUNT, target
        )
        for digit in digits:
            run.click(self._calibration.digit_point(digit))
            run.pause(0.13)
        run.pause(0.35)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is DispatchStatus.SENT:
            self._entered_amount = amount
            self._entered_round = round_no
        return receipt

    def submit_bid(self, attempt_id: str) -> InputReceipt:
        """金额已由中枢回读确认后，点击一次「确认出价」；绝不重试。"""
        round_no: int = self._round_for(attempt_id)
        if round_no in self._submitted_rounds:
            return self._refused(
                attempt_id,
                ActionKind.SUBMIT_BID,
                "bid_confirm",
                "本回合的出价提交已经发出过；手绝不重复点击确认出价",
            )
        if not (self._bid_panel_open and self._bid_panel_round == round_no):
            return self._refused(
                attempt_id,
                ActionKind.SUBMIT_BID,
                "bid_confirm",
                "出价输入层未处于已打开状态，拒绝盲点「确认出价」",
            )
        if self._entered_round != round_no or self._entered_amount <= 0:
            return self._refused(
                attempt_id,
                ActionKind.SUBMIT_BID,
                "bid_confirm",
                "本回合尚未成功输入正数出价金额，拒绝盲点「确认出价」",
            )
        target: str = str(self._entered_amount)
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SUBMIT_BID, target
        )
        self._click_target(run, UiTarget.BID_CONFIRM_BUTTON)
        run.pause(0.5)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            # 确认点击已发出：输入层会关闭/提交；不论效果是否被眼睛确认，手都不重试。
            self._submitted_rounds.add(round_no)
            self._reset_bid_state()
        return receipt

    # ── 结算/网格 ───────────────────────────────────────────────────────────
    def leave_settlement(self, attempt_id: str) -> InputReceipt:
        """结算页：点「跳过动画」（最终态下已置灰，点击无副作用）→ 点「退出」。

        退出点击后游戏进入加载/返回大世界（实机约十余秒），手不等待结果；由中枢
        用眼睛确认回到主页，并给加载留足观察超时。
        """
        run: ActionRun = self._begin(
            attempt_id, ActionKind.LEAVE_SETTLEMENT, "auction_home"
        )
        self._click_target(run, UiTarget.SETTLEMENT_SKIP_BUTTON)
        run.pause(1.2)
        self._click_target(run, UiTarget.SETTLEMENT_EXIT_BUTTON)
        run.pause(0.7)
        receipt: InputReceipt = run.finish()
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self._reset_bid_state()
            self._round_context = 0
        return receipt

    def skip_settlement_animation(self, attempt_id: str) -> InputReceipt:
        """结算页先“跳过动画”以尽快露出最终 HUD/网格；不点退出，不离开结算页。"""
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SKIP_SETTLEMENT_ANIMATION, "settlement_skip"
        )
        self._click_target(run, UiTarget.SETTLEMENT_SKIP_BUTTON)
        run.pause(1.2)
        return run.finish()

    def scroll_grid(
        self, attempt_id: str, target: GridScrollTarget
    ) -> InputReceipt:
        """把网格直接点到顶/中/底三页（2026-12-20 实机标定，不用滚轮）。

        三页覆盖沿用达芙计算器的 0 / 8 / 15 行方案：顶页 1-10 行、中页 9-18 行、
        底页 16-25 行（相邻页分别重叠 2 行和 3 行）。点击滚动条轨道可把滑块
        中心定位到目标；中页必须先回顶再点轨道中点，避免当前滑块覆盖目标点。
        滚轮滚动量受动画/丢格影响，因此采样动作不使用滚轮。
        """
        if not isinstance(target, GridScrollTarget):
            return self._refused(
                attempt_id,
                ActionKind.SCROLL_GRID,
                "invalid_grid_scroll_target",
                f"target 必须是 GridScrollTarget：{target!r}",
            )
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SCROLL_GRID, target.value
        )
        if target is GridScrollTarget.TOP:
            self._click_target(run, UiTarget.GRID_SCROLL_TOP_ARROW)
            run.pause(0.7)
        elif target is GridScrollTarget.BOTTOM:
            self._click_target(run, UiTarget.GRID_SCROLL_BOTTOM_ARROW)
            run.pause(0.7)
        else:
            self._click_target(run, UiTarget.GRID_SCROLL_TOP_ARROW)
            run.pause(0.55)
            self._click_target(run, UiTarget.GRID_SCROLL_MIDDLE_TRACK)
            run.pause(0.75)
        return run.finish()

    def flush_grid_scrollbar(self, attempt_id: str) -> InputReceipt:
        """网格开拍前的快速预滚：中部→底部→顶部，消掉首见藏品动画。

        用户 2026-12-20 口径：三次点击须在约 1 秒内完成，只用于让本局藏品
        第一次进入视野的过场动画先播完；不是正式采样，不抓图。预滚结束后
        仍由正式的顶→中→底三页采样重新点击并抓屏，采样完成后还会点顶部收尾。
        每次点击实际约 0.15s（移动 0.09 + 按住 0.06），加两次 0.12s 间隔与
        最后 0.24s 等待，总计约 0.93s。
        """
        run: ActionRun = self._begin(
            attempt_id, ActionKind.SCROLL_GRID, "grid_flush"
        )
        self._click_target(run, UiTarget.GRID_SCROLL_MIDDLE_TRACK)
        run.pause(0.12)
        self._click_target(run, UiTarget.GRID_SCROLL_BOTTOM_ARROW)
        run.pause(0.12)
        self._click_target(run, UiTarget.GRID_SCROLL_TOP_ARROW)
        run.pause(0.24)
        return run.finish()


__all__: list[str] = ["GameHand"]
