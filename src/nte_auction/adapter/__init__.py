"""感知/记录 → 模型输入与领域观测的适配层。"""

from .inputs import (
    InputAssemblyError,
    build_bidding_input,
    build_estimation_input,
    resolve_total_cells,
)
from .perception import (
    PerceptionAssemblyError,
    bidding_input_from_read,
    estimation_input_from_read,
    page_observation_from_read,
    report_observation_from_read,
    round_observation_from_read,
    settlement_observation_from_hud,
    settlement_observation_from_read,
)

__all__: list[str] = [
    "InputAssemblyError",
    "PerceptionAssemblyError",
    "bidding_input_from_read",
    "build_bidding_input",
    "build_estimation_input",
    "estimation_input_from_read",
    "page_observation_from_read",
    "report_observation_from_read",
    "resolve_total_cells",
    "round_observation_from_read",
    "settlement_observation_from_hud",
    "settlement_observation_from_read",
]
