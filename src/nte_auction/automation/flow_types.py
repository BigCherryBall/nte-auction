"""中枢内部流程共享的控制信号、回合证据收集器与页面集合常量。"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from nte_auction.domain.actions import ActionRecord
from nte_auction.domain.decisions import (
    BiddingRecord,
    ConditionEvaluation,
    ExitDecision,
    FinalBidPlan,
    InstrumentDecision,
    ReportCheckRecord,
    ValuationRecord,
)
from nte_auction.domain.enums import (
    InstrumentSkipReason,
    PageKind,
    RoundOutcome,
    RunEndReason,
)
from nte_auction.domain.observations import ReportObservation, RoundObservation
from nte_auction.models.bidding import BiddingModelOutput, Player
from nte_auction.models.valuation.contracts import EstimationModelOutput

_SAFE_BOOT_PAGES: frozenset[PageKind] = frozenset(
    {PageKind.GAME_MAIN, PageKind.AUCTION_HOME}
)
_EXIT_CONFIRMED_PAGES: frozenset[PageKind] = frozenset(
    {PageKind.GAME_MAIN, PageKind.AUCTION_HOME}
)


class _StopSignal(Exception):
    """用户请求停止：由安全检查点抛出，最外层统一收尾。"""


class _BlockedSignal(Exception):
    """启动安全阻断；不是运行错误。"""

    reason: RunEndReason
    message: str

    def __init__(self, reason: RunEndReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


class _AutomationAbort(Exception):
    """自动操作失败/安全中止，带结构化原因。"""

    reason: RunEndReason
    message: str

    def __init__(self, reason: RunEndReason, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


class _RoundRunResult(Enum):
    NEXT_ROUND = "next_round"
    SETTLEMENT = "settlement"
    EXITED = "exited"


@dataclass(slots=True)
class _RoundAccumulator:
    """单回合运行中的可变证据收集器；最终转成不可变 RoundRecord。"""

    round_no: int
    final_snapshot: RoundObservation | None = None
    condition_evaluation: ConditionEvaluation | None = None
    instrument_decision: InstrumentDecision | None = None
    instrument_skip_reason: InstrumentSkipReason | None = None
    instrument_action: ActionRecord | None = None
    valuation_output: EstimationModelOutput | None = None
    valuation: ValuationRecord | None = None
    report_observation: ReportObservation | None = None
    report_check: ReportCheckRecord | None = None
    bidding_output: BiddingModelOutput | None = None
    bidding: BiddingRecord | None = None
    effective_players: tuple[Player, ...] | None = None
    exit_decision: ExitDecision | None = None
    exit_actions: list[ActionRecord] = field(default_factory=list)
    final_bid_plan: FinalBidPlan | None = None
    bid_actions: list[ActionRecord] = field(default_factory=list)
    bid_attempted: bool = False
    outcome: RoundOutcome | None = None
    recorded: bool = False
