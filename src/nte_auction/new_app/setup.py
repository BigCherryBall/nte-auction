"""新神经中枢自己的准备页编排：场地/仪器组/补全/预览/使用或购买。

页面跳转全部通过 ``navigation.PageNavigationService`` 的静态边执行；面板列表滚动、
点击组卡片预览等非页面跳转业务动作由 ``BusinessHand`` 执行；观察由
``BusinessObserver`` 完成。本模块不导入旧 ``app.live_setup``/旧 ``GameHand``。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from nte_auction.agent.layout import (
    InstrumentGroupNavigation,
    instrument_group_navigation,
)
from nte_auction.domain.actions import ActionKind, DispatchStatus, InputReceipt
from nte_auction.domain.config import RunConfig
from nte_auction.domain.enums import InstrumentGroup, InstrumentId, RunEndReason, Venue
from nte_auction.domain.observations import SetupObservation
from nte_auction.models.bidding import AssistantRole
from nte_auction.navigation import (
    NavigationResult,
    NavigationStatus,
    PageId,
    PageNavigationService,
)
from nte_auction.perception.ocr import OcrRegion
from nte_auction.perception.quick_probe import (
    GROUP_TARGET_LABEL_QUICK_REGIONS,
    preview_rows_match_group,
)

from .hand import BusinessHand
from .observer import (
    BusinessObserver,
    HomeReading,
    PanelActionKind,
    QuickPanelReading,
)
from .ports import MonotonicClockPort, StopPort

_POLL_SLEEP_SECONDS: float = 0.12
_SCROLL_SETTLE_TIMEOUT_SECONDS: float = 5.0
_PREVIEW_TIMEOUT_SECONDS: float = 5.0

_VENUE_TRANSITION: dict[Venue, str] = {
    Venue.SEA_SHELL: "venue_select_to_home_sea_shell",
    Venue.CORAL: "venue_select_to_home_coral",
    Venue.PEARL: "venue_select_to_home_pearl",
}

# 资产要求与 UI 配置场地绑定：海贝场无要求；珊瑚场 > 1,000,000；
# 珍珠场 > 5,000,000（均按严格大于判断）。
_VENUE_ASSET_THRESHOLDS: dict[Venue, int] = {
    Venue.SEA_SHELL: 0,
    Venue.CORAL: 1_000_000,
    Venue.PEARL: 5_000_000,
}


def required_min_assets_for_venue(venue: Venue) -> int:
    """返回配置场地对应的资产下限；海贝场返回 0 表示无要求。"""
    if not isinstance(venue, Venue):
        raise ValueError("venue 必须是 Venue")
    return _VENUE_ASSET_THRESHOLDS[venue]


class SetupFailure(RuntimeError):
    """准备阶段可解释失败；默认由引擎转成 SETUP_FAILED，可携带细粒度结束原因。"""

    reason: RunEndReason | None

    def __init__(
        self,
        message: str,
        *,
        reason: RunEndReason | None = None,
    ) -> None:
        super().__init__(message)
        if reason is not None and not isinstance(reason, RunEndReason):
            raise ValueError(f"reason 必须是 RunEndReason 或 None：{reason!r}")
        self.reason = reason


class SetupStopped(RuntimeError):
    """准备阶段收到停止请求；由引擎按停止语义收尾。"""


@dataclass(frozen=True, slots=True)
class SetupOutcome:
    """一次准备编排的结构化结果。"""

    setup: SetupObservation | None
    receipts: tuple[InputReceipt, ...] = ()
    events: tuple[str, ...] = ()
    error: str | None = None
    reason: RunEndReason | None = None

    def __post_init__(self) -> None:
        if self.setup is not None and not isinstance(self.setup, SetupObservation):
            raise ValueError("SetupOutcome.setup 必须是 SetupObservation 或 None")
        if not isinstance(self.receipts, tuple):
            raise ValueError("SetupOutcome.receipts 必须是 tuple")
        for receipt in self.receipts:
            if not isinstance(receipt, InputReceipt):
                raise ValueError("SetupOutcome.receipts 元素必须是 InputReceipt")
        if not isinstance(self.events, tuple):
            raise ValueError("SetupOutcome.events 必须是 tuple")
        for event in self.events:
            if not isinstance(event, str) or not event:
                raise ValueError("SetupOutcome.events 元素必须是非空 str")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("SetupOutcome.error 必须是非空 str 或 None")
        if self.reason is not None and not isinstance(self.reason, RunEndReason):
            raise ValueError("SetupOutcome.reason 必须是 RunEndReason 或 None")


@dataclass(frozen=True, slots=True)
class _HomeState:
    group: InstrumentGroup | None
    group_text: str
    placeholder: bool
    venue: Venue
    assistant: AssistantRole | None
    assets: int


class NewAppSetupController:
    """新中枢自己的准备编排器；只从已确认的拍卖主页开始。"""

    _navigation: PageNavigationService
    _observer: BusinessObserver
    _hand: BusinessHand
    _clock: MonotonicClockPort
    _stop: StopPort
    _run_id: str
    _checkpoint_cb: Callable[[], None] | None
    _attempt_seq: int
    _receipts: list[InputReceipt]
    _events: list[str]

    def __init__(
        self,
        *,
        navigation: PageNavigationService,
        observer: BusinessObserver,
        hand: BusinessHand,
        clock: MonotonicClockPort,
        stop: StopPort,
        run_id: str = "new-app",
    ) -> None:
        if not isinstance(navigation, PageNavigationService):
            raise TypeError("navigation 必须是 PageNavigationService")
        if not isinstance(observer, BusinessObserver):
            raise TypeError("observer 必须是 BusinessObserver")
        if not isinstance(hand, BusinessHand):
            raise TypeError("hand 必须是 BusinessHand")
        if not isinstance(clock, MonotonicClockPort):
            raise TypeError("clock 必须是 MonotonicClockPort")
        if not isinstance(stop, StopPort):
            raise TypeError("stop 必须是 StopPort")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id 必须是非空 str")
        self._navigation = navigation
        self._observer = observer
        self._hand = hand
        self._clock = clock
        self._stop = stop
        self._run_id = run_id

    def prepare(
        self,
        config: RunConfig,
        checkpoint: Callable[[], None] | None = None,
        *,
        game_index: int = 0,
    ) -> SetupOutcome:
        if not isinstance(config, RunConfig):
            raise TypeError("config 必须是 RunConfig")
        if checkpoint is not None and not callable(checkpoint):
            raise TypeError("checkpoint 必须可调用或 None")
        if (
            not isinstance(game_index, int)
            or isinstance(game_index, bool)
            or game_index < 0
        ):
            raise ValueError(f"game_index 必须是非负 int：{game_index!r}")
        self._checkpoint_cb = checkpoint
        self._attempt_seq = 0
        self._receipts = []
        self._events = []
        try:
            setup: SetupObservation = self._prepare(config, game_index)
        except SetupFailure as exc:
            return SetupOutcome(
                setup=None,
                receipts=tuple(self._receipts),
                events=tuple(self._events),
                error=str(exc),
                reason=exc.reason,
            )
        finally:
            self._checkpoint_cb = None
        return SetupOutcome(
            setup=setup,
            receipts=tuple(self._receipts),
            events=tuple(self._events),
        )

    # ── 主流程 ─────────────────────────────────────────────────────────────
    def _prepare(self, config: RunConfig, game_index: int) -> SetupObservation:
        self._check()
        is_first_game: bool = game_index == 0
        current: _HomeState = self._read_current_home_info(game_index)
        self._validate_assets(config, current)
        current = self._ensure_venue(config, current, game_index)
        target: InstrumentGroup = config.instrument_group
        if is_first_game:
            self._validate_role(config, current)
            self._validate_instruments_first(config, current, game_index)
            self._verify_final_home(config, current.assets, game_index)
        else:
            self._validate_instruments_subsequent(config, current)
        return self._success_setup(current, target)

    def _read_current_home_info(self, game_index: int) -> _HomeState:
        """局部读取当前主页信息；仅首局读取角色，连续对局跳过角色区域。"""
        read_role: bool = game_index == 0
        reading: HomeReading | None = self._observer.read_home(
            read_role=read_role
        )
        if reading is None:
            raise SetupFailure(
                "无法完整读取拍卖主页："
                + (self._observer.last_error or "未取得主页观测")
            )
        group_text: str = reading.group_label
        placeholder: bool = reading.placeholder_visible
        group: InstrumentGroup | None = None
        if group_text:
            if not group_text.endswith("仪器组") or "仪器组合" in group_text:
                raise SetupFailure(f"主页当前组名区域读到无效组名：{group_text!r}")
            if placeholder:
                raise SetupFailure(
                    f"主页同时读到组名 {group_text!r} 与未装备占位，状态矛盾"
                )
            for candidate in InstrumentGroup:
                if candidate.value == group_text:
                    group = candidate
                    break
        elif placeholder:
            group = None
            group_text = ""
        else:
            raise SetupFailure("主页未读到当前仪器组名，也未确认未装备占位")
        if not reading.start_button_visible:
            raise SetupFailure("主页未读到「开始匹配」按钮")
        if reading.venue is None:
            raise SetupFailure("主页当前会场未读到")
        if reading.assets is None:
            detail: str = "；".join(reading.issues) or "未取得主页资产读数"
            raise SetupFailure(f"主页资产未读到：{detail}")
        if placeholder and group is not None:
            raise SetupFailure("主页组名与未装备占位同时存在，状态矛盾")
        return _HomeState(
            group=group,
            group_text=group_text,
            placeholder=bool(placeholder and group is None),
            venue=reading.venue,
            assistant=reading.assistant if read_role else None,
            assets=reading.assets,
        )

    def _validate_assets(self, config: RunConfig, current: _HomeState) -> None:
        """按 UI 配置场地校验资产：珊瑚场 >1M、珍珠场 >5M、海贝场无要求。"""
        threshold: int = required_min_assets_for_venue(config.venue)
        if threshold <= 0:
            return
        if current.assets <= threshold:
            raise SetupFailure(
                f"{config.venue.value}要求资产大于 {threshold}，当前资产 "
                f"{current.assets}，不满足启动条件",
                reason=RunEndReason.PREFLIGHT_FAILED,
            )

    def _ensure_venue(
        self, config: RunConfig, current: _HomeState, game_index: int
    ) -> _HomeState:
        """校验场地；必要时通过静态状态机边更换场地并重新读取主页信息。"""
        if current.venue is config.venue:
            return current
        self._select_venue(config.venue)
        after_venue: _HomeState = self._read_current_home_info(game_index)
        if after_venue.venue is not config.venue:
            raise SetupFailure(
                f"选择会场后主页仍显示 {after_venue.venue.value}，"
                f"未确认切换到 {config.venue.value}；不重复选择"
            )
        return after_venue

    def _validate_role(self, config: RunConfig, current: _HomeState) -> None:
        """首局简单按角色名校验。"""
        if current.assistant is None:
            return
        if current.assistant is AssistantRole.UNKNOWN:
            raise SetupFailure(
                "主页角色/竞拍帮手未读到", reason=RunEndReason.ROLE_MISMATCH
            )
        if current.assistant is not config.assistant:
            raise SetupFailure(
                f"主页角色 {current.assistant.value} 与配置 "
                f"{config.assistant.value} 不一致",
                reason=RunEndReason.ROLE_MISMATCH,
            )

    def _validate_instruments_first(
        self, config: RunConfig, current: _HomeState, game_index: int
    ) -> None:
        """首局仪器校验（三种情况）。"""
        target: InstrumentGroup = config.instrument_group
        panel: QuickPanelReading = self._open_panel_and_wait()
        if panel.action_kind is PanelActionKind.REFILL:
            if current.placeholder or not current.group_text:
                raise SetupFailure(
                    "主页未确认当前仪器组，但仪器组弹层显示“一键补全”，状态矛盾；不补全"
                )
            self._refill_and_wait_home()
            after_refill: _HomeState = self._read_current_home_info(game_index)
            if self._home_is_target(after_refill, target):
                # 补全后当前组就是目标组：不再重新打开仪器面板。
                return
            panel = self._open_panel_and_wait()
            if panel.action_kind is PanelActionKind.REFILL:
                raise SetupFailure(
                    "已完成一次补全确认并回到主页，重新打开仪器栏仍显示“一键补全”；"
                    "不重复补全/购买，请人工核对仪器与余额"
                )
            self._select_target_in_open_panel(target)
            return

        if self._home_is_target(current, target):
            self._close_panel_and_wait_home()
            return
        self._select_target_in_open_panel(target)

    def _validate_instruments_subsequent(
        self, config: RunConfig, current: _HomeState
    ) -> None:
        """连续对局仪器校验：部分使用补全；全部使用按目标组选择使用/购买。"""
        target: InstrumentGroup = config.instrument_group
        panel: QuickPanelReading = self._open_panel_and_wait()
        if panel.action_kind is PanelActionKind.REFILL:
            if current.placeholder or not current.group_text:
                raise SetupFailure(
                    "主页未确认当前仪器组，但仪器组弹层显示“一键补全”，状态矛盾；不补全"
                )
            self._refill_and_wait_home()
            return
        if not self._home_is_target(current, target):
            self._select_target_in_open_panel(target)
            return
        # 非补全且主页当前组已是目标组：只关闭面板，不做额外仪器组校验。
        self._close_panel_and_wait_home()

    def _verify_final_home(
        self, config: RunConfig, initial_assets: int, game_index: int
    ) -> None:
        home: _HomeState = self._read_current_home_info(game_index)
        if home.assistant is not None and home.assistant is not config.assistant:
            raise SetupFailure(
                f"准备后主页角色 {home.assistant.value} 与配置 "
                f"{config.assistant.value} 不一致"
            )
        if home.venue is not config.venue:
            raise SetupFailure(
                f"准备后主页会场为 {home.venue.value}，未确认切换到 "
                f"{config.venue.value}"
            )
        if not self._home_is_target(home, config.instrument_group):
            raise SetupFailure(
                f"准备后主页仪器组不是目标 {config.instrument_group.value}："
                f"{home.group_text or '未确认'}"
            )
        if initial_assets != home.assets:
            # 补全/购买可能减少资产；资产要求已在初始主页按配置场地校验。
            self._events.append(
                f"准备后资产由 {initial_assets} 变为 {home.assets}"
            )

    @staticmethod
    def _success_setup(initial: _HomeState, target: InstrumentGroup) -> SetupObservation:
        return SetupObservation(
            venue=initial.venue,
            assistant=(
                initial.assistant
                if initial.assistant is not None
                else AssistantRole.UNKNOWN
            ),
            instrument_group=target,
            available_instrument_ids=target.instruments,
            assets=initial.assets,
        )

    @staticmethod
    def _home_is_target(home: _HomeState, target: InstrumentGroup) -> bool:
        return home.group is target or (
            bool(home.group_text) and home.group_text == target.value
        )

    # ── 页面跳转（navigation） ─────────────────────────────────────────────
    def _execute_transition(self, transition_id: str) -> NavigationResult:
        self._check()
        try:
            result: NavigationResult = self._navigation.execute_transition(
                transition_id
            )
        except Exception as exc:
            raise SetupFailure(
                f"导航边 {transition_id} 执行异常：{type(exc).__name__}: {exc}"
            ) from exc
        if result.status is NavigationStatus.STOPPED:
            raise SetupStopped(result.error or "准备阶段收到停止请求")
        if result.status is not NavigationStatus.REACHED:
            raise SetupFailure(
                f"导航边 {transition_id} 未完成：status={result.status.value}，"
                f"error={result.error or '无详情'}"
            )
        self._events.append(f"导航 {transition_id} 完成")
        return result

    def _select_venue(self, venue: Venue) -> None:
        self._execute_transition("home_to_venue_select")
        self._execute_transition(_VENUE_TRANSITION[venue])

    def _open_panel_and_wait(self) -> QuickPanelReading:
        self._execute_transition("home_to_instrument_panel")
        panel: QuickPanelReading | None = self._observer.read_panel_quick()
        if panel is None:
            raise SetupFailure(
                "无法读取仪器组弹层："
                + (self._observer.last_error or "未取得面板观测")
            )
        if "仪器组合" not in panel.title:
            raise SetupFailure(f"仪器组弹层标题未确认：{panel.title!r}")
        if panel.action_kind is PanelActionKind.UNKNOWN:
            raise SetupFailure(
                f"仪器组弹层底部按钮文案无法确认：{panel.action_text!r}"
            )
        return panel

    def _refill_and_wait_home(self) -> None:
        self._execute_transition("instrument_panel_to_refill_confirm")
        self._execute_transition("refill_confirm_to_home")

    def _close_panel_and_wait_home(self) -> None:
        self._execute_transition("instrument_panel_to_home_close")

    def _activate_group(self, needs_purchase: bool) -> None:
        if needs_purchase:
            self._execute_transition("instrument_panel_to_purchase_confirm")
            self._execute_transition("purchase_confirm_to_home")
        else:
            self._execute_transition("instrument_panel_to_home_use_group")

    # ── 面板内业务动作（BusinessHand） ─────────────────────────────────────
    def _select_target_in_open_panel(self, target: InstrumentGroup) -> None:
        plan: InstrumentGroupNavigation = instrument_group_navigation(target)
        if target is InstrumentGroup.GENERAL_ADVANCED:
            if len(plan.scrolls) != 2:
                raise SetupFailure("内部错误：高级泛用导航计划不是两步")
            self._scroll_group_list(plan.scrolls[0][1])
            self._wait_bottom_reached()
            self._scroll_group_list(plan.scrolls[1][1])
            # 标题被上沿裁切，不靠该标题放行；下面预览行指纹是硬校验。
        else:
            for _point, notches in plan.scrolls:
                self._scroll_group_list(notches)
            self._wait_target_label(target)

        self._check()
        attempt_id: str = self._new_attempt(ActionKind.PREVIEW_INSTRUMENT_GROUP)
        receipt: InputReceipt = self._hand.preview_instrument_group(
            attempt_id, target
        )
        self._require_sent(
            receipt,
            kind=ActionKind.PREVIEW_INSTRUMENT_GROUP,
            attempt_id=attempt_id,
            round_no=0,
        )
        action_kind: PanelActionKind = self._wait_target_preview(target)
        if action_kind is PanelActionKind.REFILL:
            raise SetupFailure(
                f"{target.value} 预览底部仍是“一键补全”；不把未补全的目标组当可用"
            )
        if action_kind is not PanelActionKind.USE and action_kind is not PanelActionKind.PURCHASE:
            raise SetupFailure(
                f"{target.value} 预览底部按钮语义无法确认（{action_kind.value}）"
            )
        self._check()
        self._activate_group(action_kind is PanelActionKind.PURCHASE)

    def _scroll_group_list(self, notches: int) -> None:
        self._check()
        attempt_id: str = self._new_attempt(ActionKind.SCROLL_INSTRUMENT_PANEL)
        receipt: InputReceipt = self._hand.scroll_instrument_group_list(
            attempt_id, notches
        )
        self._require_sent(
            receipt,
            kind=ActionKind.SCROLL_INSTRUMENT_PANEL,
            attempt_id=attempt_id,
            round_no=0,
        )

    def _wait_bottom_reached(self) -> None:
        deadline: float = self._clock.monotonic() + _SCROLL_SETTLE_TIMEOUT_SECONDS
        last: str = ""
        region: OcrRegion = GROUP_TARGET_LABEL_QUICK_REGIONS[
            InstrumentGroup.SUPER_VALUATION
        ]
        markers: tuple[str, ...] = (
            InstrumentGroup.SUPER_VALUATION.value,
            InstrumentGroup.SUPREME.value,
            InstrumentGroup.SUPER_APPRAISAL.value,
        )
        while True:
            self._check()
            text: str | None = self._observer.read_quick_text(region)
            if text is not None:
                if text:
                    last = text
                if any(marker in text for marker in markers):
                    return
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        raise SetupFailure(
            f"滚到底后未读到超级估值/至尊等底部组名：{last!r}；拒绝继续"
        )

    def _wait_target_label(self, target: InstrumentGroup) -> None:
        deadline: float = self._clock.monotonic() + _SCROLL_SETTLE_TIMEOUT_SECONDS
        region: OcrRegion = GROUP_TARGET_LABEL_QUICK_REGIONS[target]
        last: str = ""
        while True:
            self._check()
            text: str | None = self._observer.read_quick_text(region)
            if text is not None:
                if text:
                    last = text
                if target.value in text:
                    return
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        raise SetupFailure(
            f"滚动后未读到目标组 {target.value}（读到 {last!r}）；拒绝点击"
        )

    def _wait_target_preview(self, target: InstrumentGroup) -> PanelActionKind:
        deadline: float = self._clock.monotonic() + _PREVIEW_TIMEOUT_SECONDS
        last_title: str = ""
        last_action: str = ""
        last_rows: tuple[InstrumentId | None, ...] = ()
        while True:
            self._check()
            reading: QuickPanelReading | None = self._observer.read_panel_quick()
            if reading is not None:
                last_title = reading.title
                last_action = reading.action_text
                last_rows = reading.preview_rows
                if (
                    "仪器组合" in reading.title
                    and reading.action_kind is not PanelActionKind.UNKNOWN
                    and preview_rows_match_group(reading.preview_rows, target)
                ):
                    return reading.action_kind
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        rows_text: str = "、".join(
            item.value if item is not None else "?" for item in last_rows
        ) or "未读到"
        raise SetupFailure(
            f"点击 {target.value} 后未确认右侧预览是目标组"
            f"（标题={last_title!r}，行={rows_text}，按钮={last_action!r}）；"
            "拒绝使用/购买"
        )

    # ── 回执/停止/工具 ─────────────────────────────────────────────────────
    def _require_sent(
        self,
        receipt: InputReceipt,
        *,
        kind: ActionKind,
        attempt_id: str,
        round_no: int,
    ) -> None:
        if not isinstance(receipt, InputReceipt):
            raise SetupFailure("手部动作没有返回 InputReceipt")
        if (
            receipt.attempt_id != attempt_id
            or receipt.action is not kind
            or receipt.round_no != round_no
        ):
            raise SetupFailure("手部动作回执与请求不一致，停止准备")
        self._receipts.append(receipt)
        self._events.append(
            f"动作 {receipt.action.value}：{receipt.dispatch_status.value}"
        )
        if receipt.dispatch_status is not DispatchStatus.SENT:
            if (
                receipt.dispatch_status is DispatchStatus.NOT_SENT
                and self._stop.is_requested()
            ):
                raise SetupStopped("准备阶段收到停止请求")
            raise SetupFailure(
                f"动作 {receipt.action.value} 未确认发送："
                f"{receipt.dispatch_status.value}；{receipt.error or '无详情'}"
            )

    def _new_attempt(self, kind: ActionKind) -> str:
        self._attempt_seq += 1
        return f"{self._run_id}-setup-a{self._attempt_seq:04d}-{kind.value}"

    def _check(self) -> None:
        if self._checkpoint_cb is not None:
            self._checkpoint_cb()
        if self._stop.is_requested():
            raise SetupStopped("准备阶段收到停止请求")

    def _sleep(self, seconds: float) -> None:
        try:
            self._clock.sleep(seconds)
        except Exception as exc:
            raise SetupFailure(
                f"准备等待异常：{type(exc).__name__}: {exc}"
            ) from exc


__all__: list[str] = [
    "NewAppSetupController",
    "SetupFailure",
    "SetupOutcome",
    "SetupStopped",
    "required_min_assets_for_venue",
]
