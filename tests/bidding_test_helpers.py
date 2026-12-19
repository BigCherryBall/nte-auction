"""出价模型测试共用辅助：输入构造器、固定预测器与上下文预算辅助。"""

from __future__ import annotations

from nte_auction.models.bidding import (
    AssistantRole,
    BiddingModelInput,
    BudgetRule,
    BudgetView,
    Player,
    compute_budget,
)
from nte_auction.models.bidding.simple_linear import (
    BidScenario,
    BiddingContext,
    OpponentForecast,
    OpponentForecaster,
    SimpleLinearSettings,
    build_context,
)
from nte_auction.models.contracts import MAX_ROUND, FieldBuff
from nte_auction.models.valuation.contracts import Reliability, ValueDistribution


def _hist(*values: int) -> tuple[int, ...]:
    padded: list[int] = [0] * MAX_ROUND
    for index, value in enumerate(values):
        padded[index] = value
    return tuple(padded)


def _rank_history(rank: int, completed: int) -> tuple[int, ...]:
    padded: list[int] = [0] * MAX_ROUND
    for index in range(completed):
        padded[index] = rank
    return tuple(padded)


def _dist(mean: int = 2_000_000, p90: int = 3_000_000) -> ValueDistribution:
    return ValueDistribution(
        mean=mean,
        p10=mean // 2,
        p25=(mean * 3) // 4,
        p50=mean,
        p75=(mean + p90) // 2,
        p90=p90,
    )


def _normal_input(
    round_no: int,
    factor: float,
    *,
    my_bid_history: tuple[int, ...],
    opponent_bid_histories: tuple[
        tuple[int, ...], tuple[int, ...], tuple[int, ...]
    ],
    distribution: ValueDistribution | None = None,
    exited: tuple[bool, bool, bool] = (False, False, False),
    high_value_item_ids: tuple[int, ...] = (),
    budget_rule: BudgetRule | None = None,
    grid_total_estimate: int = 100,
    known_value: int = 0,
    unknown_expected_value: int = -1,
    reliability: Reliability = Reliability.OK,
    system_estimate: int = 100_000,
) -> BiddingModelInput:
    distribution_value: ValueDistribution = (
        distribution if distribution is not None else _dist()
    )
    resolved_unknown: int = (
        distribution_value.mean
        if unknown_expected_value < 0
        else unknown_expected_value
    )
    players: list[Player] = [
        Player(
            name="我自己",
            assistant=AssistantRole.ADLER,
            is_myself=True,
            has_exited=False,
            bidding_history=my_bid_history,
            instrument_history=_hist(),
        )
    ]
    for index in range(3):
        players.append(
            Player(
                name=f"对手{index + 1}",
                assistant=AssistantRole.UNKNOWN,
                is_myself=False,
                has_exited=exited[index],
                bidding_history=opponent_bid_histories[index],
                instrument_history=_hist(),
            )
        )
    resolved_budget: BudgetRule = budget_rule if budget_rule is not None else BudgetRule()
    return BiddingModelInput(
        round=round_no,
        factor=factor,
        value_distribution=distribution_value,
        system_estimate=system_estimate,
        players=tuple(players),
        buff=FieldBuff.STANDARD,
        high_value_item_ids=high_value_item_ids,
        budget_rule=resolved_budget,
        own_bidding_history=my_bid_history,
        grid_total_estimate=grid_total_estimate,
        known_value=known_value,
        unknown_expected_value=resolved_unknown,
        reliability=reliability,
    )


def _dark_input(
    round_no: int,
    factor: float,
    *,
    mean: int = 2_400_001,
    own_bidding_history: tuple[int, ...] | None = None,
    grid_total_estimate: int = 200,
    unknown_expected_value: int = -1,
    ranks: tuple[tuple[int, ...], ...] | None = None,
    budget_rule: BudgetRule | None = None,
) -> BiddingModelInput:
    completed: int = round_no - 1
    if ranks is None:
        rank_tuple: tuple[tuple[int, ...], ...] = (
            _rank_history(1, completed),
            _rank_history(2, completed),
            _rank_history(3, completed),
            _rank_history(4, completed),
        )
    else:
        rank_tuple = ranks
    players: list[Player] = []
    for index in range(4):
        players.append(
            Player(
                name="我自己" if index == 0 else f"对手{index}",
                assistant=AssistantRole.ADLER if index == 0 else AssistantRole.UNKNOWN,
                is_myself=index == 0,
                has_exited=False,
                bidding_history=rank_tuple[index],
                instrument_history=_hist(),
            )
        )
    own_history: tuple[int, ...]
    if own_bidding_history is not None:
        own_history = own_bidding_history
    else:
        own_history = _hist(*([790_000] * completed))
    distribution: ValueDistribution = _dist(mean)
    resolved_unknown: int = (
        distribution.mean if unknown_expected_value < 0 else unknown_expected_value
    )
    resolved_budget: BudgetRule = budget_rule if budget_rule is not None else BudgetRule()
    return BiddingModelInput(
        round=round_no,
        factor=factor,
        value_distribution=distribution,
        system_estimate=100_000,
        players=tuple(players),
        buff=FieldBuff.DARK,
        high_value_item_ids=(),
        budget_rule=resolved_budget,
        own_bidding_history=own_history,
        grid_total_estimate=grid_total_estimate,
        known_value=0,
        unknown_expected_value=resolved_unknown,
        reliability=Reliability.OK,
    )


class _FixedForecaster(OpponentForecaster):
    _fixed_scenarios: tuple[BidScenario, ...]

    def __init__(self, scenarios: tuple[BidScenario, ...]) -> None:
        super().__init__(SimpleLinearSettings())
        self._fixed_scenarios = scenarios

    def forecast(
        self, context: BiddingContext, budget: BudgetView
    ) -> OpponentForecast:
        return OpponentForecast(scenarios=self._fixed_scenarios, source="fixed")


class _RaisingForecaster(OpponentForecaster):
    def __init__(self) -> None:
        super().__init__(SimpleLinearSettings())

    def forecast(
        self, context: BiddingContext, budget: BudgetView
    ) -> OpponentForecast:
        raise RuntimeError("对手预判失败")


def _context_budget(
    model_input: BiddingModelInput,
) -> tuple[BiddingContext, BudgetView]:
    context: BiddingContext = build_context(model_input)
    budget: BudgetView = compute_budget(
        model_input.value_distribution.mean,
        model_input.high_value_item_ids,
        model_input.budget_rule,
    )
    return context, budget
