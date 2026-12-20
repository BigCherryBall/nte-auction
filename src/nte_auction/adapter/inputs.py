"""从同回合完整观测组装两个模型的公开输入（纯函数，无 IO）。

这是 P2 中枢测试使用的确定性装配器；P3 的真实感知适配器可复用它，但仍需
负责三页网格合并、结构完整性与观测质量判断。这里只接受已确认完整的回合快照。
"""

from __future__ import annotations

from collections.abc import Sequence

from nte_auction.domain.observations import RoundObservation
from nte_auction.models.bidding import (
    BiddingModelInput,
    BudgetRule,
    Player,
)
from nte_auction.models.contracts import ROUND_FACTORS, FieldBuff
from nte_auction.models.total_cells import estimate_total_cells, select_last_grid_item
from nte_auction.models.valuation.contracts import (
    UNKNOWN_ITEM_ID,
    EstimationModelInput,
    EstimationModelOutput,
    GridItem,
    InfoObservation,
    TotalCells,
)


class InputAssemblyError(ValueError):
    """同回合观测不足以/不能一致地构造模型输入。"""


def resolve_total_cells(
    grid: Sequence[GridItem],
    infos: Sequence[InfoObservation],
) -> int:
    """总格数：精确 TotalCells 优先，否则用公共末件估算接口。

    多条互相不一致的 TotalCells 是矛盾观测，拒绝静默选一个。
    """
    exact_values: set[int] = set()
    for info in infos:
        if isinstance(info, TotalCells):
            exact_values.add(info.n)
    if len(exact_values) > 1:
        raise InputAssemblyError(
            f"存在多个互相矛盾的 TotalCells 情报：{sorted(exact_values)}"
        )
    if exact_values:
        return next(iter(exact_values))
    return estimate_total_cells(select_last_grid_item(grid))


def build_estimation_input(
    observation: RoundObservation,
) -> EstimationModelInput:
    """从完整回合观测构造 ``EstimationModelInput``；绝不填充猜测值。"""
    if not isinstance(observation, RoundObservation):
        raise InputAssemblyError("observation 必须是 RoundObservation")
    if observation.buff is None:
        raise InputAssemblyError("最终快照缺少场地条件，不能构造估价输入")
    return EstimationModelInput(
        grid=list(observation.grid),
        round=observation.round_no,
        infos=list(observation.infos),
        buff=observation.buff,
        system_estimate=observation.system_estimate,
    )


def build_bidding_input(
    observation: RoundObservation,
    valuation_output: EstimationModelOutput,
    budget_rule: BudgetRule,
    players: Sequence[Player],
    *,
    own_bidding_history: Sequence[int] | None = None,
) -> BiddingModelInput:
    """用同回合快照、估价输出与有效退出状态构造 ``BiddingModelInput``。

    ``budget_rule`` 来自 UI 公共预算；``high_value_item_ids`` 只来自已确认
    身份（``item_id`` 已知）的观测，重复出现按次数保留，不根据轮廓/品质
    猜测身份。

    ``own_bidding_history`` 只在“天黑了”且已有完成回合时由调用方提供**本人
    实际出价金额**；此时 ``Player.bidding_history`` 是天黑了的名次，绝不能再
    当作金额塞进模型。没有真实本人金额来源时直接拒绝，不拿名次冒充出价。
    """
    if not isinstance(observation, RoundObservation):
        raise InputAssemblyError("observation 必须是 RoundObservation")
    if not isinstance(valuation_output, EstimationModelOutput):
        raise InputAssemblyError("valuation_output 必须是 EstimationModelOutput")
    if not isinstance(budget_rule, BudgetRule):
        raise InputAssemblyError("budget_rule 必须是 BudgetRule")
    player_tuple: tuple[Player, ...] = tuple(players)
    if len(player_tuple) != 4:
        raise InputAssemblyError("players 必须恰好 4 人")
    myself: Player | None = None
    for player in player_tuple:
        if not isinstance(player, Player):
            raise InputAssemblyError("players 元素必须是 Player")
        if player.is_myself:
            if myself is not None:
                raise InputAssemblyError("players 必须恰好一名 is_myself=True")
            myself = player
    if myself is None:
        raise InputAssemblyError("players 缺少 is_myself=True 的玩家")
    if observation.buff is None:
        raise InputAssemblyError("最终快照缺少场地条件，不能构造出价输入")

    resolved_own_history: tuple[int, ...]
    if observation.buff is FieldBuff.DARK and observation.round_no > 1:
        if own_bidding_history is None:
            raise InputAssemblyError(
                "天黑了第 2 回合起，Player.bidding_history 是名次，不能当作本人"
                "实际出价；必须提供 own_bidding_history（本人历史实际出价金额）"
            )
        resolved_own_history = tuple(own_bidding_history)
    elif own_bidding_history is not None:
        resolved_own_history = tuple(own_bidding_history)
    else:
        resolved_own_history = myself.bidding_history

    high_value_item_ids: tuple[int, ...] = tuple(
        item.item_id
        for item in observation.grid
        if item.item_id != UNKNOWN_ITEM_ID
    )
    grid_total_estimate: int = resolve_total_cells(
        observation.grid, observation.infos
    )
    try:
        return BiddingModelInput(
            round=observation.round_no,
            factor=ROUND_FACTORS[observation.round_no - 1],
            value_distribution=valuation_output.distribution,
            system_estimate=observation.system_estimate,
            players=player_tuple,
            buff=observation.buff,
            high_value_item_ids=high_value_item_ids,
            budget_rule=budget_rule,
            own_bidding_history=resolved_own_history,
            grid_total_estimate=grid_total_estimate,
            known_value=valuation_output.known_value,
            unknown_expected_value=valuation_output.unknown_expected_value,
            reliability=valuation_output.reliability,
        )
    except ValueError as exc:
        raise InputAssemblyError(f"出价输入不满足公共契约：{exc}") from exc
