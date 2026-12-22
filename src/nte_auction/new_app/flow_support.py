"""新中枢流程共享的导航/等待/回执/账本辅助（由 NewAppEngine 组合）。"""

from __future__ import annotations

from nte_auction.domain.actions import (
    ActionKind,
    ActionLedgerStatus,
    ActionRecord,
    ActiveGameMarker,
    InputReceipt,
)
from nte_auction.domain.enums import EventKind, RunEndReason
from nte_auction.navigation import (
    NavigationResult,
    NavigationStatus,
    PageId,
    PageVisit,
    PageWaitResult,
    PageWaitStatus,
)

from .flow_types import _AutomationAbort, _StopSignal
from .ledger import ActionLedgerError

_ROUND_PAGES: tuple[PageId, ...] = (
    PageId.AUCTION_ROUND_1,
    PageId.AUCTION_ROUND_2,
    PageId.AUCTION_ROUND_3,
    PageId.AUCTION_ROUND_4,
    PageId.AUCTION_ROUND_5,
    PageId.AUCTION_ROUND_6,
)
_ROUND_PAGE_SET: frozenset[PageId] = frozenset(_ROUND_PAGES)


def round_page_id(round_no: int) -> PageId:
    if not isinstance(round_no, int) or isinstance(round_no, bool) or not 1 <= round_no <= 6:
        raise ValueError(f"round_no 必须在 1..6：{round_no!r}")
    return _ROUND_PAGES[round_no - 1]


def bid_entry_page_id(round_no: int) -> PageId:
    mapping: tuple[PageId, ...] = (
        PageId.ROUND_1_BID_ENTRY,
        PageId.ROUND_2_BID_ENTRY,
        PageId.ROUND_3_BID_ENTRY,
        PageId.ROUND_4_BID_ENTRY,
        PageId.ROUND_5_BID_ENTRY,
        PageId.ROUND_6_BID_ENTRY,
    )
    if not isinstance(round_no, int) or isinstance(round_no, bool) or not 1 <= round_no <= 6:
        raise ValueError(f"round_no 必须在 1..6：{round_no!r}")
    return mapping[round_no - 1]


def instrument_list_page_id(round_no: int) -> PageId:
    mapping: tuple[PageId, ...] = (
        PageId.ROUND_1_INSTRUMENT_LIST,
        PageId.ROUND_2_INSTRUMENT_LIST,
        PageId.ROUND_3_INSTRUMENT_LIST,
        PageId.ROUND_4_INSTRUMENT_LIST,
        PageId.ROUND_5_INSTRUMENT_LIST,
        PageId.ROUND_6_INSTRUMENT_LIST,
    )
    if not isinstance(round_no, int) or isinstance(round_no, bool) or not 1 <= round_no <= 6:
        raise ValueError(f"round_no 必须在 1..6：{round_no!r}")
    return mapping[round_no - 1]


