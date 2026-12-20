"""simple_linear 出价模型 ``SimpleLinearBiddingModel``（实现 ``forward`` 与 ``config_snapshot``）。

管线：输入上下文 → 预算/价值视图 → 天黑了固定比例分支 → 正常局对手 H 场景预判
→ 候选生成 → 收益/风险评估与选择 → 退出建议 → 输出。``forward`` 内任何计算异常
都被捕获并回退到本人上回合实际出价（无则 1），不向调用方抛出。
"""

from __future__ import annotations

import logging
import time
from decimal import ROUND_FLOOR, Decimal

from nte_auction.common.debug import DebugTrace, TraceLevel, current_trace
from nte_auction.common.log import get_logger
from nte_auction.models.snapshot import ModelParameter, ModelSnapshot

from ..base import BiddingModel
from ..budget import BudgetView, compute_budget
from ..contracts import (
    BiddingIntent,
    BiddingModelInput,
    BiddingModelOutput,
)
from ..value_view import ValueView
from .candidates import CandidateSet, build_candidates
from .context import BiddingContext, build_context
from .exit_policy import ExitAssessment, evaluate_exit
from .opponent import BidScenario, OpponentForecast, OpponentForecaster
from .selection import (
    CandidateEvaluation,
    SelectionResult,
    evaluate_candidates,
    select_bid,
)
from .settings import SimpleLinearSettings

MODEL_NAME: str = "simple_linear"
_LOGGER_NAME: str = "models.bidding.simple_linear"


