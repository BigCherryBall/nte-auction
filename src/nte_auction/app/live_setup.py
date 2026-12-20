"""P7 实时准备页编排：一次开栏、先补全当前组、再按读数切换到目标组。

为什么需要独立编排器：

- P2 的通用准备循环是“读一次（开/关栏）→ 手做一步（再开栏）→ 再读一次（再开
  关栏）”，在真实游戏里会产生多次无谓开关与整页 OCR；用户已明确对多余点击敏感。
- 实机验证过的快速链路是：读主页 → 打开仪器栏一次 → 看底部是否“一键补全”
  → 必须补全当前组时先补全确认 → 回主页重开面板 → 滚动并核对目标组 →
  点目标卡 → 用右侧前 5 行仪器指纹核对预览 → 点底部（仅购买时确认）→
  回主页读回目标组。全程每一步都由小区域 OCR / 稳定抓屏确认。

边界：

- 只支持 :class:`InstrumentGroup` 中官方清单的 6 组；主页若是清单旧的未录入组，
  只要读到原始组名且画面显示“一键补全”，仍会按“先补全当前组”规则安全处理，
  然后切换到配置的目标组；不在 :class:`InstrumentGroup` 里的组绝不会被装备成
  目标。
- 所有输入仍只经 ``GameHand``（守卫/回执/固定动作）；本模块不直接发送键鼠。
- 任何回执为 SENT/UNCERTAIN 的补全、购买或选组动作只执行一次；未在截止时间内
  得到画面确认就中止并交给用户核对，不重试、不盲点。
- 初始主页读取用一次完整 OCR（角色/场地/资产/组名需要整页证据）；之后的面板
  等待、滚到顶/底核对、预览仪器行与回主页确认全部为固定小区域 rec-only + 稳定
  抓屏，避免 3~4 秒的整页 OCR 拖慢准备阶段。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from nte_auction.agent.layout import instrument_group_navigation
from nte_auction.automation.ports import ClockPort, SetupPreparation
from nte_auction.common.log import get_logger
from nte_auction.domain.actions import ActionKind, DispatchStatus, InputReceipt
from nte_auction.domain.config import RunConfig
from nte_auction.domain.enums import (
    InstrumentGroup,
    InstrumentId,
    PageKind,
    Venue,
)
from nte_auction.domain.observations import SetupObservation
from nte_auction.models.bidding import AssistantRole
from nte_auction.perception.frame import Frame
from nte_auction.perception.hud import HomeOverlay, ReadOnlyInterpreter
from nte_auction.perception.observe import FrameObservation
from nte_auction.perception.quick_probe import (
    GROUP_TARGET_LABEL_QUICK_REGIONS,
    HOME_VENUE_QUICK_REGION,
    preview_rows_match_group,
    quick_home_texts,
    quick_panel_preview_rows,
    quick_panel_texts,
)
from nte_auction.perception.textutil import compact_text

_LOGGER: logging.Logger = get_logger("app.live_setup")

# 只读轮询间隔：稳定抓屏本身约 0.3s；再等 0.12s 让下一帧游戏动画推进。
_POLL_SLEEP_SECONDS: float = 0.12
_PANEL_OPEN_TIMEOUT_SECONDS: float = 8.0
_HOME_TRANSITION_TIMEOUT_SECONDS: float = 10.0
_PREVIEW_TIMEOUT_SECONDS: float = 5.0
_SCROLL_SETTLE_TIMEOUT_SECONDS: float = 5.0
_MAX_FULL_HOME_OBSERVATIONS: int = 3

_GROUP_LABEL_BY_VALUE: dict[str, InstrumentGroup] = {
    group.value: group for group in InstrumentGroup
}


class _SetupFailure(Exception):
    """可向用户解释的准备失败（由 ``prepare`` 转成 ``SetupPreparation.error``）。"""


@dataclass(frozen=True, slots=True)
class _HomeState:
    group: InstrumentGroup | None
    group_text: str
    placeholder: bool
    venue: Venue
    assistant: AssistantRole
    assets: int

    @property
    def is_unrecognized_group(self) -> bool:
        return self.group is None and bool(self.group_text) and not self.placeholder


@dataclass(frozen=True, slots=True)
class _PanelView:
    frame: Frame
    action_kind: str
    action_text: str
    rows: tuple[InstrumentId | None, ...] = ()


def classify_panel_action(text: str) -> str | None:
    """底部按钮文案 → ``refill`` / ``purchase`` / ``use``；读不准返回 None。

    实机 rec-only 会把“一键补全”的“键”误读成相近字，但“补全”稳定可读；
    仍只按关键语义整词判断，不靠价格/位置猜按钮。
    """
    compact: str = compact_text(text)
    if not compact:
        return None
    if "补全" in compact:
        return "refill"
    if "购买" in compact and "使用" in compact:
        return "purchase"
    if "使用" in compact and "购买" not in compact:
        return "use"
    return None


class LiveSetupController:
    """真实 ``SetupPreparationPort``：只负责从拍卖主页准备到目标组完整可开局。"""

    _hand: object
    _observer: object
    _interpreter: ReadOnlyInterpreter
    _clock: ClockPort
    _run_id: str
    _checkpoint: Callable[[], None] | None
    _receipts: list[InputReceipt]
    _attempt_seq: int
    _frame_seq: int
    _batch_seq: int
    _panel_open: bool
    _last_error: str | None

    def __init__(
        self,
        *,
        hand: object,
        observer: object,
        interpreter: ReadOnlyInterpreter,
        clock: ClockPort,
        run_id: str = "live-setup",
    ) -> None:
        if hand is None or not callable(
            getattr(hand, "open_instrument_panel", None)
        ):
            raise TypeError("hand 必须提供实时准备动作（GameHand）")
        if not callable(getattr(observer, "observe", None)) or not callable(
            getattr(observer, "capture_stable", None)
        ):
            raise TypeError("observer 必须同时提供 observe/capture_stable")
        if not isinstance(interpreter, ReadOnlyInterpreter):
            raise TypeError("interpreter 必须是 ReadOnlyInterpreter")
        if not all(callable(getattr(clock, m, None)) for m in ("monotonic", "sleep")):
            raise TypeError("clock 必须提供 monotonic/sleep")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id 必须是非空 str")
        self._hand = hand
        self._observer = observer
        self._interpreter = interpreter
        self._clock = clock
        self._run_id = run_id
        self._checkpoint = None
        self._receipts = []
        self._attempt_seq = 0
        self._frame_seq = 0
        self._batch_seq = 0
        self._panel_open = False
        self._last_error = None

    # ------------------------------------------------------------------ 入口
    def prepare(
        self,
        config: RunConfig,
        checkpoint: Callable[[], None] | None = None,
    ) -> SetupPreparation:
        if not isinstance(config, RunConfig):
            raise TypeError("config 必须是 RunConfig")
        if checkpoint is not None and not callable(checkpoint):
            raise TypeError("checkpoint 必须可调用或 None")
        self._checkpoint = checkpoint
        self._receipts = []
        self._attempt_seq = 0
        self._frame_seq = 0
        self._batch_seq = 0
        self._panel_open = False
        self._last_error = None
        try:
            return self._prepare(config)
        except _SetupFailure as exc:
            self._last_error = str(exc)
            _LOGGER.warning("实时准备失败：%s", exc)
            return SetupPreparation(
                setup=None,
                receipts=tuple(self._receipts),
                error=str(exc),
            )
        finally:
            self._cleanup_open_panel()

    # ------------------------------------------------------------------ 主流程
    def _prepare(self, config: RunConfig) -> SetupPreparation:
        self._check()
        home: _HomeState = self._read_home_until(
            self._clock.monotonic()
            + self._config_observation_timeout(config),
            config,
        )

        # 先在主页校验角色/资产；不满足时不做任何准备动作，交由中枢给明确原因。
        if (
            home.assistant is not config.assistant
            or (
                config.required_min_assets > 0
                and home.assets < config.required_min_assets
            )
        ):
            return SetupPreparation(setup=self._validation_setup(home))

        if home.venue is not config.venue:
            self._select_venue(config, home)
            home = self._read_home_until(
                self._clock.monotonic()
                + self._config_observation_timeout(config),
                config,
            )
            if (
                home.assistant is not config.assistant
                or (
                    config.required_min_assets > 0
                    and home.assets < config.required_min_assets
                )
            ):
                return SetupPreparation(
                    setup=self._validation_setup(home),
                    receipts=tuple(self._receipts),
                )
            if home.venue is not config.venue:
                raise _SetupFailure(
                    f"选择会场回执已发出，但主页仍显示 "
                    f"{home.venue.value if home.venue else '未知会场'}，未确认切换到 "
                    f"{config.venue.value}；不重复选择"
                )

        target: InstrumentGroup = config.instrument_group
        current_group: InstrumentGroup | None = home.group
        current_label: str = home.group_text
        current_is_target: bool = (
            current_group is target
            or (bool(current_label) and current_label == target.value)
        )

        panel: _PanelView = self._open_panel_and_wait()

        # bug1 口径：无论目标是什么，只要当前组显示“一键补全”，必须先补全当前组。
        if panel.action_kind == "refill":
            if not current_label or home.placeholder:
                raise _SetupFailure(
                    "主页未确认当前仪器组，但点开仪器栏出现“一键补全”：状态矛盾，"
                    "不执行补全"
                )
            self._refill_open_panel(current_label)
            self._wait_home_after_action(
                expected_group_text=current_label,
                deadline_seconds=_HOME_TRANSITION_TIMEOUT_SECONDS,
                stage="补全确认",
            )
            # 补全后必须重开面板验证“一键补全”消失；目标就是当前组时这是最终
            # 完整性确认，目标不同时这次打开同时用于选组，不重复开关。
            panel = self._open_panel_and_wait()
            if panel.action_kind == "refill":
                raise _SetupFailure(
                    "已完成一次“一键补全→确认”并确认回到主页，但重新打开仪器栏"
                    "仍显示“一键补全”；不重复补全、不购买，请人工核对仪器与余额"
                )
            if current_is_target:
                self._close_panel_and_wait_home(target)
                return self._success(config, home, target)
            self._select_target_in_open_panel(target)
            return self._success(config, home, target)

        # 面板没有“一键补全”：按 bug1 口径，主页当前组视为完整（或未装备）。
        if current_is_target:
            self._close_panel_and_wait_home(target)
            return self._success(config, home, target)

        self._select_target_in_open_panel(target)
        return self._success(config, home, target)

    @staticmethod
    def _config_observation_timeout(config: RunConfig) -> float:
        return float(config.timing.observation_timeout_seconds)

    # ------------------------------------------------------------------ 主页读取
    def _read_home_until(self, deadline: float, config: RunConfig) -> _HomeState:
        """完整 OCR 读主页（最多 3 次）；期间遇到遗留面板弹层先关闭一次。"""
        attempts: int = 0
        last_problem: str = "未取得拍卖主页"
        closed_leftover: bool = False
        while True:
            self._check()
            obs: FrameObservation | None = self._observe_once()
            if obs is not None:
                read = obs.read
                if read.page.page is PageKind.AUCTION_HOME and read.setup_hud is not None:
                    hud = read.setup_hud
                    if hud.overlay is HomeOverlay.INSTRUMENT_GROUP and not closed_leftover:
                        # 上次中止遗留的仪器栏：只关闭一次，再重新读主页。
                        closed_leftover = True
                        receipt = self._call_hand(
                            "close_instrument_panel",
                            ActionKind.CLOSE_INSTRUMENT_PANEL,
                            "instrument_panel_close",
                        )
                        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
                            raise _SetupFailure(
                                "启动时主页残留仪器栏且关闭未发送："
                                + (receipt.error or "无回执详情")
                            )
                        self._wait_home_fast(
                            expected_group_text=None,
                            deadline=self._clock.monotonic()
                            + _HOME_TRANSITION_TIMEOUT_SECONDS,
                            stage="关闭遗留仪器栏",
                        )
                        continue
                    if hud.overlay is HomeOverlay.NONE:
                        attempts += 1
                        built: tuple[_HomeState | None, str] = self._home_from_observation(
                            obs
                        )
                        state, problem = built
                        if state is not None:
                            return state
                        last_problem = problem
                        if attempts >= _MAX_FULL_HOME_OBSERVATIONS:
                            break
                    elif hud.overlay is not HomeOverlay.INSTRUMENT_GROUP:
                        last_problem = (
                            f"拍卖主页存在弹层 {hud.overlay.value}，不能自动确认准备状态"
                        )
                        raise _SetupFailure(last_problem)
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        raise _SetupFailure(f"无法读取可确认的拍卖主页：{last_problem}")

    def _home_from_observation(
        self, obs: FrameObservation
    ) -> tuple[_HomeState | None, str]:
        read = obs.read
        hud = read.setup_hud
        if hud is None or hud.overlay is not HomeOverlay.NONE:
            return None, "主页读取缺少正常主页 HUD"
        try:
            group_text, start_text, placeholder = quick_home_texts(
                obs.frame.image, self._interpreter
            )
        except Exception as exc:
            return None, f"主页小区域 OCR 异常：{type(exc).__name__}: {exc}"

        group: InstrumentGroup | None = hud.instrument_group
        label: str = group.value if group is not None else ""
        if group_text:
            if not group_text.endswith("仪器组") or "仪器组合" in group_text:
                return None, f"主页当前组名区域读不到有效组名：{group_text!r}"
            if placeholder:
                return None, f"主页同时读到组名 {group_text!r} 与未装备占位，状态矛盾"
            mapped: InstrumentGroup | None = _GROUP_LABEL_BY_VALUE.get(group_text)
            if group is not None and mapped is not None and mapped is not group:
                return None, (
                    f"主页整页读数 {group.value!r} 与小区域读数 {group_text!r} 不一致"
                )
            if group is not None and mapped is None:
                # 整页 token 已映射成功，小区域 NFKC 后可能略不同；以整页为准。
                label = group.value
            else:
                label = group_text
                if mapped is not None:
                    group = mapped
                elif group is None:
                    group = None  # 明确不在支持清单的旧组，保留原始标签。
        elif group is not None:
            label = group.value
        elif placeholder or hud.instrument_group_absent_confirmed:
            group = None
            label = ""
        else:
            return None, "主页未读到当前仪器组名，也未确认未装备占位"

        if "开始匹配" not in start_text:
            return None, f"主页小区域未读到「开始匹配」（读到 {start_text!r}）"
        if hud.assistant is AssistantRole.UNKNOWN:
            return None, "主页角色/竞拍帮手未读到（完整 OCR 证据不足）"
        if hud.venue is None:
            return None, "主页当前会场未读到"
        if placeholder and group is not None:
            return None, "主页组名与未装备占位同时存在，状态矛盾"
        return (
            _HomeState(
                group=group,
                group_text=label,
                placeholder=bool(placeholder and group is None),
                venue=hud.venue,
                assistant=hud.assistant,
                assets=hud.assets,
            ),
            "",
        )

    def _validation_setup(self, home: _HomeState) -> SetupObservation:
        return SetupObservation(
            venue=home.venue,
            assistant=home.assistant,
            instrument_group=home.group,
            available_instrument_ids=(),
            assets=home.assets,
        )

    def _success(
        self,
        config: RunConfig,
        initial_home: _HomeState,
        target: InstrumentGroup,
    ) -> SetupPreparation:
        # 说明：资产在初始主页完整 OCR 时读取；之后若发生补全/购买，游戏资产会减少，
        # 但小区域 rec-only 实测会丢首位数字（不可信），所以不拿它覆盖。required_min_assets
        # 是开局前的主页余额闸门，按初始读数校验；不改变对局记录里的实际配置。
        setup = SetupObservation(
            venue=initial_home.venue,
            assistant=initial_home.assistant,
            instrument_group=target,
            available_instrument_ids=target.instruments,
            assets=initial_home.assets,
            needs_refill=False,
        )
        _LOGGER.info(
            "实时准备完成：目标=%s；动作=%s；资产读数(初始)=%s",
            target.value,
            [r.action.value for r in self._receipts],
            initial_home.assets,
        )
        return SetupPreparation(setup=setup, receipts=tuple(self._receipts))

    # ------------------------------------------------------------------ 场地
    def _select_venue(self, config: RunConfig, home: _HomeState) -> None:
        self._check()
        receipt: InputReceipt = self._call_hand(
            "select_venue",
            ActionKind.SELECT_VENUE,
            config.venue.value,
            config.venue,
        )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _SetupFailure(
                "选择场地未发送：" + (receipt.error or "无回执详情")
            )
        # 会场切换后会有加载；等主页（组名可能变化）。只等画面回到主页。
        self._wait_home_fast(
            expected_group_text=None,
            deadline=self._clock.monotonic() + _HOME_TRANSITION_TIMEOUT_SECONDS,
            stage="切换会场",
            expected_venue=config.venue,
        )

    # ------------------------------------------------------------------ 面板
    def _open_panel_and_wait(self) -> _PanelView:
        self._check()
        receipt: InputReceipt = self._call_hand(
            "open_instrument_panel",
            ActionKind.OPEN_INSTRUMENT_PANEL,
            "instrument_panel",
        )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _SetupFailure(
                "打开仪器栏未发送：" + (receipt.error or "无回执详情")
            )
        # 一旦打开点击已发出（含 UNCERTAIN），先把面板记为“可能打开”：若等待期间
        # 用户停止或读不到弹层，finally 会补一次关闭，避免把仪器栏留在屏幕上。
        self._panel_open = True
        deadline: float = (
            self._clock.monotonic() + _PANEL_OPEN_TIMEOUT_SECONDS
        )
        last: str = "未等到仪器栏弹层"
        while True:
            self._check()
            frame: Frame | None = self._capture()
            if frame is not None:
                try:
                    title, action = quick_panel_texts(frame.image, self._interpreter)
                except Exception as exc:
                    last = f"仪器栏小区域 OCR 异常：{type(exc).__name__}: {exc}"
                    title, action = "", ""
                if "仪器组合" in title:
                    kind: str | None = classify_panel_action(action)
                    if kind is not None:
                        return _PanelView(
                            frame=frame, action_kind=kind, action_text=action
                        )
                    last = (
                        f"已看到仪器组合标题，但底部按钮文案无法确认：{action!r}"
                    )
                elif title:
                    last = f"弹层标题区域读到 {title!r}，不是可确认的仪器组合"
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        raise _SetupFailure(
            f"打开仪器栏后 {_PANEL_OPEN_TIMEOUT_SECONDS:.0f}s 内未取得可确认的弹层：{last}"
            + (f"（{self._last_error}）" if self._last_error else "")
        )

    def _scroll_group_list(self, notches: int) -> None:
        self._check()
        receipt: InputReceipt = self._call_hand(
            "scroll_instrument_group_list",
            ActionKind.SCROLL_INSTRUMENT_PANEL,
            f"group_list:{notches}",
            notches,
        )
        if receipt.dispatch_status is not DispatchStatus.SENT:
            raise _SetupFailure(
                f"左侧仪器组列表滚动 {notches} 格未成功发送："
                + (receipt.error or receipt.dispatch_status.value)
            )

    def _refill_open_panel(self, current_label: str) -> None:
        self._check()
        receipt: InputReceipt = self._call_hand(
            "refill_instruments_in_open_panel",
            ActionKind.REFILL_INSTRUMENTS,
            current_label,
            current_label,
        )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _SetupFailure(
                "“一键补全”未发送：" + (receipt.error or "无回执详情")
            )
        # 非 NOT_SENT 即视为动作可能已生效；面板应随确认返回主页。无论 SENT 还是
        # UNCERTAIN 都不再重发补全。
        self._panel_open = False

    def _select_target_in_open_panel(self, target: InstrumentGroup) -> None:
        """面板已打开且无“一键补全”：滚动、核对目标名、预览指纹、再使用/购买。"""
        navigation = instrument_group_navigation(target)
        scrolls = navigation.scrolls
        if target is InstrumentGroup.GENERAL_ADVANCED:
            # 高级泛用：先到底，再上滚 5 格；到底后先用底部两组名确认“确实到底”，
            # 再上滚。该组滚到位后标题会被上沿裁掉、rec-only 首字不稳，所以不靠
            # 裁切标题通过——下一点击后的右侧 5 行仪器指纹才是准入依据。
            if len(scrolls) != 2:
                raise _SetupFailure("内部错误：高级泛用导航计划不是两步")
            self._scroll_group_list(scrolls[0][1])
            self._wait_bottom_reached()
            self._scroll_group_list(scrolls[1][1])
            self._wait_target_label_loose(target)
        else:
            for _point, notches in scrolls:
                self._scroll_group_list(notches)
            self._wait_target_label_exact(target)

        self._check()
        preview_receipt: InputReceipt = self._call_hand(
            "select_instrument_group_row",
            ActionKind.PREVIEW_INSTRUMENT_GROUP,
            target.value,
            target,
        )
        if preview_receipt.dispatch_status is not DispatchStatus.SENT:
            if preview_receipt.dispatch_status is DispatchStatus.UNCERTAIN:
                raise _SetupFailure(
                    f"点击 {target.value} 组卡片回执不确定；未确认预览，不点使用/购买，"
                    "请人工核对当前面板"
                )
            raise _SetupFailure(
                f"点击 {target.value} 组卡片未发送："
                + (preview_receipt.error or "无回执详情")
            )
        view: _PanelView = self._wait_target_preview(target)
        if view.action_kind == "refill":
            raise _SetupFailure(
                f"{target.value} 预览底部仍是“一键补全”；不把未补全的目标组当可用，"
                "不点使用/购买"
            )
        needs_purchase: bool = view.action_kind == "purchase"
        self._check()
        activate_receipt: InputReceipt = self._call_hand(
            "activate_instrument_group",
            ActionKind.SELECT_INSTRUMENT_GROUP,
            target.value,
            target,
            needs_purchase=needs_purchase,
        )
        if activate_receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _SetupFailure(
                "点击“使用/购买并使用”未发送："
                + (activate_receipt.error or "无回执详情")
            )
        # 只有“购买并使用”才有确认框；使用路径已按实际按钮文案省掉确认点击。
        self._panel_open = False
        self._wait_home_after_action(
            expected_group_text=target.value,
            deadline_seconds=_HOME_TRANSITION_TIMEOUT_SECONDS,
            stage=("购买并使用" if needs_purchase else "使用"),
        )

    def _wait_bottom_reached(self) -> None:
        """滚到底后读底部区域：必须读出超级估值/至尊/超级品鉴任一组名。"""
        deadline: float = (
            self._clock.monotonic() + _SCROLL_SETTLE_TIMEOUT_SECONDS
        )
        last: str = ""
        bottom_markers: tuple[str, ...] = (
            InstrumentGroup.SUPER_VALUATION.value,
            InstrumentGroup.SUPREME.value,
            InstrumentGroup.SUPER_APPRAISAL.value,
        )
        region = GROUP_TARGET_LABEL_QUICK_REGIONS[InstrumentGroup.SUPER_VALUATION]
        while True:
            self._check()
            frame: Frame | None = self._capture()
            if frame is not None:
                try:
                    text: str = compact_text(
                        self._interpreter.read_region(frame.image, region)
                    )
                except Exception as exc:
                    last = f"底部组名小区域 OCR 异常：{type(exc).__name__}: {exc}"
                    text = ""
                if text:
                    last = text
                if any(marker in text for marker in bottom_markers):
                    return
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        raise _SetupFailure(
            "滚到底后未在预定区域读到超级估值/至尊等底部组名，拒绝继续上滚/点击："
            f"{last!r}"
        )

    def _wait_target_label_exact(self, target: InstrumentGroup) -> None:
        deadline: float = (
            self._clock.monotonic() + _SCROLL_SETTLE_TIMEOUT_SECONDS
        )
        region = GROUP_TARGET_LABEL_QUICK_REGIONS[target]
        last: str = ""
        while True:
            self._check()
            frame: Frame | None = self._capture()
            if frame is not None:
                try:
                    text = compact_text(
                        self._interpreter.read_region(frame.image, region)
                    )
                except Exception as exc:
                    last = f"目标组名小区域 OCR 异常：{type(exc).__name__}: {exc}"
                    text = ""
                if text:
                    last = text
                if target.value in text:
                    return
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        raise _SetupFailure(
            f"滚动后未在预定位置读到目标组 {target.value}（读到 {last!r}），"
            "拒绝点击未确认的组卡片"
        )

    def _wait_target_label_loose(self, target: InstrumentGroup) -> None:
        """高级泛用标题被上沿裁切：宽松核对首尾关键词，只作诊断，不单独放行。"""
        deadline: float = (
            self._clock.monotonic() + _SCROLL_SETTLE_TIMEOUT_SECONDS
        )
        region = GROUP_TARGET_LABEL_QUICK_REGIONS[target]
        last: str = ""
        while True:
            self._check()
            frame: Frame | None = self._capture()
            if frame is not None:
                try:
                    text = compact_text(
                        self._interpreter.read_region(frame.image, region)
                    )
                except Exception:
                    text = ""
                if text:
                    last = text
                if "泛用" in text and "仪器组" in text:
                    return
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        # 不因裁切标题的 OCR 噪声中止；下面点击后的右侧行指纹才是硬校验。
        _LOGGER.warning(
            "高级泛用标题被上沿裁切，rec-only=%r；等待预览行指纹核对", last
        )

    def _wait_target_preview(self, target: InstrumentGroup) -> _PanelView:
        deadline: float = (
            self._clock.monotonic() + _PREVIEW_TIMEOUT_SECONDS
        )
        last_rows: tuple[InstrumentId | None, ...] = ()
        last_action: str = ""
        last_title: str = ""
        while True:
            self._check()
            frame: Frame | None = self._capture()
            if frame is not None:
                try:
                    title, action = quick_panel_texts(frame.image, self._interpreter)
                    rows = quick_panel_preview_rows(frame.image, self._interpreter)
                except Exception as exc:
                    last_title = f"OCR 异常 {type(exc).__name__}: {exc}"
                    title, action, rows = "", "", ()
                last_title, last_action, last_rows = title, action, rows
                if "仪器组合" in title:
                    kind: str | None = classify_panel_action(action)
                    if kind is not None and preview_rows_match_group(rows, target):
                        return _PanelView(
                            frame=frame,
                            action_kind=kind,
                            action_text=action,
                            rows=rows,
                        )
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        rows_text: str = "、".join(
            item.value if item is not None else "?" for item in last_rows
        ) or "未读到"
        raise _SetupFailure(
            f"点击 {target.value} 后未确认右侧预览是目标组（标题={last_title!r}，"
            f"行={rows_text}，按钮={last_action!r}）；拒绝使用/购买"
        )

    def _close_panel_and_wait_home(self, target: InstrumentGroup) -> None:
        self._check()
        receipt: InputReceipt = self._call_hand(
            "close_instrument_panel",
            ActionKind.CLOSE_INSTRUMENT_PANEL,
            "instrument_panel_close",
        )
        if receipt.dispatch_status is DispatchStatus.NOT_SENT:
            raise _SetupFailure(
                "关闭仪器栏未发送：" + (receipt.error or "无回执详情")
            )
        self._panel_open = False
        self._wait_home_after_action(
            expected_group_text=target.value,
            deadline_seconds=_HOME_TRANSITION_TIMEOUT_SECONDS,
            stage="关闭仪器栏",
        )

    # ------------------------------------------------------------------ 等待主页
    def _wait_home_after_action(
        self,
        *,
        expected_group_text: str,
        deadline_seconds: float,
        stage: str,
    ) -> None:
        self._wait_home_fast(
            expected_group_text=expected_group_text,
            deadline=self._clock.monotonic() + deadline_seconds,
            stage=stage,
        )

    def _wait_home_fast(
        self,
        *,
        expected_group_text: str | None,
        deadline: float,
        stage: str,
        expected_venue: Venue | None = None,
    ) -> None:
        last: str = "未取得主页画面"
        while True:
            self._check()
            frame: Frame | None = self._capture()
            if frame is not None:
                try:
                    title, _action = quick_panel_texts(frame.image, self._interpreter)
                    group_text, start_text, placeholder = quick_home_texts(
                        frame.image, self._interpreter
                    )
                except Exception as exc:
                    last = f"主页小区域 OCR 异常：{type(exc).__name__}: {exc}"
                    title, group_text, start_text, placeholder = "", "", "", False
                else:
                    last = (
                        f"title={title!r}, group={group_text!r}, "
                        f"placeholder={placeholder}, start={start_text!r}"
                    )
                if (
                    "仪器组合" not in title
                    and "开始匹配" in start_text
                    and (
                        placeholder
                        or (
                            group_text.endswith("仪器组")
                            and "仪器组合" not in group_text
                        )
                    )
                ):
                    group_ok: bool = True
                    if expected_group_text is not None:
                        group_ok = group_text == expected_group_text
                    venue_ok: bool = True
                    if expected_venue is not None:
                        try:
                            venue_text = compact_text(
                                self._interpreter.read_region(
                                    frame.image, HOME_VENUE_QUICK_REGION
                                )
                            )
                        except Exception:
                            venue_text = ""
                        venue_ok = expected_venue.value in venue_text
                        if not venue_ok:
                            last += f", venue={venue_text!r}"
                    if group_ok and venue_ok:
                        return
            if self._clock.monotonic() >= deadline:
                break
            self._sleep(_POLL_SLEEP_SECONDS)
        raise _SetupFailure(
            f"{stage}后 {_HOME_TRANSITION_TIMEOUT_SECONDS:.0f}s 内未确认回到"
            + (f" {expected_group_text}" if expected_group_text else "拍卖主页")
            + f" 的稳定主页画面（最后读数：{last}"
            + (f"；{self._last_error}" if self._last_error else "")
            + "）；不重发已发出的动作"
        )

    # ------------------------------------------------------------------ 输入/抓屏
    def _call_hand(
        self,
        method_name: str,
        kind: ActionKind,
        target: str,
        *positional: object,
        **keyword: object,
    ) -> InputReceipt:
        self._check()
        attempt_id: str = self._new_attempt(kind)
        method = getattr(self._hand, method_name, None)
        if not callable(method):
            raise _SetupFailure(f"手没有实现所需动作 {method_name}")
        try:
            receipt: object = method(attempt_id, *positional, **keyword)
        except Exception as exc:
            raise _SetupFailure(
                f"手动作 {method_name} 异常：{type(exc).__name__}: {exc}"
            ) from exc
        if not isinstance(receipt, InputReceipt):
            raise _SetupFailure(f"手动作 {method_name} 没有返回 InputReceipt")
        if (
            receipt.attempt_id != attempt_id
            or receipt.action is not kind
            or receipt.round_no != 0
            or receipt.target != target
        ):
            raise _SetupFailure(f"手动作 {method_name} 回执与请求不一致，停止自动操作")
        if kind in (
            ActionKind.SELECT_VENUE,
            ActionKind.REFILL_INSTRUMENTS,
            ActionKind.PREVIEW_INSTRUMENT_GROUP,
            ActionKind.SELECT_INSTRUMENT_GROUP,
        ):
            self._receipts.append(receipt)
        return receipt

    def _observe_once(self) -> FrameObservation | None:
        self._frame_seq += 1
        self._batch_seq += 1
        try:
            obs: FrameObservation | None = self._observer.observe(
                frame_id=self._frame_seq, batch_id=self._batch_seq
            )
        except Exception as exc:
            self._last_error = f"整页观察异常 {type(exc).__name__}: {exc}"
            _LOGGER.exception("实时准备整页观察异常")
            return None
        if obs is None:
            self._last_error = (
                getattr(self._observer, "last_error", None)
                or self._last_error
                or "整页观察未返回结果"
            )
        elif obs.frame.quality.is_trustworthy:
            self._last_error = None
        return obs

    def _capture(self) -> Frame | None:
        self._frame_seq += 1
        self._batch_seq += 1
        try:
            frame: Frame | None = self._observer.capture_stable(
                frame_id=self._frame_seq, batch_id=self._batch_seq
            )
        except Exception as exc:
            self._last_error = f"稳定抓屏异常 {type(exc).__name__}: {exc}"
            _LOGGER.exception("实时准备稳定抓屏异常")
            return None
        if frame is None:
            err = getattr(self._observer, "last_error", None)
            if err:
                self._last_error = str(err)
            return None
        if not frame.quality.is_trustworthy:
            self._last_error = "抓屏质量不可信（不稳定/不在前台/窗口异常）"
            return None
        self._last_error = None
        return frame

    # ------------------------------------------------------------------ 其它
    def _new_attempt(self, kind: ActionKind) -> str:
        self._attempt_seq += 1
        return (
            f"{self._run_id}-g0-r0-a{self._attempt_seq:04d}-{kind.value}"
        )

    def _cleanup_open_panel(self) -> None:
        if not self._panel_open:
            return
        self._panel_open = False
        try:
            close = getattr(self._hand, "close_instrument_panel", None)
            if callable(close):
                close(self._new_attempt(ActionKind.CLOSE_INSTRUMENT_PANEL))
        except Exception:
            _LOGGER.exception("清理关闭仪器栏失败（不影响已返回的准备结果）")

    def _check(self) -> None:
        if self._checkpoint is not None:
            self._checkpoint()

    def _sleep(self, seconds: float) -> None:
        self._clock.sleep(seconds)


__all__: list[str] = [
    "LiveSetupController",
    "classify_panel_action",
]
