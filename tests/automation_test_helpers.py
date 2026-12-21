"""P2 自动化测试支撑：可手动推进的时钟、脚本化假世界与数据构造器。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from nte_auction.automation.action_ledger import JsonActionLedger
from nte_auction.automation.engine import AutomationEngine
from nte_auction.automation.stop import StopToken
from nte_auction.domain.actions import (
    ActionLedgerEntry,
    ActionLedgerStatus,
    InputReceipt,
)
from nte_auction.domain.config import (
    InstrumentPolicy,
    RunConfig,
    RunRequest,
    TimingConfig,
    no_instrument,
)
from nte_auction.domain.enums import (
    ActionKind,
    BoxType,
    ConditionCombinator,
    ConditionKind,
    DispatchStatus,
    ExitStrategy,
    GameResult,
    InstrumentGroup,
    InstrumentId,
    PageKind,
    Venue,
)
from nte_auction.domain.observations import (
    BidAmountObservation,
    PageObservation,
    PlayerLevelObservation,
    PreflightReport,
    ReportObservation,
    RoundObservation,
    SaveResult,
    SetupObservation,
    SettlementObservation,
)
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import (
    AssistantRole,
    BiddingIntent,
    BiddingModelInput,
    BiddingModelOutput,
    BudgetRule,
    Player,
)
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
    GridItem,
    Reliability,
    ValueDistribution,
)
from nte_auction.models.valuation.contracts import TotalCells


class SimulatedCrash(BaseException):
    """模拟进程在动作发送后崩溃：不被 AutomationEngine 的 Exception 捕获。"""


class ManualClock:
    """单调时钟 + 墙钟；sleep 只推进数字时间。"""

    now: float
    wall: datetime
    sleeps: list[float]

    def __init__(self, now: float = 100.0) -> None:
        self.now = now
        self.wall = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
        self.sleeps = []

    def monotonic(self) -> float:
        return self.now

    def utc_now(self) -> datetime:
        return self.wall

    def sleep(self, seconds: float) -> None:
        if seconds < 0.0:
            raise ValueError("sleep 秒数不能为负")
        self.sleeps.append(seconds)
        self.now += seconds
        self.wall += timedelta(seconds=seconds)

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.wall += timedelta(seconds=seconds)


DEFAULT_TEST_TIMING: TimingConfig = TimingConfig(
    poll_interval_seconds=0.1,
    observation_timeout_seconds=1.0,
    action_timeout_seconds=1.0,
    result_timeout_seconds=2.0,
    round_time_budget_seconds=10.0,
    bid_reserve_seconds=2.0,
    instrument_apply_budget_seconds=2.0,
    report_check_budget_seconds=1.0,
    setup_max_attempts=5,
    amount_entry_max_attempts=2,
    save_max_attempts=2,
)


def _history(values: tuple[int, ...]) -> tuple[int, ...]:
    padded: list[int] = [0] * 6
    for index, value in enumerate(values[:6]):
        padded[index] = value
    return tuple(padded)


def make_players(
    *,
    own_history: tuple[int, ...] = (),
    opponent_histories: tuple[tuple[int, ...], ...] = ((), (), ()),
    exited: tuple[bool, bool, bool] = (False, False, False),
    self_exited: bool = False,
    assistants: tuple[AssistantRole, ...] | None = None,
) -> tuple[Player, ...]:
    """构造 4 名玩家的累计历史；历史按已完成回合给出，自动补 0 占位。"""
    if len(opponent_histories) != 3:
        raise ValueError("opponent_histories 必须 3 个")
    if len(exited) != 3:
        raise ValueError("exited 必须 3 个")
    roles: tuple[AssistantRole, ...] = (
        assistants
        if assistants is not None
        else (
            AssistantRole.ADLER,
            AssistantRole.UNKNOWN,
            AssistantRole.UNKNOWN,
            AssistantRole.UNKNOWN,
        )
    )
    if len(roles) != 4:
        raise ValueError("assistants 必须 4 个")
    result: list[Player] = [
        Player(
            name="我自己",
            assistant=roles[0],
            is_myself=True,
            has_exited=self_exited,
            bidding_history=_history(own_history),
            instrument_history=_history(()),
        )
    ]
    for index in range(3):
        result.append(
            Player(
                name=f"对手{index + 1}",
                assistant=roles[index + 1],
                is_myself=False,
                has_exited=exited[index],
                bidding_history=_history(opponent_histories[index]),
                instrument_history=_history(()),
            )
        )
    return tuple(result)


def make_grid(
    shape: GridShape | None = None,
    quality: Quality = Quality.WHITE,
    *,
    pos: tuple[int, int] = (0, 0),
) -> tuple[GridItem, ...]:
    shape_value: GridShape = shape if shape is not None else GridShape(1, 1)
    return (
        GridItem(
            shape=shape_value,
            pos=GridPos(pos[0], pos[1]),
            quality=quality,
        ),
    )


def make_round_observation(
    round_no: int,
    *,
    buff: FieldBuff | None = FieldBuff.STANDARD,
    box: BoxType | None = BoxType.PEARL_COMPLETE,
    venue: Venue = Venue.PEARL,
    assistant: AssistantRole = AssistantRole.ADLER,
    players: tuple[Player, ...] | None = None,
    grid: tuple[GridItem, ...] | None = None,
    infos: tuple[TotalCells, ...] = (),
    system_estimate: int = 100_000,
    assets: int = 1_000_000,
    used_instrument_this_round: InstrumentId | None = None,
) -> RoundObservation:
    return RoundObservation(
        round_no=round_no,
        venue=venue,
        assistant=assistant,
        box=box,
        buff=buff,
        players=players if players is not None else make_players(),
        grid=grid if grid is not None else make_grid(),
        infos=tuple(infos),
        system_estimate=system_estimate,
        assets=assets,
        used_instrument_this_round=used_instrument_this_round,
    )


def make_settlement(
    *,
    result: GameResult = GameResult.OTHER_WON,
    winner_name: str = "对手1",
    deal_price: int = 600_000,
    actual_value: int = 1_000_000,
    profit_loss: int = 400_000,
    bonus: int = 0,
    final_grid: tuple[GridItem, ...] | None = None,
) -> SettlementObservation:
    if result is GameResult.NO_SALE:
        winner_name = ""
        deal_price = 0
    return SettlementObservation(
        result=result,
        winner_name=winner_name,
        deal_price=deal_price,
        actual_value=actual_value,
        profit_loss=profit_loss,
        bonus=bonus,
        final_grid=final_grid if final_grid is not None else make_grid(),
    )


def make_config(
    *,
    policies: tuple[InstrumentPolicy, ...] | None = None,
    exit_strategy: ExitStrategy = ExitStrategy.NEVER,
    thresholds: tuple[int, ...] = (0, 0, 0, 0, 0, 0),
    report_check_enabled: bool = False,
    max_games: int = 1,
    assistant: AssistantRole = AssistantRole.ADLER,
    venue: Venue = Venue.PEARL,
    instrument_group: InstrumentGroup = InstrumentGroup.GENERAL_ADVANCED,
    budget_rule: BudgetRule | None = None,
    timing: TimingConfig | None = None,
    required_min_assets: int = 0,
) -> RunConfig:
    round_policies: tuple[InstrumentPolicy, ...] = (
        policies
        if policies is not None
        else tuple(no_instrument() for _ in range(6))
    )
    return RunConfig(
        venue=venue,
        assistant=assistant,
        instrument_group=instrument_group,
        budget_rule=budget_rule if budget_rule is not None else BudgetRule(),
        round_instrument_policies=round_policies,
        exit_strategy=exit_strategy,
        round_exit_thresholds=thresholds,
        report_check_enabled=report_check_enabled,
        required_min_assets=required_min_assets,
        max_games=max_games,
        timing=timing if timing is not None else DEFAULT_TEST_TIMING,
    )


def make_valuation_output(
    mean: int = 1_000_000,
    *,
    reliability: Reliability = Reliability.OK,
    known_value: int = 0,
) -> EstimationModelOutput:
    distribution: ValueDistribution = ValueDistribution(
        mean=mean,
        p10=mean // 2,
        p25=(mean * 3) // 4,
        p50=mean,
        p75=(mean + mean) // 2,
        p90=mean * 2,
    )
    return EstimationModelOutput(
        price_estimate=mean,
        distribution=distribution,
        point_method="mean",
        config_name="standard",
        known_value=known_value,
        unknown_expected_value=max(0, mean - known_value),
        reliability=reliability,
        reason="fake",
    )


def make_bidding_output(
    bid: int = 500_000,
    *,
    suggest_exit: bool = False,
    intent: BiddingIntent = BiddingIntent.WIN,
) -> BiddingModelOutput:
    return BiddingModelOutput(
        bid_decision=bid,
        suggest_exit=suggest_exit,
        intent=intent,
        reason="fake",
    )


def make_setup_observation(
    config: RunConfig,
    *,
    available_instrument_ids: tuple[InstrumentId, ...] | None = None,
    assets: int = 1_000_000,
) -> SetupObservation:
    return SetupObservation(
        venue=config.venue,
        assistant=config.assistant,
        instrument_group=config.instrument_group,
        available_instrument_ids=(
            available_instrument_ids
            if available_instrument_ids is not None
            else config.instrument_group.instruments
        ),
        assets=assets,
    )


class FakeAuctionWorld:
    """脚本化假眼睛/手/环境/模型/存储；所有状态推进都在本对象中。"""

    config: RunConfig
    clock: ManualClock
    page: PageObservation
    setup: SetupObservation
    rounds: dict[int, RoundObservation]
    rounds_by_game: list[dict[int, RoundObservation]]
    settlements: list[SettlementObservation]
    report: ReportObservation | None
    reports_by_round: dict[int, ReportObservation]
    preflight_report: PreflightReport
    foreground: bool
    unknown_samples_remaining: int
    page_overrides: list[PageObservation]
    current_game: int
    current_round: int
    current_obs: RoundObservation | None
    bid_amount: int
    valuation_outputs: list[EstimationModelOutput]
    bidding_outputs: list[BiddingModelOutput]
    valuation_inputs: list[EstimationModelInput]
    bidding_inputs: list[BiddingModelInput]
    hand_calls: list[str]
    event_trace: list[str]
    receipts: list[InputReceipt]
    save_attempts: list[GameRecord]
    saved_records: list[GameRecord]
    save_failures_remaining: int
    save_always_fail: bool
    result_delay_samples: int
    never_advance_after_bid: bool
    next_round_by_round: dict[int, int]
    readback_offsets: list[int]
    readback_failures_remaining: int
    readback_exception: bool
    stop_token: StopToken | None
    stop_after_hand: set[str]
    not_sent_on_hand: set[str]
    stop_after_valuation: bool
    stop_after_bidding: bool
    stop_after_readback: bool
    valuation_failure: bool
    bidding_failure: bool
    crash_on_hand: str | None
    exception_on_hand: str | None
    exit_result_page: PageKind
    sample_count: int
    _pending_result_page: PageObservation | None
    _pending_result_observation: RoundObservation | None
    _pending_result_round: int
    _result_samples_remaining: int

    def __init__(
        self,
        config: RunConfig,
        *,
        clock: ManualClock | None = None,
        rounds: dict[int, RoundObservation] | None = None,
        rounds_by_game: list[dict[int, RoundObservation]] | None = None,
        settlements: list[SettlementObservation] | None = None,
        report: ReportObservation | None = None,
        reports_by_round: dict[int, ReportObservation] | None = None,
        page: PageObservation | None = None,
        setup: SetupObservation | None = None,
        preflight_report: PreflightReport | None = None,
        stop_token: StopToken | None = None,
    ) -> None:
        self.config = config
        self.clock = clock if clock is not None else ManualClock()
        self.rounds = (
            rounds if rounds is not None else {1: make_round_observation(1)}
        )
        self.rounds_by_game = rounds_by_game if rounds_by_game is not None else []
        self.settlements = (
            settlements if settlements is not None else [make_settlement()]
        )
        self.report = report
        self.reports_by_round = (
            reports_by_round if reports_by_round is not None else {}
        )
        self.page = (
            page
            if page is not None
            else PageObservation(page=PageKind.AUCTION_HOME)
        )
        self.setup = (
            setup
            if setup is not None
            else make_setup_observation(config)
        )
        self.preflight_report = (
            preflight_report
            if preflight_report is not None
            else PreflightReport(ok=True)
        )
        self.foreground = True
        self.unknown_samples_remaining = 0
        self.page_overrides = []
        self.current_game = 0
        self.current_round = 0
        self.current_obs = None
        self.bid_amount = 0
        self.valuation_outputs = []
        self.bidding_outputs = []
        self.valuation_inputs = []
        self.bidding_inputs = []
        self.hand_calls = []
        self.event_trace = []
        self.receipts = []
        self.save_attempts = []
        self.saved_records = []
        self.save_failures_remaining = 0
        self.save_always_fail = False
        self.result_delay_samples = 0
        self.never_advance_after_bid = False
        self.next_round_by_round = {}
        self.readback_offsets = []
        self.readback_failures_remaining = 0
        self.readback_exception = False
        self.stop_token = stop_token
        self.stop_after_hand = set()
        self.not_sent_on_hand = set()
        self.stop_after_valuation = False
        self.stop_after_bidding = False
        self.stop_after_readback = False
        self.valuation_failure = False
        self.bidding_failure = False
        self.crash_on_hand = None
        self.exception_on_hand = None
        self.exit_result_page = PageKind.AUCTION_HOME
        self.sample_count = 0
        self._pending_result_page = None
        self._pending_result_observation = None
        self._pending_result_round = 0
        self._result_samples_remaining = 0

    # ------------------------------------------------------------------ 眼睛
    def sample_page(self) -> PageObservation:
        self.sample_count += 1
        if self.page_overrides:
            return self.page_overrides.pop(0)
        if self.unknown_samples_remaining > 0:
            self.unknown_samples_remaining -= 1
            return PageObservation(
                page=PageKind.UNKNOWN,
                stable=False,
                foreground=self.foreground,
                window_ok=True,
            )
        if self._pending_result_page is not None:
            if self._result_samples_remaining > 0:
                self._result_samples_remaining -= 1
            else:
                self._apply_pending_result()
        if not self.foreground:
            return replace(self.page, foreground=False)
        return self.page

    def read_setup(self) -> SetupObservation | None:
        return self.setup

    def read_round(self) -> RoundObservation | None:
        if (
            self.page.page is PageKind.AUCTION_ROUND
            and self.page.round_no == self.current_round
        ):
            self.event_trace.append("read_round")
            return self.current_obs
        return None

    def read_settlement(self) -> SettlementObservation | None:
        if self.page.page is not PageKind.AUCTION_SETTLEMENT:
            return None
        if not self.settlements:
            return None
        index: int = min(max(self.current_game - 1, 0), len(self.settlements) - 1)
        return self.settlements[index]

    def read_report(self) -> ReportObservation | None:
        if self.page.page is PageKind.REPORT:
            if self.current_round in self.reports_by_round:
                return self.reports_by_round[self.current_round]
            return self.report
        return None

    def read_bid_amount(self) -> BidAmountObservation | None:
        if self.page.page is not PageKind.AUCTION_ROUND or self.current_round == 0:
            return None
        if self.readback_failures_remaining > 0:
            self.readback_failures_remaining -= 1
            return None
        if self.readback_exception:
            raise RuntimeError("fake 金额回读异常")
        offset: int = self.readback_offsets.pop(0) if self.readback_offsets else 0
        observation: BidAmountObservation = BidAmountObservation(
            page=PageKind.AUCTION_ROUND,
            round_no=self.current_round,
            amount=max(0, self.bid_amount + offset),
            stable=True,
            foreground=self.foreground,
            window_ok=True,
        )
        if self.stop_after_readback and self.stop_token is not None:
            self.stop_token.request()
        return observation

    # ------------------------------------------------------------------ 手
    def _receipt(
        self,
        attempt_id: str,
        action: ActionKind,
        target: str,
        round_no: int,
        *,
        error: str | None = None,
    ) -> InputReceipt:
        if not self.foreground or action.value in self.not_sent_on_hand:
            not_sent_reason: str
            if error is not None:
                not_sent_reason = error
            elif not self.foreground:
                not_sent_reason = "窗口不在前台"
            else:
                not_sent_reason = f"模拟手明确未发送：{action.value}"
            receipt: InputReceipt = InputReceipt(
                attempt_id=attempt_id,
                action=action,
                target=target,
                round_no=round_no,
                dispatch_status=DispatchStatus.NOT_SENT,
                sent_at=0.0,
                error=not_sent_reason,
            )
            self.receipts.append(receipt)
            return receipt
        receipt = InputReceipt(
            attempt_id=attempt_id,
            action=action,
            target=target,
            round_no=round_no,
            dispatch_status=DispatchStatus.SENT,
            sent_at=float(self.clock.monotonic()),
            error=error,
        )
        self.receipts.append(receipt)
        return receipt

    def _hand_guard(self, name: str) -> None:
        self.hand_calls.append(name)
        self.event_trace.append(name)
        if not self.foreground:
            return
        if self.exception_on_hand == name:
            raise RuntimeError(f"fake 手异常：{name}")

    def _after_side_effect(self, name: str) -> None:
        if not self.foreground:
            return
        if self.crash_on_hand == name:
            raise SimulatedCrash(name)
        if name in self.stop_after_hand and self.stop_token is not None:
            self.stop_token.request()

    def open_auction_home(self, attempt_id: str) -> InputReceipt:
        self._hand_guard("open_auction_home")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.OPEN_AUCTION_HOME,
            "auction_home",
            0,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.page = PageObservation(page=PageKind.AUCTION_HOME)
        self._after_side_effect("open_auction_home")
        return receipt

    def select_venue(self, attempt_id: str, venue: Venue) -> InputReceipt:
        self._hand_guard("select_venue")
        receipt: InputReceipt = self._receipt(
            attempt_id, ActionKind.SELECT_VENUE, venue.value, 0
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.setup = replace(self.setup, venue=venue)
        self._after_side_effect("select_venue")
        return receipt

    def select_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        self._hand_guard("select_instrument_group")
        receipt: InputReceipt = self._receipt(
            attempt_id, ActionKind.SELECT_INSTRUMENT_GROUP, group.value, 0
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.setup = replace(
                self.setup,
                instrument_group=group,
                available_instrument_ids=group.instruments,
            )
        self._after_side_effect("select_instrument_group")
        return receipt

    def refill_instruments(
        self, attempt_id: str, instrument_ids: tuple[InstrumentId, ...]
    ) -> InputReceipt:
        self._hand_guard("refill_instruments")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.REFILL_INSTRUMENTS,
            ",".join(item.value for item in instrument_ids),
            0,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            current: list[InstrumentId] = list(self.setup.available_instrument_ids)
            for item in instrument_ids:
                if item not in current:
                    current.append(item)
            self.setup = replace(
                self.setup, available_instrument_ids=tuple(current)
            )
        self._after_side_effect("refill_instruments")
        return receipt

    def start_game(self, attempt_id: str) -> InputReceipt:
        self._hand_guard("start_game")
        receipt: InputReceipt = self._receipt(
            attempt_id, ActionKind.START_GAME, "start_game", 0
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.current_game += 1
            self.current_round = 1
            game_rounds: dict[int, RoundObservation] = self._current_rounds()
            self.current_obs = game_rounds.get(1)
            self.bid_amount = 0
            self.page = PageObservation(
                page=PageKind.AUCTION_ROUND, round_no=1
            )
        self._after_side_effect("start_game")
        return receipt

    def use_instrument(
        self, attempt_id: str, instrument_id: InstrumentId
    ) -> InputReceipt:
        self._hand_guard("use_instrument")
        receipt: InputReceipt = self._receipt(
            attempt_id, ActionKind.USE_INSTRUMENT, instrument_id.value, self.current_round
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            if self.current_obs is not None:
                self.current_obs = replace(
                    self.current_obs,
                    used_instrument_this_round=instrument_id,
                )
        self._after_side_effect("use_instrument")
        return receipt

    def open_report(self, attempt_id: str) -> InputReceipt:
        self._hand_guard("open_report")
        receipt: InputReceipt = self._receipt(
            attempt_id, ActionKind.OPEN_REPORT, "report", self.current_round
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.page = PageObservation(page=PageKind.REPORT)
        self._after_side_effect("open_report")
        return receipt

    def close_report(self, attempt_id: str) -> InputReceipt:
        self._hand_guard("close_report")
        receipt: InputReceipt = self._receipt(
            attempt_id, ActionKind.CLOSE_REPORT, "report", self.current_round
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.page = PageObservation(
                page=PageKind.AUCTION_ROUND, round_no=self.current_round
            )
        self._after_side_effect("close_report")
        return receipt

    def open_exit_confirm(self, attempt_id: str) -> InputReceipt:
        self._hand_guard("open_exit_confirm")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.OPEN_EXIT_CONFIRM,
            "exit_confirm",
            self.current_round,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.page = PageObservation(page=PageKind.EXIT_CONFIRM)
        self._after_side_effect("open_exit_confirm")
        return receipt

    def confirm_exit(self, attempt_id: str) -> InputReceipt:
        self._hand_guard("confirm_exit")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.CONFIRM_EXIT,
            "confirm_exit",
            self.current_round,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.page = PageObservation(page=self.exit_result_page)
            self.current_round = 0
            self.current_obs = None
            self.bid_amount = 0
        self._after_side_effect("confirm_exit")
        return receipt

    def clear_bid_amount(
        self, attempt_id: str, *, open_panel: bool
    ) -> InputReceipt:
        self._hand_guard("clear_bid_amount")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.CLEAR_BID_AMOUNT,
            "bid_amount",
            self.current_round,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.bid_amount = 0
        self._after_side_effect("clear_bid_amount")
        return receipt

    def enter_bid_amount(self, attempt_id: str, amount: int) -> InputReceipt:
        self._hand_guard("enter_bid_amount")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.ENTER_BID_AMOUNT,
            str(amount),
            self.current_round,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.bid_amount = amount
        self._after_side_effect("enter_bid_amount")
        return receipt

    def submit_bid(self, attempt_id: str, amount: int) -> InputReceipt:
        self._hand_guard("submit_bid")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.SUBMIT_BID,
            str(amount),
            self.current_round,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self._advance_after_bid()
        self._after_side_effect("submit_bid")
        return receipt

    def leave_settlement(self, attempt_id: str) -> InputReceipt:
        self._hand_guard("leave_settlement")
        receipt: InputReceipt = self._receipt(
            attempt_id,
            ActionKind.LEAVE_SETTLEMENT,
            "auction_home",
            0,
        )
        if receipt.dispatch_status is not DispatchStatus.NOT_SENT:
            self.page = PageObservation(page=PageKind.AUCTION_HOME)
        self._after_side_effect("leave_settlement")
        return receipt

    # -------------------------------------------------------------- 环境与模型
    def preflight(self, config: RunConfig) -> PreflightReport:
        return self.preflight_report

    def estimate(self, model_input: EstimationModelInput) -> EstimationModelOutput:
        self.valuation_inputs.append(model_input)
        if self.stop_after_valuation and self.stop_token is not None:
            self.stop_token.request()
        if self.valuation_failure:
            raise RuntimeError("fake 估价模型异常")
        if self.valuation_outputs:
            return self.valuation_outputs.pop(0)
        return make_valuation_output()

    def bid(self, model_input: BiddingModelInput) -> BiddingModelOutput:
        self.bidding_inputs.append(model_input)
        if self.stop_after_bidding and self.stop_token is not None:
            self.stop_token.request()
        if self.bidding_failure:
            raise RuntimeError("fake 出价模型异常")
        if self.bidding_outputs:
            return self.bidding_outputs.pop(0)
        return make_bidding_output()

    # ------------------------------------------------------------------ 存储
    def save_game(self, record: GameRecord) -> SaveResult:
        self.save_attempts.append(record)
        if self.save_always_fail:
            return SaveResult(ok=False, error="模拟写库持续失败")
        if self.save_failures_remaining > 0:
            self.save_failures_remaining -= 1
            return SaveResult(ok=False, error="模拟写库暂时失败")
        self.saved_records.append(record)
        return SaveResult(ok=True)

    # -------------------------------------------------------------- 内部推进
    def _current_rounds(self) -> dict[int, RoundObservation]:
        index: int = self.current_game - 1
        if 0 <= index < len(self.rounds_by_game):
            return self.rounds_by_game[index]
        return self.rounds

    def _advance_after_bid(self) -> None:
        if self.never_advance_after_bid:
            return
        current_game_rounds: dict[int, RoundObservation] = self._current_rounds()
        if self.current_round in self.next_round_by_round:
            target: int = self.next_round_by_round[self.current_round]
        elif self.current_round in current_game_rounds and any(
            number > self.current_round for number in current_game_rounds
        ):
            target = self.current_round + 1
        else:
            target = 0
        if target == 0:
            pending_page: PageObservation = PageObservation(
                page=PageKind.AUCTION_SETTLEMENT
            )
            pending_obs: RoundObservation | None = None
        else:
            pending_page = PageObservation(
                page=PageKind.AUCTION_ROUND, round_no=target
            )
            pending_obs = current_game_rounds.get(target)
        self._pending_result_page = pending_page
        self._pending_result_observation = pending_obs
        self._pending_result_round = target
        self._result_samples_remaining = self.result_delay_samples
        if self.result_delay_samples == 0:
            self._apply_pending_result()

    def _apply_pending_result(self) -> None:
        if self._pending_result_page is None:
            return
        self.page = self._pending_result_page
        self.current_round = self._pending_result_round
        self.current_obs = self._pending_result_observation
        self.bid_amount = 0
        self._pending_result_page = None
        self._pending_result_observation = None
        self._pending_result_round = 0
        self._result_samples_remaining = 0

    # -------------------------------------------------------------- 给测试的便捷
    def reset_for_new_game_flow(self) -> None:
        """当测试手动把页面送回安全页时，同步清理假世界里的旧回合状态。"""
        self.page = PageObservation(page=PageKind.AUCTION_HOME)
        self.current_round = 0
        self.current_obs = None
        self.bid_amount = 0
        self._pending_result_page = None
        self._pending_result_observation = None
        self._pending_result_round = 0
        self._result_samples_remaining = 0


def make_ledger(tmp_path: str) -> JsonActionLedger:
    from pathlib import Path

    return JsonActionLedger(Path(tmp_path) / "action_ledger.json")


def make_engine(
    world: FakeAuctionWorld,
    ledger: JsonActionLedger,
    *,
    run_id: str = "run-test",
    config: RunConfig | None = None,
    confirm_pending_clear: bool = False,
    stop_token: StopToken | None = None,
    setup_preparer: object | None = None,
) -> AutomationEngine:
    resolved_config: RunConfig = config if config is not None else world.config
    request: RunRequest = RunRequest(
        run_id=run_id,
        config=resolved_config,
        confirm_pending_clear=confirm_pending_clear,
    )
    token: StopToken = stop_token if stop_token is not None else StopToken()
    world.stop_token = token
    return AutomationEngine(
        request,
        eye=world,
        hand=world,
        environment=world,
        valuation=world,
        bidding=world,
        store=world,
        ledger=ledger,
        clock=world.clock,
        stop_token=token,
        setup_preparer=setup_preparer,  # type: ignore[arg-type]
    )


def make_pending_bid_entry(
    *,
    run_id: str = "old-run",
    game_id: str = "old-run-g01",
    round_no: int = 1,
    attempt_id: str = "old-submit",
    status: ActionLedgerStatus = ActionLedgerStatus.PLANNED,
    amount: int = 500_000,
) -> ActionLedgerEntry:
    return ActionLedgerEntry(
        attempt_id=attempt_id,
        run_id=run_id,
        game_id=game_id,
        round_no=round_no,
        kind=ActionKind.SUBMIT_BID,
        target=str(amount),
        status=status,
        amount=amount,
        original_amount=amount,
        sent_at=101.0 if status is not ActionLedgerStatus.PLANNED else 0.0,
        updated_at=101.0,
    )
