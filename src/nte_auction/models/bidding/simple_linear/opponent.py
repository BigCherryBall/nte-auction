"""正常局对手最高价 H 的离散场景预判（可替换组件）。

第一版基线（确定性、无随机、不使用角色/仪器/名次）：
- R1（或无任何可用对手历史）：按本机修正后仓库价的三档比例先验构造；
- R>1：对每位未退出对手，用最近有效出价与最近相邻回合的正差值外推其当前出价，
  每人给出低/中/高三档；再按独立组合取最大值聚合为 ``H = max(其他玩家出价)`` 的分布。

所有概率与比较使用 Decimal，结果按 h 从小到大排列。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from ..budget import BudgetView
from ..contracts import Player
from .context import BiddingContext
from .settings import SimpleLinearSettings

SOURCE_OPENING_R1: str = "opening_r1"
SOURCE_OPENING_NO_HISTORY: str = "opening_no_history"
SOURCE_HISTORY: str = "history"


@dataclass(frozen=True, slots=True)
class BidScenario:
    """H 的一个离散场景：最高价 h 与概率（Decimal）。"""

    h: int
    probability: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.h, int) or isinstance(self.h, bool) or self.h < 0:
            raise ValueError(f"BidScenario.h 必须是非负 int：{self.h!r}")
        if not isinstance(self.probability, Decimal):
            raise ValueError("BidScenario.probability 必须是 Decimal")
        if not Decimal(0) < self.probability <= Decimal(1):
            raise ValueError(f"BidScenario.probability 必须在 (0, 1]：{self.probability}")


@dataclass(frozen=True, slots=True)
class OpponentForecast:
    """H 场景分布与来源标记（用于 trace）。"""

    scenarios: tuple[BidScenario, ...]
    source: str


class OpponentForecaster:
    """第一版 H 场景预判器。"""

    _settings: SimpleLinearSettings

    def __init__(self, settings: SimpleLinearSettings) -> None:
        self._settings = settings

    def forecast(
        self,
        context: BiddingContext,
        budget: BudgetView,
    ) -> OpponentForecast:
        if context.is_dark:
            raise ValueError("天黑了不做对手 H 预判")
        if context.round_no <= 1:
            return self._opening_forecast(budget.adjusted_warehouse_value, SOURCE_OPENING_R1)

        per_opponent: list[tuple[BidScenario, ...]] = []
        for player in context.players:
            if player.is_myself or player.has_exited:
                continue
            bids: tuple[int, ...] = _completed_positive_bids(player, context.round_no)
            if not bids:
                continue
            per_opponent.append(self._opponent_scenarios(bids))
        if not per_opponent:
            return self._opening_forecast(
                budget.adjusted_warehouse_value, SOURCE_OPENING_NO_HISTORY
            )
        scenarios: tuple[BidScenario, ...] = _aggregate_max(per_opponent)
        return OpponentForecast(scenarios=scenarios, source=SOURCE_HISTORY)

    def _opening_forecast(self, anchor: int, source: str) -> OpponentForecast:
        probabilities: tuple[Decimal, Decimal, Decimal] = _decimal_probabilities(
            self._settings.opening_h_probabilities
        )
        raw: list[tuple[int, Decimal]] = []
        for ratio, probability in zip(self._settings.opening_h_ratios, probabilities):
            ratio_decimal: Decimal = Decimal(str(ratio))
            h: int = int(
                (Decimal(anchor) * ratio_decimal).to_integral_value(rounding=ROUND_FLOOR)
            )
            raw.append((max(0, h), probability))
        return OpponentForecast(scenarios=_merge_scenarios(raw), source=source)

    def _opponent_scenarios(self, bids: tuple[int, ...]) -> tuple[BidScenario, ...]:
        latest: int = bids[-1]
        latest_decimal: Decimal = Decimal(latest)
        probabilities: tuple[Decimal, Decimal, Decimal] = _decimal_probabilities(
            self._settings.opponent_scenario_probabilities
        )
        expected_increment: Decimal
        if len(bids) >= 2:
            delta: int = latest - bids[-2]
            positive_delta: Decimal = Decimal(max(0, delta))
            expected_increment = positive_delta * Decimal(str(self._settings.trend_weight))
        else:
            expected_increment = latest_decimal * Decimal(
                str(self._settings.first_raise_ratio)
            )

        mid_decimal: Decimal = latest_decimal + expected_increment
        extra_increment: Decimal = max(
            expected_increment,
            latest_decimal * Decimal(str(self._settings.high_extra_raise_ratio)),
        )
        high_decimal: Decimal = mid_decimal + extra_increment
        mid: int = int(mid_decimal.to_integral_value(rounding=ROUND_FLOOR))
        high: int = int(high_decimal.to_integral_value(rounding=ROUND_FLOOR))
        raw: list[tuple[int, Decimal]] = [
            (latest, probabilities[0]),
            (max(latest, mid), probabilities[1]),
            (max(latest, mid, high), probabilities[2]),
        ]
        return _merge_scenarios(raw)


def _completed_positive_bids(player: Player, round_no: int) -> tuple[int, ...]:
    bids: list[int] = []
    for index in range(round_no - 1):
        value: int = player.bidding_history[index]
        if value > 0:
            bids.append(value)
    return tuple(bids)


def _decimal_probabilities(
    values: tuple[float, float, float],
) -> tuple[Decimal, Decimal, Decimal]:
    raw: tuple[Decimal, Decimal, Decimal] = (
        Decimal(str(values[0])),
        Decimal(str(values[1])),
        Decimal(str(values[2])),
    )
    total: Decimal = raw[0] + raw[1] + raw[2]
    if total <= 0:
        raise ValueError("场景概率之和必须为正")
    return (raw[0] / total, raw[1] / total, raw[2] / total)


def _merge_scenarios(raw: list[tuple[int, Decimal]]) -> tuple[BidScenario, ...]:
    merged: dict[int, Decimal] = {}
    for h, probability in raw:
        merged[h] = merged.get(h, Decimal(0)) + probability
    scenarios: list[BidScenario] = []
    for h in sorted(merged):
        probability: Decimal = merged[h]
        if probability > 0:
            scenarios.append(BidScenario(h=h, probability=probability))
    return tuple(scenarios)


def _aggregate_max(
    per_opponent: list[tuple[BidScenario, ...]],
) -> tuple[BidScenario, ...]:
    """独立组合每位对手的三档场景，聚合 H = max(各对手出价)。"""
    distribution: dict[int, Decimal] = {0: Decimal(1)}
    for scenarios in per_opponent:
        next_distribution: dict[int, Decimal] = {}
        for current_h, current_probability in distribution.items():
            for scenario in scenarios:
                new_h: int = max(current_h, scenario.h)
                contribution: Decimal = current_probability * scenario.probability
                next_distribution[new_h] = (
                    next_distribution.get(new_h, Decimal(0)) + contribution
                )
        distribution = next_distribution
    raw: list[tuple[int, Decimal]] = list(distribution.items())
    return _merge_scenarios(raw)
