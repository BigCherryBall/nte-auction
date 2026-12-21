"""P7 实机会话共享上下文：把已发送动作的真实回执传给真实眼睛。

P3/P4 已确认：回合画面无法可靠分离“本回合刚用了哪件仪器”。P7 采用显式的
动作回执证据：只有 ``use_instrument`` 返回 ``SENT`` 时，才把该仪器记入本回合
上下文，``GameEye.read_round`` 再把它作为 ``RoundObservation.used_instrument_this_round``
传给适配器。它不代表屏幕证明效果，也不把 ``UNCERTAIN`` 升级为已确认；未发送
或发送不确定时保持 ``None``，由中枢按原有失败/未决语义处理。

本模块不依赖 Qt，不含 OCR/输入实现；真实手由 :class:`ContextHand` 包装后交给
``AutomationEngine``。所有方法线程安全，因为引擎与眼睛分别可能从同一运行线程
调用，测试也可能跨线程读取。
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import DispatchStatus, InstrumentId

_ATTEMPT_ROUND_RE: re.Pattern[str] = re.compile(r"-r([0-6])-a\d+-")


@dataclass(frozen=True, slots=True)
class UsedInstrumentEvidence:
    """某一回合已由手成功发出的道具使用证据。"""

    round_no: int
    instrument_id: InstrumentId
    attempt_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.round_no, int) or isinstance(self.round_no, bool):
            raise ValueError("round_no 必须是 int")
        if not 0 <= self.round_no <= 6:
            raise ValueError("round_no 必须在 0..6")
        if not isinstance(self.instrument_id, InstrumentId):
            raise ValueError("instrument_id 必须是 InstrumentId")
        if not isinstance(self.attempt_id, str) or not self.attempt_id:
            raise ValueError("attempt_id 必须是非空 str")


class LiveRoundContext:
    """一次实机运行内，手回执 → 眼睛读数的线程安全上下文。"""

    _lock: threading.Lock
    _used: dict[int, UsedInstrumentEvidence]
    _instrument_group: object | None

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._used = {}

    def note_instrument_sent(
        self,
        round_no: int,
        instrument_id: InstrumentId,
        attempt_id: str,
    ) -> None:
        """登记一次 ``SENT`` 的道具使用；同一回合重复登记只允许相同仪器。"""
        evidence = UsedInstrumentEvidence(
            round_no=round_no,
            instrument_id=instrument_id,
            attempt_id=attempt_id,
        )
        with self._lock:
            existing: UsedInstrumentEvidence | None = self._used.get(round_no)
            if existing is not None and existing.instrument_id is not instrument_id:
                raise RuntimeError(
                    f"第 {round_no} 回合已有道具证据 {existing.instrument_id.value}，"
                    f"拒绝覆盖为 {instrument_id.value}"
                )
            self._used[round_no] = evidence

    def used_instrument_for(self, round_no: int) -> InstrumentId | None:
        """取本回合已确认发送的道具；无证据返回 None。"""
        with self._lock:
            evidence: UsedInstrumentEvidence | None = self._used.get(round_no)
        return None if evidence is None else evidence.instrument_id

    def evidence_for(self, round_no: int) -> UsedInstrumentEvidence | None:
        """取完整证据（供诊断/测试）；无证据返回 None。"""
        with self._lock:
            return self._used.get(round_no)

    def clear(self) -> None:
        """清空上下文（仅诊断/测试使用；正常一次运行不重用）。"""
        with self._lock:
            self._used.clear()


def _round_from_attempt_id(attempt_id: str) -> int | None:
    """从引擎 attempt_id 解析回合一；格式不符返回 None。"""
    if not isinstance(attempt_id, str):
        return None
    found: list[str] = _ATTEMPT_ROUND_RE.findall(attempt_id)
    if not found:
        return None
    return int(found[-1])


class ContextHand:
    """``HandPort`` 转发包装：仅在道具动作 ``SENT`` 时写入共享上下文。

    - 其余动作与回执原样转发，不改变中枢/手的语义；
    - 手抛异常或回执为 ``UNCERTAIN``/``NOT_SENT`` 时不登记道具证据；
    - 不吞异常、不重试、不自行判断页面；真实 ``GameHand`` 仍是唯一输入出口。
    """

    _hand: object
    _context: LiveRoundContext

    def __init__(self, hand: object, context: LiveRoundContext) -> None:
        if not isinstance(context, LiveRoundContext):
            raise TypeError("context 必须是 LiveRoundContext")
        if hand is None:
            raise TypeError("hand 不能为 None")
        self._hand = hand
        self._context = context

    @property
    def context(self) -> LiveRoundContext:
        return self._context

    def use_instrument(
        self, attempt_id: str, instrument_id: InstrumentId
    ) -> InputReceipt:
        receipt: InputReceipt = self._hand.use_instrument(  # type: ignore[attr-defined]
            attempt_id, instrument_id
        )
        if (
            isinstance(receipt, InputReceipt)
            and receipt.dispatch_status is DispatchStatus.SENT
        ):
            round_no: int | None = _round_from_attempt_id(attempt_id)
            if round_no is not None:
                self._context.note_instrument_sent(
                    round_no, instrument_id, attempt_id
                )
        return receipt

    # 以下方法逐一显式转发，避免把内部 `_hand` 暴露给引擎；实际实现由 GameHand 提供。
    def open_auction_home(self, attempt_id: str) -> InputReceipt:
        return self._hand.open_auction_home(attempt_id)  # type: ignore[attr-defined]

    def select_venue(self, attempt_id: str, venue: object) -> InputReceipt:
        return self._hand.select_venue(attempt_id, venue)  # type: ignore[attr-defined]

    def select_instrument_group(
        self, attempt_id: str, group: object
    ) -> InputReceipt:
        return self._hand.select_instrument_group(  # type: ignore[attr-defined]
            attempt_id, group
        )

    def refill_instruments(
        self, attempt_id: str, instrument_ids: tuple[InstrumentId, ...]
    ) -> InputReceipt:
        return self._hand.refill_instruments(  # type: ignore[attr-defined]
            attempt_id, instrument_ids
        )

    def start_game(self, attempt_id: str) -> InputReceipt:
        return self._hand.start_game(attempt_id)  # type: ignore[attr-defined]

    def open_report(self, attempt_id: str) -> InputReceipt:
        return self._hand.open_report(attempt_id)  # type: ignore[attr-defined]

    def close_report(self, attempt_id: str) -> InputReceipt:
        return self._hand.close_report(attempt_id)  # type: ignore[attr-defined]

    def open_exit_confirm(self, attempt_id: str) -> InputReceipt:
        return self._hand.open_exit_confirm(attempt_id)  # type: ignore[attr-defined]

    def confirm_exit(self, attempt_id: str) -> InputReceipt:
        return self._hand.confirm_exit(attempt_id)  # type: ignore[attr-defined]

    def clear_bid_amount(
        self, attempt_id: str, *, open_panel: bool
    ) -> InputReceipt:
        return self._hand.clear_bid_amount(  # type: ignore[attr-defined]
            attempt_id, open_panel=open_panel
        )

    def enter_bid_amount(self, attempt_id: str, amount: int) -> InputReceipt:
        return self._hand.enter_bid_amount(  # type: ignore[attr-defined]
            attempt_id, amount
        )

    def submit_bid(self, attempt_id: str, amount: int) -> InputReceipt:
        return self._hand.submit_bid(  # type: ignore[attr-defined]
            attempt_id, amount
        )

    def leave_settlement(self, attempt_id: str) -> InputReceipt:
        return self._hand.leave_settlement(attempt_id)  # type: ignore[attr-defined]


__all__: list[str] = [
    "ContextHand",
    "LiveRoundContext",
    "UsedInstrumentEvidence",
]
