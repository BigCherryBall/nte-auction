"""运行状态快照、事件与对局结构化记录（供 UI 与后续历史库使用）。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from nte_auction.models.valuation.contracts import GridItem

from .actions import ActionRecord
from .config import RunConfig
from .decisions import (
    BiddingRecord,
    ConditionEvaluation,
    ExitDecision,
    FinalBidPlan,
    InstrumentDecision,
    ReportCheckRecord,
    ValuationRecord,
)
from .enums import (
    ActionKind,
    EventKind,
    GameEndKind,
    GameResult,
    InstrumentSkipReason,
    RoundOutcome,
    RoundState,
    RunEndReason,
    RunStatus,
    SessionState,
)
from .observations import RoundObservation, SettlementObservation


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    """UI 可读取的当前运行快照（只读、可合并；不包含可变状态机引用）。"""

    run_id: str
    status: RunStatus
    session_state: SessionState
    round_state: RoundState | None
    round_no: int
    game_index: int
    saved_games: int
    event_seq: int
    message: str
    end_reason: RunEndReason
    updated_at: float

    def __post_init__(self) -> None:
        _ensure_nonempty_str("RunSnapshot.run_id", self.run_id)
        if not isinstance(self.status, RunStatus):
            raise ValueError("RunSnapshot.status 必须是 RunStatus")
        if not isinstance(self.session_state, SessionState):
            raise ValueError("RunSnapshot.session_state 必须是 SessionState")
        if self.round_state is not None and not isinstance(
            self.round_state, RoundState
        ):
            raise ValueError("RunSnapshot.round_state 必须是 RoundState 或 None")
        _ensure_int_range("round_no", self.round_no, 0, 6)
        _ensure_non_negative_int("game_index", self.game_index)
        _ensure_non_negative_int("saved_games", self.saved_games)
        _ensure_non_negative_int("event_seq", self.event_seq)
        if not isinstance(self.message, str):
            raise ValueError("RunSnapshot.message 必须是 str")
        if not isinstance(self.end_reason, RunEndReason):
            raise ValueError("RunSnapshot.end_reason 必须是 RunEndReason")
        _ensure_non_negative_finite_float("updated_at", self.updated_at)


@dataclass(frozen=True, slots=True)
class RunEvent:
    """带递增序号的事件；关键事件不得丢失，UI 可按 run_id/序号去重。"""

    run_id: str
    seq: int
    at: float
    kind: EventKind
    message: str
    session_state: SessionState
    round_state: RoundState | None
    round_no: int

    def __post_init__(self) -> None:
        _ensure_nonempty_str("RunEvent.run_id", self.run_id)
        _ensure_positive_int("RunEvent.seq", self.seq)
        _ensure_non_negative_finite_float("RunEvent.at", self.at)
        if not isinstance(self.kind, EventKind):
            raise ValueError("RunEvent.kind 必须是 EventKind")
        if not isinstance(self.message, str):
            raise ValueError("RunEvent.message 必须是 str")
        if not isinstance(self.session_state, SessionState):
            raise ValueError("RunEvent.session_state 必须是 SessionState")
        if self.round_state is not None and not isinstance(
            self.round_state, RoundState
        ):
            raise ValueError("RunEvent.round_state 必须是 RoundState 或 None")
        _ensure_int_range("round_no", self.round_no, 0, 6)


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """一次 ``AutomationEngine.run()`` 的不可变结果摘要。"""

    run_id: str
    status: RunStatus
    reason: RunEndReason
    message: str
    saved_games: int

    def __post_init__(self) -> None:
        _ensure_nonempty_str("RunOutcome.run_id", self.run_id)
        if not isinstance(self.status, RunStatus):
            raise ValueError("RunOutcome.status 必须是 RunStatus")
        if not isinstance(self.reason, RunEndReason):
            raise ValueError("RunOutcome.reason 必须是 RunEndReason")
        if not isinstance(self.message, str):
            raise ValueError("RunOutcome.message 必须是 str")
        _ensure_non_negative_int("RunOutcome.saved_games", self.saved_games)


@dataclass(frozen=True, slots=True)
class RoundRecord:
    """已确认结束的一回合的结构化记录；不保存模型自然语言理由。"""

    round_no: int
    final_snapshot: RoundObservation
    instrument_decision: InstrumentDecision
    outcome: RoundOutcome
    condition_evaluation: ConditionEvaluation | None = None
    instrument_skip_reason: InstrumentSkipReason | None = None
    instrument_action: ActionRecord | None = None
    valuation: ValuationRecord | None = None
    report_check: ReportCheckRecord | None = None
    bidding: BiddingRecord | None = None
    exit_decision: ExitDecision | None = None
    exit_actions: tuple[ActionRecord, ...] = ()
    final_bid_plan: FinalBidPlan | None = None
    bid_actions: tuple[ActionRecord, ...] = ()

    def __post_init__(self) -> None:
        _ensure_int_range("RoundRecord.round_no", self.round_no, 1, 6)
        if not isinstance(self.final_snapshot, RoundObservation):
            raise ValueError("final_snapshot 必须是 RoundObservation")
        if self.final_snapshot.round_no != self.round_no:
            raise ValueError("final_snapshot.round_no 与 RoundRecord.round_no 不一致")
        if not isinstance(self.instrument_decision, InstrumentDecision):
            raise ValueError("instrument_decision 必须是 InstrumentDecision")
        if self.instrument_decision.round_no != self.round_no:
            raise ValueError("instrument_decision.round_no 不一致")
        if not isinstance(self.outcome, RoundOutcome):
            raise ValueError("RoundRecord.outcome 必须是 RoundOutcome")
        if self.condition_evaluation is not None and not isinstance(
            self.condition_evaluation, ConditionEvaluation
        ):
            raise ValueError("condition_evaluation 类型非法")
        if self.instrument_skip_reason is not None and not isinstance(
            self.instrument_skip_reason, InstrumentSkipReason
        ):
            raise ValueError("instrument_skip_reason 类型非法")
        if self.instrument_action is not None and not isinstance(
            self.instrument_action, ActionRecord
        ):
            raise ValueError("instrument_action 必须是 ActionRecord 或 None")
        if self.instrument_action is not None and (
            self.instrument_action.receipt.action is not ActionKind.USE_INSTRUMENT
        ):
            raise ValueError("instrument_action 必须是 USE_INSTRUMENT")
        if self.valuation is not None and not isinstance(
            self.valuation, ValuationRecord
        ):
            raise ValueError("valuation 类型非法")
        if self.report_check is not None and not isinstance(
            self.report_check, ReportCheckRecord
        ):
            raise ValueError("report_check 类型非法")
        if self.bidding is not None and not isinstance(self.bidding, BiddingRecord):
            raise ValueError("bidding 类型非法")
        if self.exit_decision is not None and not isinstance(
            self.exit_decision, ExitDecision
        ):
            raise ValueError("exit_decision 类型非法")
        if self.final_bid_plan is not None and not isinstance(
            self.final_bid_plan, FinalBidPlan
        ):
            raise ValueError("final_bid_plan 类型非法")
        for action in self.exit_actions:
            if not isinstance(action, ActionRecord):
                raise ValueError("exit_actions 元素必须是 ActionRecord")
            if action.receipt.action not in (
                ActionKind.OPEN_EXIT_CONFIRM,
                ActionKind.CONFIRM_EXIT,
            ):
                raise ValueError("exit_actions 只能包含退出相关动作")
        for action in self.bid_actions:
            if not isinstance(action, ActionRecord):
                raise ValueError("bid_actions 元素必须是 ActionRecord")
            if action.receipt.action not in (
                ActionKind.CLEAR_BID_AMOUNT,
                ActionKind.ENTER_BID_AMOUNT,
                ActionKind.SUBMIT_BID,
            ):
                raise ValueError("bid_actions 只能包含金额输入/提交动作")
        if self.outcome is RoundOutcome.EXITED:
            if self.exit_decision is None or not self.exit_decision.requested:
                raise ValueError("EXITED 回合必须有 requested=True 的退出决策")
            if self.final_bid_plan is not None or any(
                action.receipt.action is ActionKind.SUBMIT_BID
                for action in self.bid_actions
            ):
                raise ValueError("退出回合不能出现最终出价计划或提交动作")
            if not any(
                action.receipt.action is ActionKind.CONFIRM_EXIT
                for action in self.exit_actions
            ):
                raise ValueError("EXITED 回合必须记录退出确认动作")
        else:
            if self.final_bid_plan is None or not self.final_bid_plan.allowed:
                raise ValueError("BID_CONFIRMED 回合必须存在允许提交的 FinalBidPlan")
            if self.bidding is None:
                raise ValueError("BID_CONFIRMED 回合必须有 BiddingRecord")
            if any(
                action.receipt.action is ActionKind.SUBMIT_BID
                for action in self.exit_actions
            ):
                raise ValueError("出价回合不能有提交退出动作")
            if not any(
                action.receipt.action is ActionKind.SUBMIT_BID
                for action in self.bid_actions
            ):
                raise ValueError("BID_CONFIRMED 回合必须记录 SUBMIT_BID 动作")


@dataclass(frozen=True, slots=True)
class GameRecord:
    """整局结束后的完整结构化记录；正常结算或强制退出时一次性交付存储。"""

    run_id: str
    game_id: str
    game_index: int
    config: RunConfig
    started_at: datetime
    finished_at: datetime
    end_kind: GameEndKind
    result: GameResult | None
    rounds: tuple[RoundRecord, ...]
    settlement: SettlementObservation | None

    def __post_init__(self) -> None:
        _ensure_nonempty_str("GameRecord.run_id", self.run_id)
        _ensure_nonempty_str("GameRecord.game_id", self.game_id)
        _ensure_positive_int("GameRecord.game_index", self.game_index)
        if not isinstance(self.config, RunConfig):
            raise ValueError("GameRecord.config 必须是 RunConfig")
        if not isinstance(self.started_at, datetime) or not isinstance(
            self.finished_at, datetime
        ):
            raise ValueError("GameRecord.started_at/finished_at 必须是 datetime")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at 不能早于 started_at")
        if not isinstance(self.end_kind, GameEndKind):
            raise ValueError("GameRecord.end_kind 必须是 GameEndKind")
        if not isinstance(self.rounds, tuple) or not self.rounds:
            raise ValueError("GameRecord.rounds 必须是非空 tuple")
        for index, record in enumerate(self.rounds, start=1):
            if not isinstance(record, RoundRecord):
                raise ValueError("rounds 元素必须是 RoundRecord")
            if record.round_no != index:
                raise ValueError("GameRecord.rounds 必须从 R1 连续编号")
        if self.end_kind is GameEndKind.SETTLED:
            if self.settlement is None or self.result is None:
                raise ValueError("SETTLED 局必须有 settlement 与 result")
            if not isinstance(self.settlement, SettlementObservation):
                raise ValueError("settlement 类型非法")
            if not isinstance(self.result, GameResult):
                raise ValueError("result 类型非法")
            if self.result is not self.settlement.result:
                raise ValueError("result 与 settlement.result 不一致")
            if any(
                round_record.outcome is not RoundOutcome.BID_CONFIRMED
                for round_record in self.rounds
            ):
                raise ValueError("正常结算局的每回合都必须是 BID_CONFIRMED")
        else:
            if self.settlement is not None or self.result is not None:
                raise ValueError("EXITED 局不能带 settlement 或 result")
            if self.rounds[-1].outcome is not RoundOutcome.EXITED:
                raise ValueError("EXITED 局的最后一回合必须是 EXITED")
            if any(
                round_record.outcome is RoundOutcome.EXITED
                for round_record in self.rounds[:-1]
            ):
                raise ValueError("只有最后一回合可以以 EXITED 结束")

    @property
    def final_grid(self) -> tuple[GridItem, ...]:
        """正常结算局的全揭示网格；退出局没有真值网格（返回空 tuple）。"""
        if self.settlement is None:
            return ()
        return self.settlement.final_grid


@dataclass(frozen=True, slots=True)
class RunRecord:
    """一次运行的完整内存记录（成功保存的局 + 可选未保存局）。"""

    run_id: str
    config: RunConfig
    started_at: datetime
    finished_at: datetime
    status: RunStatus
    reason: RunEndReason
    message: str
    games: tuple[GameRecord, ...]
    unsaved_game: GameRecord | None = None

    def __post_init__(self) -> None:
        _ensure_nonempty_str("RunRecord.run_id", self.run_id)
        if not isinstance(self.config, RunConfig):
            raise ValueError("RunRecord.config 必须是 RunConfig")
        if not isinstance(self.started_at, datetime) or not isinstance(
            self.finished_at, datetime
        ):
            raise ValueError("RunRecord.started_at/finished_at 必须是 datetime")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at 不能早于 started_at")
        if not isinstance(self.status, RunStatus):
            raise ValueError("RunRecord.status 必须是 RunStatus")
        if not isinstance(self.reason, RunEndReason):
            raise ValueError("RunRecord.reason 必须是 RunEndReason")
        if not isinstance(self.message, str):
            raise ValueError("RunRecord.message 必须是 str")
        if not isinstance(self.games, tuple):
            raise ValueError("RunRecord.games 必须是 tuple")
        for game in self.games:
            if not isinstance(game, GameRecord):
                raise ValueError("RunRecord.games 元素必须是 GameRecord")
        if self.unsaved_game is not None and not isinstance(
            self.unsaved_game, GameRecord
        ):
            raise ValueError("RunRecord.unsaved_game 必须是 GameRecord 或 None")


def _ensure_nonempty_str(name: str, value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须是非空 str：{value!r}")


def _ensure_positive_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} 必须是正整数：{value!r}")


def _ensure_non_negative_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} 必须是非负 int：{value!r}")


def _ensure_int_range(name: str, value: int, minimum: int, maximum: int) -> None:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not minimum <= value <= maximum
    ):
        raise ValueError(f"{name} 必须是 {minimum}..{maximum} 的 int：{value!r}")


def _ensure_non_negative_finite_float(name: str, value: float) -> None:
    if not isinstance(value, float) or not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{name} 必须是非负有限 float：{value!r}")
