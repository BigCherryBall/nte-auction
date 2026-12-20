"""P6 自动拍卖页测试用的纯 domain 夹具（不导入 Qt、不读写磁盘/游戏）。

只构造 ``RunSnapshot`` / ``RunEvent`` 这两个不可变领域对象，供
``tests.test_ui_auto_page`` 调用 ``set_run_feedback`` 时使用。
"""

from __future__ import annotations

from nte_auction.domain.enums import (
    EventKind,
    RoundState,
    RunEndReason,
    RunStatus,
    SessionState,
)
from nte_auction.domain.records import RunEvent, RunSnapshot

DEFAULT_RUN_ID: str = "run-ui-test"


def make_snapshot(
    *,
    run_id: str = DEFAULT_RUN_ID,
    status: RunStatus = RunStatus.RUNNING,
    session_state: SessionState = SessionState.IN_GAME,
    round_state: RoundState | None = RoundState.BIDDING,
    round_no: int = 1,
    game_index: int = 1,
    saved_games: int = 0,
    event_seq: int = 1,
    message: str = "",
    end_reason: RunEndReason = RunEndReason.NONE,
    updated_at: float = 1.0,
) -> RunSnapshot:
    """构造合法的 ``RunSnapshot``（默认：对局中 R1、出价决策阶段、运行中）。"""
    return RunSnapshot(
        run_id=run_id,
        status=status,
        session_state=session_state,
        round_state=round_state,
        round_no=round_no,
        game_index=game_index,
        saved_games=saved_games,
        event_seq=event_seq,
        message=message,
        end_reason=end_reason,
        updated_at=updated_at,
    )


def make_event(
    seq: int,
    message: str,
    *,
    kind: EventKind = EventKind.DECISION,
    run_id: str = DEFAULT_RUN_ID,
    at_seconds: float = 0.0,
    has_at: bool = False,
    session_state: SessionState = SessionState.IN_GAME,
    round_state: RoundState | None = RoundState.BIDDING,
    round_no: int = 1,
) -> RunEvent:
    """构造合法的 ``RunEvent``（默认：对局中 R1 的决策事件）。

    ``at`` 是值类型；缺省时用 ``seq`` 作为时间戳，显式指定时传
    ``at_seconds=...`` 并置 ``has_at=True``（不用可空值类型占位）。
    """
    timestamp: float = at_seconds if has_at else float(seq)
    return RunEvent(
        run_id=run_id,
        seq=seq,
        at=timestamp,
        kind=kind,
        message=message,
        session_state=session_state,
        round_state=round_state,
        round_no=round_no,
    )
