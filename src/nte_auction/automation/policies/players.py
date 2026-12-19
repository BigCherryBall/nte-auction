"""玩家退出状态纯合并：已出价 0 与举报等级 0 两条判据取 OR。"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace

from nte_auction.domain.observations import ReportObservation
from nte_auction.models.bidding import Player


def effective_players(
    players: Sequence[Player],
    round_no: int,
    report: ReportObservation | None = None,
    known_exited_player_indices: Collection[int] = (),
) -> tuple[Player, ...]:
    """生成供出价模型使用的退出状态。

    判据一：已完成回合中任一出价为 0（天黑了时历史是名次，0 同样表示退出）。
    判据二：启用举报检查且读到某路人等级为 0。两条满足任一即为已退出；
    两者都不满足即未退出。举报等级只用于“路人”（非自己）。
    ``known_exited_player_indices`` 是中枢按局保存的“此前已判退出”集合：
    一经判退出，本局后续回合继续视为已退出，不因下一次快照缺证据而复活。
    """
    if (
        not isinstance(round_no, int)
        or isinstance(round_no, bool)
        or not 1 <= round_no <= 6
    ):
        raise ValueError(f"非法 round_no：{round_no!r}")
    if report is not None and not isinstance(report, ReportObservation):
        raise ValueError("report 必须是 ReportObservation 或 None")
    for index in known_exited_player_indices:
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or not 0 <= index < len(players)
        ):
            raise ValueError(f"非法 known_exited_player_indices：{index!r}")
    known_exited: set[int] = set(known_exited_player_indices)
    completed: int = round_no - 1
    report_zero: set[int] = set()
    if report is not None:
        for level in report.levels:
            if level.level == 0:
                report_zero.add(level.player_index)
    result: list[Player] = []
    for index, player in enumerate(players):
        exited_by_history: bool = any(
            player.bidding_history[round_index] == 0
            for round_index in range(completed)
        )
        exited_by_report: bool = (not player.is_myself) and index in report_zero
        exited: bool = (
            player.has_exited
            or exited_by_history
            or exited_by_report
            or index in known_exited
        )
        result.append(
            replace(player, has_exited=True) if exited else player
        )
    return tuple(result)


def newly_exited_player_indices(
    before: Sequence[Player],
    after: Sequence[Player],
) -> tuple[int, ...]:
    """返回因本轮举报检查而从“未退出”变为“已退出”的玩家索引。"""
    if len(before) != len(after):
        raise ValueError("before/after 玩家数量不一致")
    changed: list[int] = []
    for index, (old_player, new_player) in enumerate(zip(before, after, strict=True)):
        if not old_player.has_exited and new_player.has_exited:
            changed.append(index)
    return tuple(changed)