class SimpleLinearBiddingModel(BiddingModel):
    """simple_linear：有明确目的（拿下/黏人/装糖/观望）的第一版出价模型。"""

    _settings: SimpleLinearSettings
    _opponent_forecaster: OpponentForecaster
    _logger: logging.Logger

    def __init__(
        self,
        settings: SimpleLinearSettings | None = None,
        opponent_forecaster: OpponentForecaster | None = None,
    ) -> None:
        self._settings = settings if settings is not None else SimpleLinearSettings()
        self._opponent_forecaster = (
            opponent_forecaster
            if opponent_forecaster is not None
            else OpponentForecaster(self._settings)
        )
        self._logger = get_logger(_LOGGER_NAME)

    def config_snapshot(self) -> ModelSnapshot:
        """返回装配时实际生效的全部 11 个设置项的只读参数快照。

        快照取自 ``self._settings``（构造时注入的实际有效设置，不是新建默认值），
        字段名与 ``SimpleLinearSettings`` 完全一致，按固定顺序输出；预算规则属于
        ``BiddingModelInput``，不在模型参数快照内。无命名配置档，``config_name``
        固定为空串。
        """
        settings: SimpleLinearSettings = self._settings
        return ModelSnapshot(
            model_id=MODEL_NAME,
            config_name="",
            parameters=(
                ModelParameter.from_int(
                    "exit_small_grid_max", settings.exit_small_grid_max
                ),
                ModelParameter.from_int(
                    "exit_low_mean_max", settings.exit_low_mean_max
                ),
                ModelParameter.from_int(
                    "exit_street_premium", settings.exit_street_premium
                ),
                ModelParameter.from_float(
                    "exit_unknown_ratio", settings.exit_unknown_ratio
                ),
                ModelParameter.from_float(
                    "first_raise_ratio", settings.first_raise_ratio
                ),
                ModelParameter.from_float(
                    "high_extra_raise_ratio", settings.high_extra_raise_ratio
                ),
                ModelParameter.from_float("trend_weight", settings.trend_weight),
                ModelParameter.from_int_tuple(
                    "dark_bid_percentages", settings.dark_bid_percentages
                ),
                ModelParameter.from_float_tuple(
                    "opening_h_ratios", settings.opening_h_ratios
                ),
                ModelParameter.from_float_tuple(
                    "opening_h_probabilities", settings.opening_h_probabilities
                ),
                ModelParameter.from_float_tuple(
                    "opponent_scenario_probabilities",
                    settings.opponent_scenario_probabilities,
                ),
            ),
        )

    def forward(self, model_input: BiddingModelInput) -> BiddingModelOutput:
        if not isinstance(model_input, BiddingModelInput):
            raise TypeError("SimpleLinearBiddingModel.forward 需要 BiddingModelInput")
        start_time: float = time.perf_counter()
        trace: DebugTrace | None = current_trace()
        if trace is not None:
            trace.emit(
                category="bidding.forward.start",
                message="开始出价",
                data={
                    "round": str(model_input.round),
                    "factor": str(model_input.factor),
                    "buff": model_input.buff.value,
                    "players": str(len(model_input.players)),
                    "high_value_item_count": str(len(model_input.high_value_item_ids)),
                },
            )
        self._logger.debug(
            "forward start round=%d factor=%r buff=%s",
            model_input.round,
            model_input.factor,
            model_input.buff.value,
        )
        try:
            context: BiddingContext = build_context(model_input)
            value_view: ValueView = ValueView(model_input.value_distribution)
            budget: BudgetView = compute_budget(
                value_view.mean,
                model_input.high_value_item_ids,
                model_input.budget_rule,
            )
            self._emit_context(context)
            self._emit_budget(budget)

            if context.is_dark:
                output: BiddingModelOutput = self._dark_output(budget, context)
                self._emit_finish(output, start_time)
                self._logger.debug(
                    "forward done dark round=%d bid=%d elapsed_ms=%.2f",
                    context.round_no,
                    output.bid_decision,
                    (time.perf_counter() - start_time) * 1000.0,
                )
                return output

            forecast: OpponentForecast = self._opponent_forecaster.forecast(
                context, budget
            )
            self._emit_opponent(forecast)

            candidate_set: CandidateSet = build_candidates(
                context, value_view, budget, forecast.scenarios
            )
            self._emit_candidates(candidate_set)
            evaluations: tuple[CandidateEvaluation, ...] = evaluate_candidates(
                candidate_set,
                forecast.scenarios,
                context.factor,
                budget,
                value_view,
            )
            selection: SelectionResult = select_bid(
                candidate_set, evaluations, context
            )
            exit_assessment: ExitAssessment = evaluate_exit(
                context, value_view, self._settings
            )
            self._emit_select(selection, evaluations)
            self._emit_exit(exit_assessment, context)

            output = BiddingModelOutput(
                bid_decision=selection.bid_decision,
                suggest_exit=exit_assessment.suggest_exit,
                intent=selection.intent,
                reason=selection.reason,
            )
            self._emit_finish(output, start_time)
            self._logger.debug(
                "forward done round=%d bid=%d intent=%s suggest_exit=%s elapsed_ms=%.2f",
                context.round_no,
                output.bid_decision,
                output.intent.value,
                str(output.suggest_exit),
                (time.perf_counter() - start_time) * 1000.0,
            )
            return output
        except Exception as exc:
            fallback: int = _safe_fallback_bid(model_input)
            error_text: str = f"{type(exc).__name__}: {exc}"
            self._logger.exception(
                "出价模型计算异常，使用兜底出价 %d：%s", fallback, error_text
            )
            if trace is not None:
                trace.emit(
                    category="bidding.fallback",
                    message="出价计算异常，沿用上回合出价",
                    level=TraceLevel.ERROR,
                    data={
                        "round": str(model_input.round),
                        "fallback_bid": str(fallback),
                        "error": error_text,
                        "elapsed_ms": f"{(time.perf_counter() - start_time) * 1000.0:.2f}",
                    },
                )
            output = BiddingModelOutput(
                bid_decision=fallback,
                suggest_exit=False,
                intent=BiddingIntent.FALLBACK,
                reason=f"异常兜底：{error_text}",
            )
            self._emit_finish(output, start_time)
            return output

    def _dark_output(
        self,
        budget: BudgetView,
        context: BiddingContext,
    ) -> BiddingModelOutput:
        bid: int = compute_dark_bid(
            budget.adjusted_warehouse_value,
            context.round_no,
            self._settings,
        )
        percentage: int = self._settings.dark_bid_percentages[context.round_no - 1]
        reason: str = (
            f"天黑了：按修正后仓库价 {budget.adjusted_warehouse_value} × "
            f"{percentage}% 出价 {bid}"
        )
        return BiddingModelOutput(
            bid_decision=bid,
            suggest_exit=False,
            intent=BiddingIntent.ESTIMATE_RATIO,
            reason=reason,
        )

    def _emit_context(self, context: BiddingContext) -> None:
        self._emit(
            "bidding.context",
            "解析出价上下文",
            {
                "round": str(context.round_no),
                "factor": format(context.factor, "f"),
                "buff": context.buff.value,
                "is_dark": str(context.is_dark),
                "own_previous_bid": str(context.own_previous_bid),
                "has_own_previous_bid": str(context.has_own_previous_bid),
                "previous_max_bid": str(context.previous_max_bid),
                "previous_other_max_bid": str(context.previous_other_max_bid),
                "has_previous_other_bid": str(context.has_previous_other_bid),
                "system_estimate": str(context.system_estimate),
                "grid_total_estimate": str(context.grid_total_estimate),
                "known_value": str(context.known_value),
                "unknown_expected_value": str(context.unknown_expected_value),
                "reliability": context.reliability.value,
            },
        )

    def _emit_budget(self, budget: BudgetView) -> None:
        self._emit(
            "bidding.budget",
            "计算修正后仓库价与出价上限",
            {
                "mean": str(budget.mean),
                "budget_ratio": str(budget.budget_ratio),
                "budget_offset": str(budget.budget_offset),
                "special_adjust": str(budget.special_adjust),
                "adjusted_warehouse_value": str(budget.adjusted_warehouse_value),
                "bid_cap": str(budget.bid_cap),
            },
        )

    def _emit_opponent(self, forecast: OpponentForecast) -> None:
        self._emit(
            "bidding.opponent",
            "预判其他玩家最高出价 H 场景",
            {
                "source": forecast.source,
                "scenario_count": str(len(forecast.scenarios)),
                "scenarios": _format_scenarios(forecast.scenarios),
            },
        )

    def _emit_candidates(self, candidate_set: CandidateSet) -> None:
        self._emit(
            "bidding.candidates",
            "生成候选出价",
            {
                "bids": ",".join(
                    str(candidate.bid) for candidate in candidate_set.candidates
                ),
                "wait_price": str(candidate_set.wait_price),
                "wait_from_previous_bid": str(
                    candidate_set.wait_from_previous_bid
                ),
                "stick_available": str(candidate_set.stick.available),
                "stick_price": str(candidate_set.stick.price),
            },
        )

    def _emit_select(
        self,
        selection: SelectionResult,
        evaluations: tuple[CandidateEvaluation, ...],
    ) -> None:
        self._emit(
            "bidding.select",
            "评估并选择候选出价",
            {
                "evaluations": _format_evaluations(evaluations),
                "selected_bid": str(selection.bid_decision),
                "intent": selection.intent.value,
                "win_probability": format(selection.selected.win_probability, "f"),
                "expected_profit": format(selection.selected.expected_profit, "f"),
                "loss_risk": format(selection.selected.loss_risk, "f"),
                "loss_risk_note": "分位数线性插值近似 P(V<bid)，非真实尾部概率",
                "reason": selection.reason,
            },
        )

    def _emit_exit(
        self,
        assessment: ExitAssessment,
        context: BiddingContext,
    ) -> None:
        self._emit(
            "bidding.exit",
            "计算退出建议",
            {
                "suggest_exit": str(assessment.suggest_exit),
                "conditions": ",".join(assessment.conditions),
                "reason": assessment.reason,
                "street_price": str(context.previous_other_max_bid),
                "has_previous_other_bid": str(context.has_previous_other_bid),
                "reliability": context.reliability.value,
            },
        )

    def _emit_finish(
        self,
        output: BiddingModelOutput,
        start_time: float,
    ) -> None:
        self._emit(
            "bidding.forward.finish",
            "出价完成",
            {
                "bid_decision": str(output.bid_decision),
                "suggest_exit": str(output.suggest_exit),
                "intent": output.intent.value,
                "reason": output.reason,
                "elapsed_ms": f"{(time.perf_counter() - start_time) * 1000.0:.2f}",
            },
        )

    def _emit(
        self,
        category: str,
        message: str,
        data: dict[str, str],
        level: TraceLevel = TraceLevel.DEBUG,
    ) -> None:
        trace: DebugTrace | None = current_trace()
        if trace is not None:
            trace.emit(
                category=category,
                message=message,
                level=level,
                data=data,
            )


