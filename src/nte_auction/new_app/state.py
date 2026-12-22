"""新神经中枢的会话/回合两级显式状态机（借鉴旧迁移表后独立放入 new_app）。"""

from __future__ import annotations

from nte_auction.domain.enums import RoundState, SessionState


class StateTransitionError(ValueError):
    """状态机收到不允许的迁移。"""


_SESSION_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.BOOT: frozenset(
        {
            SessionState.PREFLIGHT,
            SessionState.BLOCKED,
            SessionState.STOPPED,
            SessionState.FAILED,
        }
    ),
    SessionState.PREFLIGHT: frozenset(
        {
            SessionState.ENSURE_AUCTION_HOME,
            SessionState.STOPPED,
            SessionState.FAILED,
        }
    ),
    SessionState.ENSURE_AUCTION_HOME: frozenset(
        {
            SessionState.PREPARE_SETUP,
            SessionState.STOPPED,
            SessionState.FAILED,
        }
    ),
    SessionState.PREPARE_SETUP: frozenset(
        {
            SessionState.START_GAME,
            SessionState.STOPPED,
            SessionState.FAILED,
        }
    ),
    SessionState.START_GAME: frozenset(
        {
            SessionState.IN_GAME,
            SessionState.STOPPED,
            SessionState.FAILED,
        }
    ),
    SessionState.IN_GAME: frozenset(
        {
            SessionState.SETTLEMENT,
            SessionState.PERSIST_GAME,
            SessionState.STOPPED,
            SessionState.FAILED,
        }
    ),
    SessionState.SETTLEMENT: frozenset(
        {SessionState.PERSIST_GAME, SessionState.FAILED}
    ),
    SessionState.PERSIST_GAME: frozenset(
        {SessionState.RETURN_HOME, SessionState.FAILED}
    ),
    SessionState.RETURN_HOME: frozenset(
        {
            SessionState.PREFLIGHT,
            SessionState.COMPLETED,
            SessionState.STOPPED,
            SessionState.FAILED,
        }
    ),
    SessionState.STOPPED: frozenset(),
    SessionState.BLOCKED: frozenset(),
    SessionState.FAILED: frozenset(),
    SessionState.COMPLETED: frozenset(),
}


_ROUND_TRANSITIONS: dict[RoundState, frozenset[RoundState]] = {
    RoundState.ROUND_SYNC: frozenset({RoundState.INSTRUMENT_DECIDE}),
    RoundState.INSTRUMENT_DECIDE: frozenset(
        {RoundState.INSTRUMENT_APPLY, RoundState.COLLECT_FINAL}
    ),
    RoundState.INSTRUMENT_APPLY: frozenset({RoundState.COLLECT_FINAL}),
    RoundState.COLLECT_FINAL: frozenset({RoundState.VALUATION}),
    RoundState.VALUATION: frozenset(
        {RoundState.REPORT_CHECK, RoundState.BIDDING}
    ),
    RoundState.REPORT_CHECK: frozenset({RoundState.BIDDING}),
    RoundState.BIDDING: frozenset({RoundState.EXIT_GATE}),
    RoundState.EXIT_GATE: frozenset(
        {RoundState.EXIT_APPLY, RoundState.BID_PLAN}
    ),
    RoundState.EXIT_APPLY: frozenset(),
    RoundState.BID_PLAN: frozenset({RoundState.ENTER_AMOUNT}),
    RoundState.ENTER_AMOUNT: frozenset({RoundState.VERIFY_AMOUNT}),
    RoundState.VERIFY_AMOUNT: frozenset(
        {RoundState.ENTER_AMOUNT, RoundState.SUBMIT_BID}
    ),
    RoundState.SUBMIT_BID: frozenset({RoundState.WAIT_RESULT}),
    RoundState.WAIT_RESULT: frozenset({RoundState.ROUND_SYNC}),
}


class SessionStateMachine:
    """会话级状态机：只允许迁移表内的边；终态没有出边。"""

    _state: SessionState

    def __init__(self) -> None:
        self._state = SessionState.BOOT

    @property
    def state(self) -> SessionState:
        return self._state

    def transition(self, target: SessionState) -> None:
        if not isinstance(target, SessionState):
            raise StateTransitionError(f"非法会话状态：{target!r}")
        allowed: frozenset[SessionState] = _SESSION_TRANSITIONS[self._state]
        if target not in allowed:
            raise StateTransitionError(
                f"不支持的会话状态迁移：{self._state.value} → {target.value}"
            )
        self._state = target

    def allowed_targets(self) -> frozenset[SessionState]:
        return _SESSION_TRANSITIONS[self._state]


class RoundStateMachine:
    """回合级状态机：从 ROUND_SYNC 开始，显式迁移表拒绝未知转换。"""

    _state: RoundState

    def __init__(self) -> None:
        self._state = RoundState.ROUND_SYNC

    @property
    def state(self) -> RoundState:
        return self._state

    def transition(self, target: RoundState) -> None:
        if not isinstance(target, RoundState):
            raise StateTransitionError(f"非法回合状态：{target!r}")
        allowed: frozenset[RoundState] = _ROUND_TRANSITIONS[self._state]
        if target not in allowed:
            raise StateTransitionError(
                f"不支持的回合状态迁移：{self._state.value} → {target.value}"
            )
        self._state = target

    def allowed_targets(self) -> frozenset[RoundState]:
        return _ROUND_TRANSITIONS[self._state]


__all__: list[str] = [
    "RoundStateMachine",
    "SessionStateMachine",
    "StateTransitionError",
]
