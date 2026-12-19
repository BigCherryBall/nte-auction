"""输入回执、动作记录与持久化安全动作账本的值对象。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from .enums import (
    ActionKind,
    ActionLedgerStatus,
    DispatchStatus,
    InstrumentId,
)


@dataclass(frozen=True, slots=True)
class InputReceipt:
    """手对一次固定动作的回执。

    ``SENT`` 只表示输入已经送出，不代表游戏接受或效果已确认；效果必须由中枢
    用新的眼睛观测确认。``NOT_SENT`` 表示明确没有发送（可安全放弃或重试）；
    ``UNCERTAIN`` 表示无法确认是否送出，按“可能已经生效”处理。
    """

    attempt_id: str
    action: ActionKind
    target: str
    round_no: int
    dispatch_status: DispatchStatus
    sent_at: float = 0.0
    error: str | None = None

    def __post_init__(self) -> None:
        _ensure_nonempty_str("InputReceipt.attempt_id", self.attempt_id)
        _ensure_action_kind(self.action)
        _ensure_nonempty_str("InputReceipt.target", self.target)
        _ensure_round_number("InputReceipt.round_no", self.round_no)
        if not isinstance(self.dispatch_status, DispatchStatus):
            raise ValueError(f"非法 dispatch_status：{self.dispatch_status!r}")
        _ensure_non_negative_finite_float("InputReceipt.sent_at", self.sent_at)
        if self.error is not None and not isinstance(self.error, str):
            raise ValueError(f"InputReceipt.error 必须是 str 或 None：{self.error!r}")
        if self.dispatch_status is DispatchStatus.NOT_SENT and self.sent_at > 0.0:
            raise ValueError("NOT_SENT 回执的 sent_at 必须为 0")


@dataclass(frozen=True, slots=True)
class ActionRecord:
    """一次动作的完整运行记录（意图、手回执与眼睛确认结果）。"""

    receipt: InputReceipt
    ledger_status: ActionLedgerStatus | None = None
    effect_confirmed: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.receipt, InputReceipt):
            raise ValueError("ActionRecord.receipt 必须是 InputReceipt")
        if self.ledger_status is not None and not isinstance(
            self.ledger_status, ActionLedgerStatus
        ):
            raise ValueError(
                f"非法 ActionRecord.ledger_status：{self.ledger_status!r}"
            )
        if not isinstance(self.effect_confirmed, bool):
            raise ValueError("ActionRecord.effect_confirmed 必须是 bool")


@dataclass(frozen=True, slots=True)
class ActionLedgerEntry:
    """一条持久化的动作意图/状态；只用于运行安全，不属于对局历史库。"""

    attempt_id: str
    run_id: str
    game_id: str
    round_no: int
    kind: ActionKind
    target: str
    status: ActionLedgerStatus
    amount: int = 0
    original_amount: int = 0
    instrument_id: InstrumentId | None = None
    sent_at: float = 0.0
    updated_at: float = 0.0
    detail: str | None = None

    def __post_init__(self) -> None:
        _ensure_nonempty_str("ActionLedgerEntry.attempt_id", self.attempt_id)
        _ensure_nonempty_str("ActionLedgerEntry.run_id", self.run_id)
        _ensure_nonempty_str("ActionLedgerEntry.game_id", self.game_id)
        _ensure_round_number("ActionLedgerEntry.round_no", self.round_no)
        _ensure_action_kind(self.kind)
        _ensure_nonempty_str("ActionLedgerEntry.target", self.target)
        if not isinstance(self.status, ActionLedgerStatus):
            raise ValueError(f"非法 ActionLedgerEntry.status：{self.status!r}")
        _ensure_non_negative_int("ActionLedgerEntry.amount", self.amount)
        _ensure_non_negative_int(
            "ActionLedgerEntry.original_amount", self.original_amount
        )
        if self.instrument_id is not None and not isinstance(
            self.instrument_id, InstrumentId
        ):
            raise ValueError(
                f"非法 ActionLedgerEntry.instrument_id：{self.instrument_id!r}"
            )
        _ensure_non_negative_finite_float("ActionLedgerEntry.sent_at", self.sent_at)
        _ensure_non_negative_finite_float(
            "ActionLedgerEntry.updated_at", self.updated_at
        )
        if self.detail is not None and not isinstance(self.detail, str):
            raise ValueError("ActionLedgerEntry.detail 必须是 str 或 None")
        if self.kind is ActionKind.USE_INSTRUMENT:
            if self.instrument_id is None:
                raise ValueError("USE_INSTRUMENT 账本项必须带 instrument_id")
        elif self.instrument_id is not None:
            raise ValueError("只有 USE_INSTRUMENT 账本项可以带 instrument_id")
        if self.kind is ActionKind.SUBMIT_BID:
            if self.amount < 1 or self.original_amount < 1:
                raise ValueError("SUBMIT_BID 账本项必须带正数 amount/original_amount")
        elif self.amount != 0 or self.original_amount != 0:
            raise ValueError("只有 SUBMIT_BID 账本项可以带 amount/original_amount")


@dataclass(frozen=True, slots=True)
class ActiveGameMarker:
    """当前未正常结束的对局标记；进程重启后仍可据此提示/阻断。"""

    run_id: str
    game_id: str
    game_index: int
    round_no: int
    started_at: datetime

    def __post_init__(self) -> None:
        _ensure_nonempty_str("ActiveGameMarker.run_id", self.run_id)
        _ensure_nonempty_str("ActiveGameMarker.game_id", self.game_id)
        _ensure_positive_int("ActiveGameMarker.game_index", self.game_index)
        _ensure_round_number("ActiveGameMarker.round_no", self.round_no)
        if not isinstance(self.started_at, datetime):
            raise ValueError("ActiveGameMarker.started_at 必须是 datetime")


def _ensure_nonempty_str(name: str, value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须是非空 str：{value!r}")


def _ensure_action_kind(value: ActionKind) -> None:
    if not isinstance(value, ActionKind):
        raise ValueError(f"非法 ActionKind：{value!r}")


def _ensure_round_number(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 6:
        raise ValueError(f"{name} 必须是 0..6 的 int（0 表示局外/未知）：{value!r}")


def _ensure_non_negative_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} 必须是非负 int：{value!r}")


def _ensure_positive_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} 必须是正整数：{value!r}")


def _ensure_non_negative_finite_float(name: str, value: float) -> None:
    if (
        not isinstance(value, float)
        or not math.isfinite(value)
        or value < 0.0
    ):
        raise ValueError(f"{name} 必须是非负有限 float：{value!r}")
