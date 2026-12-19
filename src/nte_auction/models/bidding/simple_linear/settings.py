"""simple_linear 出价模型的只读设置与默认参数。

出价模型不提供 ``config_apply`` / ``config_list``。通用预算规则使用共享的
``BudgetRule``；退出阈值、暗牌比例和对手预判先验等本模型专属参数通过构造时的
``SimpleLinearSettings`` 注入；构造后只读，同一输入输出确定。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from nte_auction.models.contracts import MAX_ROUND

from ..budget import BudgetRule


@dataclass(frozen=True, slots=True)
class SimpleLinearSettings:
    """simple_linear 模型全部可调参数（构造后只读）。"""

    # 通用预算修正（所有出价模型共用；见 bidding/budget.py 的 BudgetRule）
    budget_rule: BudgetRule = field(default_factory=BudgetRule)

    # 退出建议阈值（仅正常局、有其他玩家历史出价时生效）
    exit_small_grid_max: int = 100
    exit_low_mean_max: int = 800_000
    exit_street_premium: int = 500_000
    exit_unknown_ratio: float = 0.10

    # 天黑了：R1~R6 固定出价比例（整数百分比；R6 沿用 R5 = 100%）
    dark_bid_percentages: tuple[int, ...] = (55, 65, 80, 95, 100, 100)

    # R1 对手最高价 H 的三档开局先验（锚定修正后仓库价的比例）
    opening_h_ratios: tuple[float, float, float] = (0.20, 0.30, 0.45)
    opening_h_probabilities: tuple[float, float, float] = (0.30, 0.45, 0.25)

    # R>1 每位对手 H 的三档场景概率（低 / 中 / 高）
    opponent_scenario_probabilities: tuple[float, float, float] = (0.30, 0.45, 0.25)
    # 只有一次历史出价时的默认加价幅度（占最近出价的比例）
    first_raise_ratio: float = 0.05
    # 高场景在中场景之上至少再抬高的幅度（占最近出价的比例）
    high_extra_raise_ratio: float = 0.12
    # 对最近相邻回合正差值的趋势外推权重
    trend_weight: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.budget_rule, BudgetRule):
            raise ValueError("budget_rule 必须是 BudgetRule")

        _ensure_non_negative_int("exit_small_grid_max", self.exit_small_grid_max)
        _ensure_non_negative_int("exit_low_mean_max", self.exit_low_mean_max)
        _ensure_non_negative_int("exit_street_premium", self.exit_street_premium)
        _ensure_finite_float("exit_unknown_ratio", self.exit_unknown_ratio)
        if not 0.0 <= self.exit_unknown_ratio <= 1.0:
            raise ValueError("exit_unknown_ratio 必须在 [0, 1]")

        if len(self.dark_bid_percentages) != MAX_ROUND:
            raise ValueError(f"dark_bid_percentages 必须包含 {MAX_ROUND} 个回合")
        for percentage in self.dark_bid_percentages:
            _ensure_int("dark_bid_percentages 元素", percentage)
            if not 1 <= percentage <= 100:
                raise ValueError(f"dark_bid_percentages 元素必须在 [1, 100]：{percentage}")

        _ensure_probability_triple(
            "opening_h_probabilities", self.opening_h_probabilities
        )
        _ensure_probability_triple(
            "opponent_scenario_probabilities", self.opponent_scenario_probabilities
        )

        if len(self.opening_h_ratios) != 3:
            raise ValueError("opening_h_ratios 必须包含 3 个档位")
        previous: float = 0.0
        for ratio in self.opening_h_ratios:
            _ensure_finite_float("opening_h_ratios 元素", ratio)
            if ratio < 0.0:
                raise ValueError(f"opening_h_ratios 元素不能为负：{ratio}")
            if ratio < previous:
                raise ValueError("opening_h_ratios 必须按低到高非递减")
            previous = ratio

        _ensure_non_negative_float("first_raise_ratio", self.first_raise_ratio)
        _ensure_non_negative_float("high_extra_raise_ratio", self.high_extra_raise_ratio)
        _ensure_non_negative_float("trend_weight", self.trend_weight)


def _ensure_finite_float(name: str, value: float) -> None:
    if not isinstance(value, float) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限 float：{value!r}")


def _ensure_non_negative_float(name: str, value: float) -> None:
    _ensure_finite_float(name, value)
    if value < 0.0:
        raise ValueError(f"{name} 不能为负：{value!r}")


def _ensure_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是 int：{value!r}")


def _ensure_non_negative_int(name: str, value: int) -> None:
    _ensure_int(name, value)
    if value < 0:
        raise ValueError(f"{name} 不能为负：{value!r}")


def _ensure_probability_triple(
    name: str, values: tuple[float, float, float]
) -> None:
    if not isinstance(values, tuple) or len(values) != 3:
        raise ValueError(f"{name} 必须是长度为 3 的 tuple")
    total: float = 0.0
    for value in values:
        _ensure_finite_float(f"{name} 元素", value)
        if not 0.0 < value <= 1.0:
            raise ValueError(f"{name} 元素必须在 (0, 1]：{value}")
        total += value
    if abs(total - 1.0) > 1e-9:
        raise ValueError(f"{name} 概率之和必须为 1：{total}")
