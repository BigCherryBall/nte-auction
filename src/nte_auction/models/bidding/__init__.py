"""出价模型公共层：所有出价模型共用的契约、抽象基类、预算与价值视图工具。

具体出价模型位于各自的子包，例如 ``nte_auction.models.bidding.simple_linear``。
"""

from ..snapshot import ModelParameter, ModelSnapshot, ParameterKind
from .base import BiddingModel
from .budget import BudgetRule, BudgetView, compute_budget, compute_special_adjust
from .contracts import (
    AssistantRole,
    BiddingIntent,
    BiddingModelInput,
    BiddingModelOutput,
    Player,
)
from .value_view import ValueView

__all__: list[str] = [
    "AssistantRole",
    "BiddingIntent",
    "BiddingModel",
    "BiddingModelInput",
    "BiddingModelOutput",
    "BudgetRule",
    "BudgetView",
    "ModelParameter",
    "ModelSnapshot",
    "ParameterKind",
    "Player",
    "ValueView",
    "compute_budget",
    "compute_special_adjust",
]