class FlowSupportMixin:
    """等待/导航/回执/账本等共享支撑；不单独实例化。"""

    def _checkpoint(self) -> None:
        if self._stop.is_requested():
            raise _StopSignal()

    def _sleep_poll(self) -> None:
        self._clock.sleep(self._config.timing.poll_interval_seconds)

    def _new_attempt_id(self, kind: ActionKind, round_no: int) -> str:
        self._attempt_seq += 1
        return (
            f"{self._run_id}-ng{self._game_index}-r{round_no}"
            f"-a{self._attempt_seq:04d}-{kind.value}"
        )

    def _validate_receipt(
        self,
        receipt: InputReceipt,
        *,
        kind: ActionKind,
        attempt_id: str,
        round_no: int,
    ) -> None:
        if not isinstance(receipt, InputReceipt):
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR, "手没有返回 InputReceipt"
            )
        if (
            receipt.attempt_id != attempt_id
            or receipt.action is not kind
            or receipt.round_no != round_no
        ):
            raise _AutomationAbort(
                RunEndReason.INTERNAL_ERROR,
                "手回执与请求不一致："
                f"expected=({attempt_id}, {kind.value}, R{round_no}), "
                f"actual=({receipt.attempt_id}, {receipt.action.value}, R{receipt.round_no})",
            )

    def _emit_action(
        self,
        receipt: InputReceipt,
        *,
        ledger_status: ActionLedgerStatus | None = None,
        effect_confirmed: bool = False,
    ) -> ActionRecord:
        record: ActionRecord = ActionRecord(
            receipt=receipt,
            ledger_status=ledger_status,
            effect_confirmed=effect_confirmed,
        )
        self._emit(
            EventKind.ACTION,
            f"动作 {receipt.action.value}：回执 {receipt.dispatch_status.value}"
            + ("（已确认）" if effect_confirmed else ""),
        )
        return record

    def _abort_ledger(self, exc: Exception, message: str) -> None:
        raise _AutomationAbort(
            RunEndReason.LEDGER_FAILED, f"{message}：{exc}"
        ) from exc

    # ── 导航/等待辅助 ──────────────────────────────────────────────────────
    def _update_current_page_from_visit(self, visit: PageVisit | None) -> None:
        if visit is not None:
            self._current_page = visit.page_id

    def _execute_transition_raw(self, transition_id: str) -> NavigationResult:
        self._checkpoint()
        try:
            result: NavigationResult = self._navigation.execute_transition(
                transition_id
            )
        except Exception as exc:
            raise _AutomationAbort(
                RunEndReason.NAVIGATION_FAILED,
                f"导航边 {transition_id} 执行异常：{type(exc).__name__}: {exc}",
            ) from exc
        self._update_current_page_from_visit(result.visit)
        return result

    def _require_transition(
        self,
        transition_id: str,
        *,
        failure_reason: RunEndReason = RunEndReason.NAVIGATION_FAILED,
    ) -> NavigationResult:
        result: NavigationResult = self._execute_transition_raw(transition_id)
        if result.status is NavigationStatus.REACHED:
            return result
        if result.status is NavigationStatus.STOPPED:
            raise _StopSignal()
        raise _AutomationAbort(
            failure_reason,
            f"导航边 {transition_id} 未完成：status={result.status.value}，"
            f"error={result.error or '无详情'}",
        )

    def _navigate_to_targets(
        self,
        targets: tuple[PageId, ...],
        *,
        failure_reason: RunEndReason = RunEndReason.NAVIGATION_FAILED,
    ) -> NavigationResult:
        self._checkpoint()
        try:
            result: NavigationResult = self._navigation.navigate(
                self._current_page, targets
            )
        except Exception as exc:
            raise _AutomationAbort(
                failure_reason,
                f"页面导航异常：{type(exc).__name__}: {exc}",
            ) from exc
        self._update_current_page_from_visit(result.visit)
        if result.status is NavigationStatus.REACHED:
            return result
        if result.status is NavigationStatus.STOPPED:
            raise _StopSignal()
        raise _AutomationAbort(
            failure_reason,
            f"页面导航失败：status={result.status.value}，"
            f"error={result.error or '无详情'}",
        )

    def _wait_page_once(
        self,
        targets: tuple[PageId, ...],
        timeout_seconds: float,
        *,
        failure_reason: RunEndReason = RunEndReason.OBSERVATION_TIMEOUT,
    ) -> PageVisit:
        self._checkpoint()
        result: PageWaitResult = self._interpreter.wait_for(
            targets,
            timeout_seconds=max(0.001, timeout_seconds),
        )
        if result.status is PageWaitStatus.REACHED and result.visit is not None:
            self._current_page = result.visit.page_id
            return result.visit
        if result.status is PageWaitStatus.STOPPED:
            raise _StopSignal()
        detail: str = result.error or _wait_result_text(result.status)
        if (
            result.status is PageWaitStatus.TIMEOUT_KNOWN_PAGE
            and result.visit is not None
            and result.visit.page_id in _ROUND_PAGE_SET
            and len(targets) == 1
            and targets[0] in _ROUND_PAGE_SET
            and result.visit.page_id is not targets[0]
        ):
            raise _AutomationAbort(
                RunEndReason.ROUND_SEQUENCE_VIOLATION,
                f"期望 {targets[0].value}，但页面显示 "
                f"{result.visit.page_id.value}",
            )
        raise _AutomationAbort(
            failure_reason,
            f"等待目标页面 {[item.value for item in targets]} 失败：{detail}",
        )

    def _await_round_page(
        self,
        round_no: int,
        *,
        deadline: float,
        check_stop: bool,
        failure_reason: RunEndReason,
    ) -> PageVisit:
        if check_stop:
            self._checkpoint()
        remaining: float = max(0.001, deadline - self._clock.monotonic())
        return self._wait_page_once(
            (round_page_id(round_no),),
            remaining,
            failure_reason=failure_reason,
        )

    def _try_wait_round_page(
        self,
        round_no: int,
        *,
        timeout_seconds: float,
        check_stop: bool,
    ) -> PageVisit | None:
        if check_stop:
            self._checkpoint()
        result: PageWaitResult = self._interpreter.wait_for(
            (round_page_id(round_no),),
            timeout_seconds=max(0.001, timeout_seconds),
        )
        if result.status is PageWaitStatus.REACHED and result.visit is not None:
            self._current_page = result.visit.page_id
            return result.visit
        if result.status is PageWaitStatus.STOPPED:
            raise _StopSignal()
        if (
            result.status is PageWaitStatus.TIMEOUT_KNOWN_PAGE
            and result.visit is not None
            and result.visit.page_id in _ROUND_PAGE_SET
            and result.visit.page_id is not round_page_id(round_no)
        ):
            raise _AutomationAbort(
                RunEndReason.ROUND_SEQUENCE_VIOLATION,
                f"期望第 {round_no} 回合，但页面显示 "
                f"{result.visit.page_id.value}",
            )
        return None

    def _update_marker_round(self, round_no: int) -> None:
        if not self._game_active or self._game_started_at is None:
            return
        marker: ActiveGameMarker = ActiveGameMarker(
            run_id=self._run_id,
            game_id=self._game_id,
            game_index=self._game_index,
            round_no=round_no,
            started_at=self._game_started_at,
        )
        try:
            self._ledger.set_active_game(marker)
        except ActionLedgerError as exc:
            self._abort_ledger(exc, "更新活跃对局回合标记失败")


def _wait_result_text(status: PageWaitStatus) -> str:
    if status is PageWaitStatus.TIMEOUT_KNOWN_PAGE:
        return "等待目标页超时，全图识别到其它已知页面"
    if status is PageWaitStatus.TIMEOUT_UNKNOWN:
        return "等待目标页超时，全图无法识别当前页面（含占位锚点）"
    if status is PageWaitStatus.ERROR:
        return "等待目标页时抓屏/OCR/观察异常"
    return f"等待状态 {status.value}"


__all__: list[str] = [
    "FlowSupportMixin",
    "bid_entry_page_id",
    "instrument_list_page_id",
    "round_page_id",
]
