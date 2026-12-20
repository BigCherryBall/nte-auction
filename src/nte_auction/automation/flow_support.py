"""中枢流共享的等待、回执、落盘与状态标记辅助（由 AutomationEngine 组合）。"""

from __future__ import annotations

from collections.abc import Callable

from nte_auction.domain.actions import (
    ActionKind,
    ActionLedgerStatus,
    ActionRecord,
    ActiveGameMarker,
    InputReceipt,
)
from nte_auction.domain.enums import EventKind, PageKind, RunEndReason
from nte_auction.domain.observations import (
    PageObservation,
    RoundObservation,
    SetupObservation,
)

from .action_ledger import ActionLedgerError

from .flow_types import _AutomationAbort, _StopSignal

# P7：真实眼睛一次完整回合读取包含 3 页滚动采样（含 OCR/模板识别），若连续失败
# 说明不是瞬时抖动（多为网格对账/结构问题），继续重试只会反复滚动干扰玩家；
# 连续 2 次失败即中止，交由外层按原失败原因收尾并保留游戏现状。
_MAX_ROUND_OBSERVATION_FAILURES: int = 2


class FlowSupportMixin:
    """等待/回执/账本/标记等共享支撑；不单独实例化。"""

    def _checkpoint(self) -> None:
        if self._stop.is_requested():
            raise _StopSignal()

    def _sleep_poll(self) -> None:
        self._clock.sleep(self._config.timing.poll_interval_seconds)

    def _new_attempt_id(self, kind: ActionKind, round_no: int) -> str:
        self._attempt_seq += 1
        return (
            f"{self._run_id}-g{self._game_index}-r{round_no}"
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

    def _wait_for_stable_page(
        self, deadline: float, *, check_stop: bool
    ) -> PageObservation | None:
        while True:
            if check_stop:
                self._checkpoint()
            page: PageObservation = self._eye.sample_page()
            if (
                page.stable
                and page.window_ok
                and page.foreground
                and page.page is not PageKind.UNKNOWN
            ):
                return page
            if self._clock.monotonic() >= deadline:
                return None
            self._sleep_poll()

    def _wait_for_page_kind(
        self,
        kind: PageKind,
        deadline: float,
        *,
        check_stop: bool,
    ) -> PageObservation | None:
        while True:
            if check_stop:
                self._checkpoint()
            page: PageObservation = self._eye.sample_page()
            if (
                page.stable
                and page.window_ok
                and page.foreground
                and page.page is kind
            ):
                return page
            if self._clock.monotonic() >= deadline:
                return None
            self._sleep_poll()

    def _wait_for_round_page(
        self,
        deadline: float,
        *,
        check_stop: bool,
    ) -> PageObservation | None:
        while True:
            if check_stop:
                self._checkpoint()
            page: PageObservation = self._eye.sample_page()
            if (
                page.stable
                and page.window_ok
                and page.foreground
                and page.page is PageKind.AUCTION_ROUND
            ):
                return page
            if self._clock.monotonic() >= deadline:
                return None
            self._sleep_poll()

    def _poll_setup(
        self,
        predicate: Callable[[SetupObservation], bool],
        deadline: float,
        *,
        check_stop: bool,
    ) -> SetupObservation | None:
        while True:
            if check_stop:
                self._checkpoint()
            page: PageObservation = self._eye.sample_page()
            if (
                page.stable
                and page.window_ok
                and page.foreground
                and page.page is PageKind.AUCTION_HOME
            ):
                setup: SetupObservation | None = self._eye.read_setup()
                if setup is not None and predicate(setup):
                    return setup
            if self._clock.monotonic() >= deadline:
                return None
            self._sleep_poll()

    def _await_round_page(
        self,
        round_no: int,
        *,
        deadline: float,
        check_stop: bool,
        failure_reason: RunEndReason,
    ) -> PageObservation:
        """只确认进入稳定、可信的指定回合页面，不读取网格/完整观测。"""
        while True:
            if check_stop:
                self._checkpoint()
            page: PageObservation = self._eye.sample_page()
            if (
                page.stable
                and page.window_ok
                and page.foreground
                and page.page is PageKind.AUCTION_ROUND
            ):
                if page.round_no != round_no:
                    raise _AutomationAbort(
                        RunEndReason.ROUND_SEQUENCE_VIOLATION,
                        f"期望第 {round_no} 回合，但页面显示第 {page.round_no} 回合",
                    )
                return page
            if self._clock.monotonic() >= deadline:
                raise _AutomationAbort(
                    failure_reason,
                    f"等待第 {round_no} 回合稳定页面超时",
                )
            self._sleep_poll()

    def _await_round_observation(
        self,
        round_no: int,
        *,
        deadline: float,
        check_stop: bool,
        failure_reason: RunEndReason,
    ) -> RoundObservation:
        read_failures: int = 0
        while True:
            if check_stop:
                self._checkpoint()
            page: PageObservation = self._eye.sample_page()
            if (
                page.stable
                and page.window_ok
                and page.foreground
                and page.page is PageKind.AUCTION_ROUND
            ):
                if page.round_no != round_no:
                    raise _AutomationAbort(
                        RunEndReason.ROUND_SEQUENCE_VIOLATION,
                        f"期望第 {round_no} 回合，但页面显示第 {page.round_no} 回合",
                    )
                observation: RoundObservation | None = self._eye.read_round()
                if observation is not None:
                    if observation.round_no != round_no:
                        raise _AutomationAbort(
                            RunEndReason.ROUND_SEQUENCE_VIOLATION,
                            "页面回合号与回合快照回合号不一致",
                        )
                    if observation.buff is not None:
                        return observation
                    read_failures += 1
                else:
                    read_failures += 1
                if read_failures >= _MAX_ROUND_OBSERVATION_FAILURES:
                    raise _AutomationAbort(
                        failure_reason,
                        f"连续 {read_failures} 次未取得完整回合观测，停止重试"
                        "（避免反复滚动采样；请查看运行日志中的真实眼睛诊断）",
                    )
            if self._clock.monotonic() >= deadline:
                raise _AutomationAbort(
                    failure_reason,
                    f"等待第 {round_no} 回合完整稳定观测超时",
                )
            self._sleep_poll()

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
