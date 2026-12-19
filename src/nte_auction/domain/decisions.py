"""纯策略的输出对象与结构化模型决策记录（不含自然语言理由）。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from nte_auction.models.bidding import BiddingIntent
from nte_auction.models.valuation.contracts import (
    MAX_PRICE_ESTIMATE,
    MIN_PRICE_ESTIMATE,
    Reliability,
    ValueDistribution,
)

from .enums import (
    BidGateRejection,
    ConditionCombinator,
    ConditionKind,
    ExitDecisionReason,
    ExitStrategy,
    InstrumentBranch,
    InstrumentId,
    InstrumentPolicyMode,
    InstrumentSkipReason,
)
from .observations import PlayerLevelObservation


@dataclass(frozen=True, slots=True)
class ConditionOutcome:
    """一条条件行的评估结果。禁用的行不计入组合。"""

    rule_index: int
    kind: ConditionKind
    enabled: bool
    satisfied: bool

    def __post_init__(self) -> None:
        if not isinstance(self.rule_index, int) or isinstance(self.rule_index, bool):
            raise ValueError("ConditionOutcome.rule_index 必须是 int")
        if self.rule_index < 0:
            raise ValueError("ConditionOutcome.rule_index 不能为负")
        if not isinstance(self.kind, ConditionKind):
            raise ValueError(f"非法 ConditionOutcome.kind：{self.kind!r}")
        if not isinstance(self.enabled, bool) or not isinstance(self.satisfied, bool):
            raise ValueError("ConditionOutcome.enabled/satisfied 必须是 bool")


@dataclass(frozen=True, slots=True)
class ConditionEvaluation:
    """一次条件策略的完整评估证据（基于上一已完成回合快照）。"""

    round_no: int
    previous_round: int
    combinator: ConditionCombinator
    outcomes: tuple[ConditionOutcome, ...]
    satisfied: bool
    total_cells: int = 0
    total_cells_precise: bool = False

    def __post_init__(self) -> None:
        _ensure_round_no("ConditionEvaluation.round_no", self.round_no)
        if (
            not isinstance(self.previous_round, int)
            or isinstance(self.previous_round, bool)
            or not 0 <= self.previous_round <= 6
        ):
            raise ValueError("ConditionEvaluation.previous_round 必须在 0..6")
        if self.previous_round != 0 and self.previous_round != self.round_no - 1:
            raise ValueError("previous_round 必须是当前回合的上一回合")
        if not isinstance(self.combinator, ConditionCombinator):
            raise ValueError("非法 combinator")
        if not isinstance(self.outcomes, tuple):
            raise ValueError("ConditionEvaluation.outcomes 必须是 tuple")
        for outcome in self.outcomes:
            if not isinstance(outcome, ConditionOutcome):
                raise ValueError("outcomes 元素必须是 ConditionOutcome")
        seen: set[int] = set()
        for outcome in self.outcomes:
            if outcome.rule_index in seen:
                raise ValueError("ConditionEvaluation.outcomes 的 rule_index 不能重复")
            seen.add(outcome.rule_index)
        if not isinstance(self.satisfied, bool):
            raise ValueError("ConditionEvaluation.satisfied 必须是 bool")
        _ensure_non_negative_int("ConditionEvaluation.total_cells", self.total_cells)
        if self.total_cells > 250:
            raise ValueError("ConditionEvaluation.total_cells 不能超过 250")
        if not isinstance(self.total_cells_precise, bool):
            raise ValueError("total_cells_precise 必须是 bool")
        if self.previous_round == 0 and self.satisfied:
            raise ValueError("没有上一回合时条件必须判定为不满足")


@dataclass(frozen=True, slots=True)
class InstrumentDecision:
    """本回合道具与分支决策；只描述“应当选什么”，不表示已经使用。"""

    round_no: int
    mode: InstrumentPolicyMode
    branch: InstrumentBranch
    chosen: InstrumentId | None
    skip_reason: InstrumentSkipReason | None = None
    conditions: ConditionEvaluation | None = None

    def __post_init__(self) -> None:
        _ensure_round_no("InstrumentDecision.round_no", self.round_no)
        if not isinstance(self.mode, InstrumentPolicyMode):
            raise ValueError("非法 InstrumentDecision.mode")
        if not isinstance(self.branch, InstrumentBranch):
            raise ValueError("非法 InstrumentDecision.branch")
        if self.chosen is not None and not isinstance(self.chosen, InstrumentId):
            raise ValueError("非法 InstrumentDecision.chosen")
        if self.skip_reason is not None and not isinstance(
            self.skip_reason, InstrumentSkipReason
        ):
            raise ValueError("非法 InstrumentDecision.skip_reason")
        if self.conditions is not None and not isinstance(
            self.conditions, ConditionEvaluation
        ):
            raise ValueError("非法 InstrumentDecision.conditions")
        if self.round_no == 6 and self.chosen is not None:
            raise ValueError("第 6 回合禁止使用道具")
        if self.chosen is not None:
            if self.skip_reason is not None:
                raise ValueError("已选道具时不能同时带 skip_reason")
            if self.branch is InstrumentBranch.NONE:
                raise ValueError("已选道具时 branch 不能为 NONE")
        elif self.skip_reason is None:
            raise ValueError("未选道具时必须说明 skip_reason")
        if self.mode is InstrumentPolicyMode.NONE:
            if self.branch is not InstrumentBranch.NONE or self.conditions is not None:
                raise ValueError("NONE 策略的 branch 必须为 NONE 且不能带条件")
        if self.mode is InstrumentPolicyMode.CONDITIONAL:
            if self.conditions is None:
                raise ValueError("CONDITIONAL 决策必须带条件评估")
        elif self.conditions is not None:
            raise ValueError("只有 CONDITIONAL 决策可以带条件评估")


@dataclass(frozen=True, slots=True)
class ExitDecision:
    """退出策略的纯判定结果；不表示已经发送退出动作。"""

    round_no: int
    strategy: ExitStrategy
    suggest_exit: bool
    system_estimate: int
    threshold: int
    requested: bool
    reason: ExitDecisionReason

    def __post_init__(self) -> None:
        _ensure_round_no("ExitDecision.round_no", self.round_no)
        if not isinstance(self.strategy, ExitStrategy):
            raise ValueError("非法 ExitDecision.strategy")
        if not isinstance(self.suggest_exit, bool) or not isinstance(
            self.requested, bool
        ):
            raise ValueError("ExitDecision.suggest_exit/requested 必须是 bool")
        _ensure_non_negative_int("ExitDecision.system_estimate", self.system_estimate)
        _ensure_non_negative_int("ExitDecision.threshold", self.threshold)
        if not isinstance(self.reason, ExitDecisionReason):
            raise ValueError("非法 ExitDecision.reason")
        if self.strategy is ExitStrategy.NEVER:
            if self.requested or self.reason is not ExitDecisionReason.POLICY_NEVER:
                raise ValueError("NEVER 策略的 requested/reason 不一致")
        elif self.strategy is ExitStrategy.MODEL_SUGGESTION:
            expected_reason: ExitDecisionReason = (
                ExitDecisionReason.MODEL_SUGGESTED
                if self.suggest_exit
                else ExitDecisionReason.MODEL_DECLINED
            )
            if self.requested != self.suggest_exit or self.reason is not expected_reason:
                raise ValueError("MODEL_SUGGESTION 的 requested/reason 不一致")
        else:
            if self.threshold == 0:
                if self.requested or self.reason is not ExitDecisionReason.THRESHOLD_DISABLED:
                    raise ValueError("阈值为 0 时不应退出")
            elif self.system_estimate == 0:
                if self.requested or self.reason is not ExitDecisionReason.ESTIMATE_UNKNOWN:
                    raise ValueError("系统估价未知时不应退出")
            else:
                should_exit: bool = self.system_estimate < self.threshold
                expected: ExitDecisionReason = (
                    ExitDecisionReason.THRESHOLD_TRIGGERED
                    if should_exit
                    else ExitDecisionReason.THRESHOLD_NOT_MET
                )
                if self.requested != should_exit or self.reason is not expected:
                    raise ValueError("阈值退出的 requested/reason 不一致")


@dataclass(frozen=True, slots=True)
class FinalBidPlan:
    """模型原值经回合/重复/资产/时间安全门后的最终出价计划。

    ``allowed=False`` 时 ``final_bid=0``，且不会进入金额输入与提交。
    """

    round_no: int
    original_bid: int
    assets: int
    final_bid: int
    allowed: bool
    clamped_by_assets: bool
    rejection: BidGateRejection | None = None

    def __post_init__(self) -> None:
        _ensure_round_no("FinalBidPlan.round_no", self.round_no)
        if not isinstance(self.original_bid, int) or isinstance(self.original_bid, bool):
            raise ValueError("FinalBidPlan.original_bid 必须是 int")
        if (
            not isinstance(self.assets, int)
            or isinstance(self.assets, bool)
            or self.assets < 0
        ):
            raise ValueError("FinalBidPlan.assets 必须是非负 int")
        if (
            not isinstance(self.final_bid, int)
            or isinstance(self.final_bid, bool)
            or self.final_bid < 0
        ):
            raise ValueError("FinalBidPlan.final_bid 必须是非负 int")
        if not isinstance(self.allowed, bool) or not isinstance(
            self.clamped_by_assets, bool
        ):
            raise ValueError("FinalBidPlan.allowed/clamped_by_assets 必须是 bool")
        if self.rejection is not None and not isinstance(
            self.rejection, BidGateRejection
        ):
            raise ValueError("非法 FinalBidPlan.rejection")
        if self.allowed:
            if self.rejection is not None:
                raise ValueError("允许出价时不能有 rejection")
            if self.original_bid < 1 or self.final_bid < 1:
                raise ValueError("允许出价时金额必须 >= 1")
            if self.final_bid > self.assets:
                raise ValueError("最终出价不能超过资产")
            expected_final: int = min(self.original_bid, self.assets)
            if self.final_bid != expected_final:
                raise ValueError("FinalBidPlan.final_bid 必须等于 min(原值, 资产)")
            if self.clamped_by_assets != (self.original_bid > self.assets):
                raise ValueError("clamped_by_assets 标记不一致")
        else:
            if self.rejection is None:
                raise ValueError("拒绝时必须给 rejection")
            if self.final_bid != 0 or self.clamped_by_assets:
                raise ValueError("拒绝时 final_bid 必须为 0 且不能标记截断")


@dataclass(frozen=True, slots=True)
class ValuationRecord:
    """持久化用的估价结构化摘要（刻意不含模型自然语言 reason）。"""

    price_estimate: int
    distribution: ValueDistribution
    point_method: str
    config_name: str
    known_value: int
    unknown_expected_value: int
    reliability: Reliability

    def __post_init__(self) -> None:
        if (
            not isinstance(self.price_estimate, int)
            or isinstance(self.price_estimate, bool)
            or not MIN_PRICE_ESTIMATE <= self.price_estimate <= MAX_PRICE_ESTIMATE
        ):
            raise ValueError(f"非法 price_estimate：{self.price_estimate!r}")
        if not isinstance(self.distribution, ValueDistribution):
            raise ValueError("ValuationRecord.distribution 必须是 ValueDistribution")
        _ensure_nonempty_str("point_method", self.point_method)
        _ensure_nonempty_str("config_name", self.config_name)
        _ensure_non_negative_int("known_value", self.known_value)
        _ensure_non_negative_int(
            "unknown_expected_value", self.unknown_expected_value
        )
        if not isinstance(self.reliability, Reliability):
            raise ValueError("ValuationRecord.reliability 必须是 Reliability")


@dataclass(frozen=True, slots=True)
class BiddingRecord:
    """持久化用的出价结构化摘要（刻意不含模型自然语言 reason）。"""

    bid_decision: int
    suggest_exit: bool
    intent: BiddingIntent

    def __post_init__(self) -> None:
        if (
            not isinstance(self.bid_decision, int)
            or isinstance(self.bid_decision, bool)
            or self.bid_decision < 1
        ):
            raise ValueError("BiddingRecord.bid_decision 必须是 >=1 的 int")
        if not isinstance(self.suggest_exit, bool):
            raise ValueError("BiddingRecord.suggest_exit 必须是 bool")
        if not isinstance(self.intent, BiddingIntent):
            raise ValueError("BiddingRecord.intent 必须是 BiddingIntent")


class ReportSkipReason(Enum):
    """举报检查未取得等级读数的原因。"""

    DISABLED = "disabled"
    INSUFFICIENT_TIME = "insufficient_time"
    NOT_SENT = "not_sent"
    PAGE_NOT_CONFIRMED = "page_not_confirmed"
    READ_FAILED = "read_failed"


@dataclass(frozen=True, slots=True)
class ReportCheckRecord:
    """一次可选举报判定的证据与结果。"""

    performed: bool
    levels: tuple[PlayerLevelObservation, ...] = ()
    newly_exited_player_indices: tuple[int, ...] = ()
    skip_reason: ReportSkipReason | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.performed, bool):
            raise ValueError("ReportCheckRecord.performed 必须是 bool")
        if not isinstance(self.levels, tuple):
            raise ValueError("ReportCheckRecord.levels 必须是 tuple")
        for level in self.levels:
            if not isinstance(level, PlayerLevelObservation):
                raise ValueError("ReportCheckRecord.levels 元素非法")
        if not isinstance(self.newly_exited_player_indices, tuple):
            raise ValueError("newly_exited_player_indices 必须是 tuple")
        for index in self.newly_exited_player_indices:
            if (
                not isinstance(index, int)
                or isinstance(index, bool)
                or not 0 <= index < 4
            ):
                raise ValueError("newly_exited_player_indices 元素必须在 0..3")
        if len(set(self.newly_exited_player_indices)) != len(
            self.newly_exited_player_indices
        ):
            raise ValueError("newly_exited_player_indices 不能重复")
        if self.skip_reason is not None and not isinstance(
            self.skip_reason, ReportSkipReason
        ):
            raise ValueError("非法 ReportSkipReason")
        if self.performed:
            if self.skip_reason is not None:
                raise ValueError("performed=True 时不能带 skip_reason")
        elif self.skip_reason is None:
            raise ValueError("performed=False 时必须带 skip_reason")


def _ensure_round_no(name: str, value: int) -> None:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or not 1 <= value <= 6
    ):
        raise ValueError(f"{name} 必须是 1..6 的 int：{value!r}")


def _ensure_nonempty_str(name: str, value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须是非空 str：{value!r}")


def _ensure_non_negative_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} 必须是非负 int：{value!r}")
