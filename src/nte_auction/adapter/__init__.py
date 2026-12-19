"""感知/记录 → 模型输入的适配层。

当前实现纯函数装配器 ``adapter.inputs``：从已确认完整的回合观测构造
``EstimationModelInput`` / ``BiddingModelInput``。真实感知的翻页合并、
覆盖检查与质量判断属于 P3。
"""

from .inputs import (
    InputAssemblyError,
    build_bidding_input,
    build_estimation_input,
    resolve_total_cells,
)

__all__: list[str] = [
    "InputAssemblyError",
    "build_bidding_input",
    "build_estimation_input",
    "resolve_total_cells",
]