def compute_dark_bid(base: int, round_no: int, settings: SimpleLinearSettings) -> int:
    """天黑了固定比例出价：max(1, floor(base × ratio[round]))，Decimal 向下取整。"""
    if not 1 <= round_no <= len(settings.dark_bid_percentages):
        raise ValueError(f"非法 round：{round_no}")
    percentage: int = settings.dark_bid_percentages[round_no - 1]
    raw: Decimal = (
        Decimal(base) * Decimal(percentage) / Decimal(100)
    )
    floored: int = int(raw.to_integral_value(rounding=ROUND_FLOOR))
    return max(1, floored)


def fallback_bid(model_input: BiddingModelInput) -> int:
    """异常兜底：沿用本人上回合有效实际出价；无则最小合法正数 1。"""
    previous_index: int = model_input.round - 2
    if previous_index >= 0:
        previous_bid: int = model_input.own_bidding_history[previous_index]
        if previous_bid > 0:
            return previous_bid
    return 1


def _safe_fallback_bid(model_input: BiddingModelInput) -> int:
    """兜底读取本身也不允许再抛出异常；异常时取最小合法正数 1。"""
    try:
        return fallback_bid(model_input)
    except Exception:
        return 1


def _format_scenarios(scenarios: tuple[BidScenario, ...]) -> str:
    parts: list[str] = []
    for scenario in scenarios:
        parts.append(f"{scenario.h}:{format(scenario.probability, 'f')}")
    return "|".join(parts)


def _format_evaluations(
    evaluations: tuple[CandidateEvaluation, ...],
) -> str:
    parts: list[str] = []
    for evaluation in evaluations:
        sources: str = ",".join(source.value for source in evaluation.sources)
        parts.append(
            f"{evaluation.bid}:p={format(evaluation.win_probability, 'f')}"
            f":ev={evaluation.expected_profit:.2f}"
            f":risk={evaluation.loss_risk:.4f}"
            f":src={sources}"
        )
    return "|".join(parts)
