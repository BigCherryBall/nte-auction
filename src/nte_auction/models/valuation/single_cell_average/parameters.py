"""单格均价模型的规则参数。

阈值为可注入的冻结 dataclass 默认值，后续校准可直接替换参数，
不需要修改图鉴对象池或权重表。
"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.contracts import MAX_ROUND, MIN_ROUND
from nte_auction.models.geometry import GRID_COLS, GRID_ROWS

MAX_D_CELLS: int = GRID_ROWS * GRID_COLS


@dataclass(frozen=True, slots=True)
class SpecialInferenceRule:
    """由情报推断特殊藏品的规则。

    当 ``CellsAvg(cells)`` 的均价严格大于 ``avg_threshold`` 时，
    仓库至少包含一件 ``inferred_item_id``。
    """

    cells: int
    avg_threshold: int
    inferred_item_id: int
    description: str

    def __post_init__(self) -> None:
        if self.cells <= 0:
            raise ValueError(f"非法推断规则 cells：{self.cells}")
        if self.avg_threshold < 0:
            raise ValueError(f"非法推断规则 avg_threshold：{self.avg_threshold}")
        if self.inferred_item_id <= 0:
            raise ValueError(f"非法推断规则 inferred_item_id：{self.inferred_item_id}")
        if not isinstance(self.description, str) or not self.description:
            raise ValueError("推断规则必须有描述")


DEFAULT_INFERENCE_RULES: tuple[SpecialInferenceRule, ...] = (
    SpecialInferenceRule(
        cells=9,
        avg_threshold=260_423,
        inferred_item_id=3,
        description="9 格均价 > 260,423 ⇒ 至少一件夜光杯",
    ),
)


@dataclass(frozen=True, slots=True)
class SingleCellAverageParameters:
    """单格均价模型全部可调规则与先验参数。"""

    # 特殊已知身份剥离阈值
    special_value_threshold: int = 1_000_000
    special_per_cell_threshold: int = 300_000
    explicit_special_item_ids: frozenset[int] = frozenset({1, 138})

    # 情报推断特殊藏品
    inference_rules: tuple[SpecialInferenceRule, ...] = DEFAULT_INFERENCE_RULES

    # 总格数 D 的回合先验与估计范围
    prior_total_cells: float = 110.0
    prior_total_cells_min: int = 60
    prior_total_cells_max: float = 140.0
    # R6 没有单独的先验，沿用 R5 的观测权重。
    round_observation_weights: tuple[float, ...] = (0.30, 0.45, 0.60, 0.75, 0.90, 0.90)

    # 确定性蒙特卡洛近似
    mc_samples: int = 2000
    d_total_cells_std: float = 15.0
    hidden_relative_std: float = 0.35

    def __post_init__(self) -> None:
        if self.special_value_threshold <= 0:
            raise ValueError("special_value_threshold 必须为正")
        if self.special_per_cell_threshold <= 0:
            raise ValueError("special_per_cell_threshold 必须为正")
        for item_id in self.explicit_special_item_ids:
            if item_id <= 0:
                raise ValueError(f"非法显式特殊 item_id：{item_id}")
        if self.prior_total_cells <= 0.0:
            raise ValueError("prior_total_cells 必须为正")
        if not 0 < self.prior_total_cells_min <= self.prior_total_cells_max <= MAX_D_CELLS:
            raise ValueError("总格数先验范围非法")
        if len(self.round_observation_weights) != MAX_ROUND:
            raise ValueError(f"round_observation_weights 必须包含 {MAX_ROUND} 个回合")
        for weight in self.round_observation_weights:
            if not 0.0 <= weight <= 1.0:
                raise ValueError(f"回合观测权重越界：{weight}")
        if self.mc_samples <= 0:
            raise ValueError("mc_samples 必须为正")
        if self.d_total_cells_std < 0.0:
            raise ValueError("d_total_cells_std 不能为负")
        if self.hidden_relative_std < 0.0:
            raise ValueError("hidden_relative_std 不能为负")

    def round_weight(self, round_no: int) -> float:
        if not MIN_ROUND <= round_no <= MAX_ROUND:
            raise ValueError(f"非法 round：{round_no}")
        return self.round_observation_weights[round_no - 1]
