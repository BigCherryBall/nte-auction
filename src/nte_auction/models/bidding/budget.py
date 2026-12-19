"""通用预算规则、预算视图与修正后仓库价 / 出价上限（所有出价模型可复用）。"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class BudgetRule:
    """通用预算修正规则（只读）。

    ``budget_ratio`` 为比例（如 0.2 表示 +20%）；``budget_offset`` 为绝对值；
    ``special_item_budget_adjustments`` 按 ``item_id`` 配置，缺失视为 0。
    """

    budget_ratio: float = 0.0
    budget_offset: int = 0
    special_item_budget_adjustments: Mapping[int, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _ensure_finite_float("budget_ratio", self.budget_ratio)
        _ensure_int("budget_offset", self.budget_offset)

        adjustments: Mapping[int, int] = self.special_item_budget_adjustments
        if not isinstance(adjustments, Mapping):
            raise ValueError("special_item_budget_adjustments 必须是 Mapping[int, int]")
        normalized: dict[int, int] = {}
        for item_id, adjustment in adjustments.items():
            _ensure_positive_int("special_item_budget_adjustments 的 item_id", item_id)
            _ensure_int("special_item_budget_adjustments 的修正值", adjustment)
            normalized[item_id] = adjustment
        object.__setattr__(
            self,
            "special_item_budget_adjustments",
            MappingProxyType(normalized),
        )


@dataclass(frozen=True, slots=True)
class BudgetView:
    """预算与出价硬上限（``bid_cap == adjusted_warehouse_value``）。"""

    mean: int
    budget_ratio: float
    budget_offset: int
    special_adjust: int
    adjusted_warehouse_value: int

    @property
    def bid_cap(self) -> int:
        return self.adjusted_warehouse_value


def compute_special_adjust(
    high_value_item_ids: tuple[int, ...],
    adjustments: Mapping[int, int],
) -> int:
    """按 ``high_value_item_ids`` 逐项累加修正；重复出现重复计算。"""
    total: int = 0
    for item_id in high_value_item_ids:
        total += adjustments.get(item_id, 0)
    return total


def compute_budget(
    mean: int,
    high_value_item_ids: tuple[int, ...],
    rule: BudgetRule,
) -> BudgetView:
    """按公式计算修正后仓库价/出价上限，向下取整并至少为 1。

    ``adjusted_warehouse_value = max(1, floor(mean + mean × budget_ratio
    + budget_offset + special_adjust))``，同时作为 ``bid_cap`` 与期望利润中的仓库价。
    """
    special_adjust: int = compute_special_adjust(
        high_value_item_ids, rule.special_item_budget_adjustments
    )
    mean_decimal: Decimal = Decimal(mean)
    ratio_decimal: Decimal = Decimal(str(rule.budget_ratio))
    raw: Decimal = (
        mean_decimal
        + mean_decimal * ratio_decimal
        + Decimal(rule.budget_offset)
        + Decimal(special_adjust)
    )
    floored: int = int(raw.to_integral_value(rounding=ROUND_FLOOR))
    adjusted: int = max(1, floored)
    return BudgetView(
        mean=mean,
        budget_ratio=rule.budget_ratio,
        budget_offset=rule.budget_offset,
        special_adjust=special_adjust,
        adjusted_warehouse_value=adjusted,
    )


def _ensure_finite_float(name: str, value: float) -> None:
    if not isinstance(value, float) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限 float：{value!r}")


def _ensure_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是 int：{value!r}")


def _ensure_positive_int(name: str, value: int) -> None:
    _ensure_int(name, value)
    if value <= 0:
        raise ValueError(f"{name} 必须为正：{value!r}")
