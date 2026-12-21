"""P7 实机上下文/面板合并的纯逻辑测试（不读图、不触碰游戏）。"""

from __future__ import annotations

import unittest

from nte_auction.app.live_context import ContextHand, LiveRoundContext
from nte_auction.app.live_vision import (
    PanelMergeError,
    merge_instrument_panel_observations,
)
from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import (
    ActionKind,
    DispatchStatus,
    InstrumentGroup,
    InstrumentId,
)
from nte_auction.perception.observations import (
    InstrumentPanelObservation,
    InstrumentPanelRow,
)


def _receipt(
    attempt_id: str,
    kind: ActionKind,
    status: DispatchStatus,
    target: str = "x",
) -> InputReceipt:
    return InputReceipt(
        attempt_id=attempt_id,
        action=kind,
        target=target,
        round_no=0,
        dispatch_status=status,
        sent_at=1.0 if status is not DispatchStatus.NOT_SENT else 0.0,
        error="refused" if status is DispatchStatus.NOT_SENT else None,
    )


class _RecordingHand:
    """只实现 ContextHand 会调用的 14 个 HandPort 方法。"""

    def __init__(
        self,
        *,
        use_status: DispatchStatus = DispatchStatus.SENT,
        raise_on_use: bool = False,
    ) -> None:
        self.use_status = use_status
        self.raise_on_use = raise_on_use
        self.calls: list[tuple[str, str, object]] = []

    def _return(self, name: str, attempt_id: str, target: str = "x") -> InputReceipt:
        self.calls.append((name, attempt_id, target))
        kind: ActionKind
        try:
            kind = ActionKind(name)
        except ValueError:
            aliases: dict[str, ActionKind] = {
                "open_home": ActionKind.OPEN_AUCTION_HOME,
                "select_venue": ActionKind.SELECT_VENUE,
                "select_group": ActionKind.SELECT_INSTRUMENT_GROUP,
                "refill": ActionKind.REFILL_INSTRUMENTS,
                "start": ActionKind.START_GAME,
                "open_report": ActionKind.OPEN_REPORT,
                "close_report": ActionKind.CLOSE_REPORT,
                "open_exit": ActionKind.OPEN_EXIT_CONFIRM,
                "confirm_exit": ActionKind.CONFIRM_EXIT,
                "clear_bid": ActionKind.CLEAR_BID_AMOUNT,
                "enter_bid": ActionKind.ENTER_BID_AMOUNT,
                "submit_bid": ActionKind.SUBMIT_BID,
                "leave": ActionKind.LEAVE_SETTLEMENT,
            }
            kind = aliases[name]
        return _receipt(attempt_id, kind, DispatchStatus.SENT, target)

    def use_instrument(
        self, attempt_id: str, instrument_id: InstrumentId
    ) -> InputReceipt:
        self.calls.append(("use_instrument", attempt_id, instrument_id))
        if self.raise_on_use:
            raise RuntimeError("发送中途异常")
        return _receipt(attempt_id, ActionKind.USE_INSTRUMENT, self.use_status)

    def open_auction_home(self, attempt_id: str) -> InputReceipt:
        return self._return("open_home", attempt_id)

    def select_venue(self, attempt_id: str, venue: object) -> InputReceipt:
        return self._return("select_venue", attempt_id, str(venue))

    def select_instrument_group(
        self, attempt_id: str, group: object
    ) -> InputReceipt:
        return self._return("select_group", attempt_id, str(group))

    def refill_instruments(
        self, attempt_id: str, instrument_ids: tuple[InstrumentId, ...]
    ) -> InputReceipt:
        return self._return("refill", attempt_id, ",".join(i.value for i in instrument_ids))

    def start_game(self, attempt_id: str) -> InputReceipt:
        return self._return("start", attempt_id)

    def open_report(self, attempt_id: str) -> InputReceipt:
        return self._return("open_report", attempt_id)

    def close_report(self, attempt_id: str) -> InputReceipt:
        return self._return("close_report", attempt_id)

    def open_exit_confirm(self, attempt_id: str) -> InputReceipt:
        return self._return("open_exit", attempt_id)

    def confirm_exit(self, attempt_id: str) -> InputReceipt:
        return self._return("confirm_exit", attempt_id)

    def clear_bid_amount(
        self, attempt_id: str, *, open_panel: bool
    ) -> InputReceipt:
        return self._return("clear_bid", attempt_id)

    def enter_bid_amount(self, attempt_id: str, amount: int) -> InputReceipt:
        return self._return("enter_bid", attempt_id, str(amount))

    def submit_bid(self, attempt_id: str, amount: int) -> InputReceipt:
        return self._return("submit_bid", attempt_id, str(amount))

    def leave_settlement(self, attempt_id: str) -> InputReceipt:
        return self._return("leave", attempt_id)


def _panel(
    group: InstrumentGroup | None,
    rows: list[tuple[int, bool]],
    *,
    complete: bool = False,
    can_refill: bool = True,
    row_group: InstrumentGroup | None = None,
) -> InstrumentPanelObservation:
    source_group: InstrumentGroup | None = row_group if row_group is not None else group
    instruments = source_group.instruments if source_group is not None else ()
    built_rows = tuple(
        InstrumentPanelRow(
            instrument_id=instruments[index] if source_group is not None else None,
            text=(instruments[index].value if source_group is not None else "未知仪器") + "仪器",
            used=used,
        )
        for index, used in rows
    )
    return InstrumentPanelObservation(
        group=group,
        rows=built_rows,
        available_instrument_ids=(),
        complete=complete,
        can_refill=can_refill,
        issues=(),
    )


class ContextHandTests(unittest.TestCase):
    def test_only_sent_use_is_recorded_and_round_is_parsed_from_attempt(self) -> None:
        hand = _RecordingHand(use_status=DispatchStatus.SENT)
        context = LiveRoundContext()
        wrapper = ContextHand(hand, context)
        receipt = wrapper.use_instrument(
            "run-1-g1-r3-a0007-use_instrument", InstrumentId.LARGE_SIZE
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertIs(context.used_instrument_for(3), InstrumentId.LARGE_SIZE)
        self.assertIsNone(context.used_instrument_for(2))
        evidence = context.evidence_for(3)
        self.assertIsNotNone(evidence)
        if evidence is not None:
            self.assertEqual(evidence.attempt_id, "run-1-g1-r3-a0007-use_instrument")

    def test_not_sent_and_uncertain_are_not_upgraded_to_evidence(self) -> None:
        for status in (DispatchStatus.NOT_SENT, DispatchStatus.UNCERTAIN):
            with self.subTest(status=status):
                context = LiveRoundContext()
                wrapper = ContextHand(
                    _RecordingHand(use_status=status), context
                )
                wrapper.use_instrument(
                    "run-1-g1-r1-a0001-use_instrument", InstrumentId.LARGE_SIZE
                )
                self.assertIsNone(context.used_instrument_for(1))
                self.assertIsNone(context.evidence_for(1))

    def test_exception_propagates_without_recording_evidence(self) -> None:
        context = LiveRoundContext()
        wrapper = ContextHand(_RecordingHand(raise_on_use=True), context)
        with self.assertRaisesRegex(RuntimeError, "发送中途异常"):
            wrapper.use_instrument(
                "run-1-g1-r1-a0001-use_instrument", InstrumentId.LARGE_SIZE
            )
        self.assertIsNone(context.used_instrument_for(1))

    def test_unparseable_attempt_id_does_not_record_or_raise(self) -> None:
        context = LiveRoundContext()
        wrapper = ContextHand(_RecordingHand(), context)
        wrapper.use_instrument("legacy-attempt", InstrumentId.LARGE_SIZE)
        self.assertEqual(context.evidence_for(1), None)
        self.assertEqual(context.evidence_for(0), None)

    def test_conflicting_evidence_for_same_round_is_rejected(self) -> None:
        context = LiveRoundContext()
        context.note_instrument_sent(1, InstrumentId.LARGE_SIZE, "a-r1-a1-use_instrument")
        with self.assertRaisesRegex(RuntimeError, "拒绝覆盖"):
            context.note_instrument_sent(
                1, InstrumentId.LARGE_IDENTIFY, "b-r1-a2-use_instrument"
            )
        self.assertIs(context.used_instrument_for(1), InstrumentId.LARGE_SIZE)

    def test_same_evidence_is_idempotent_and_clear_resets(self) -> None:
        context = LiveRoundContext()
        context.note_instrument_sent(2, InstrumentId.LARGE_SIZE, "r2-a1")
        context.note_instrument_sent(2, InstrumentId.LARGE_SIZE, "r2-a1")
        self.assertIs(context.used_instrument_for(2), InstrumentId.LARGE_SIZE)
        context.clear()
        self.assertIsNone(context.used_instrument_for(2))

    def test_non_use_methods_are_forwarded_unchanged(self) -> None:
        hand = _RecordingHand()
        context = LiveRoundContext()
        wrapper = ContextHand(hand, context)
        receipt = wrapper.enter_bid_amount("run-g1-r1-a0002-enter_bid_amount", 123456)
        self.assertIs(receipt.action, ActionKind.ENTER_BID_AMOUNT)
        self.assertEqual(receipt.target, "123456")
        self.assertEqual(context.evidence_for(1), None)
        wrapper.clear_bid_amount(
            "run-g1-r1-a0003-clear_bid_amount", open_panel=True
        )
        wrapper.submit_bid("run-g1-r1-a0004-submit_bid", 123456)
        wrapper.confirm_exit("run-g1-r1-a0005-confirm_exit")
        self.assertEqual(
            [name for name, _attempt, _target in hand.calls],
            ["enter_bid", "clear_bid", "submit_bid", "confirm_exit"],
        )

    def test_constructor_validates_context(self) -> None:
        with self.assertRaises(TypeError):
            ContextHand(_RecordingHand(), None)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ContextHand(None, LiveRoundContext())  # type: ignore[arg-type]


class PanelMergeTests(unittest.TestCase):
    def test_top_and_bottom_merge_into_complete_group(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(
            group,
            [(0, True), (1, False), (2, False), (3, False), (4, False)],
        )
        bottom = _panel(
            None,
            [(1, False), (2, False), (3, False), (4, False), (5, False)],
            row_group=group,
        )
        merged = merge_instrument_panel_observations([top, bottom], group)
        self.assertTrue(merged.complete)
        self.assertIs(merged.group, group)
        self.assertEqual(len(merged.rows), 6)
        self.assertEqual(
            merged.available_instrument_ids,
            (
                InstrumentId.LARGE_SIZE,
                InstrumentId.LARGE_IDENTIFY,
                InstrumentId.GOLD_TOTAL,
                InstrumentId.GOLD_CELLS,
                InstrumentId.TWO_CELL_AVERAGE,
            ),
        )
        self.assertTrue(merged.can_refill)

    def test_single_complete_five_row_frame_is_accepted(self) -> None:
        group = InstrumentGroup.SUPER_APPRAISAL
        top = _panel(
            group,
            [(0, False), (1, False), (2, True), (3, False), (4, False)],
            complete=True,
        )
        merged = merge_instrument_panel_observations([top], group)
        self.assertTrue(merged.complete)
        self.assertNotIn(InstrumentId.SUPER_SIZE, merged.available_instrument_ids)
        self.assertIn(InstrumentId.SUPER_APPRAISAL, merged.available_instrument_ids)

    def test_all_used_group_is_complete_with_empty_available(self) -> None:
        group = InstrumentGroup.SUPER_APPRAISAL
        top = _panel(group, [(i, True) for i in range(5)], complete=True)
        merged = merge_instrument_panel_observations([top], group)
        self.assertTrue(merged.complete)
        self.assertEqual(merged.available_instrument_ids, ())
        self.assertTrue(merged.can_refill)

    def test_bottom_without_overlap_still_covers_if_no_gap(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(group, [(0, True), (1, False), (2, False), (3, False), (4, False)])
        bottom = _panel(None, [(5, False)], row_group=group)
        merged = merge_instrument_panel_observations([top, bottom], group)
        self.assertEqual(len(merged.rows), 6)
        self.assertIn(InstrumentId.TWO_CELL_AVERAGE, merged.available_instrument_ids)

    def test_missing_hidden_row_is_rejected(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(group, [(0, False), (1, False), (2, False), (3, False), (4, False)])
        bottom = _panel(
            None, [(2, False), (3, False), (4, False)], row_group=group
        )  # 缺第 6 件
        with self.assertRaisesRegex(PanelMergeError, "底部仍有未读行"):
            merge_instrument_panel_observations([top, bottom], group)

    def test_gap_between_frames_is_rejected(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(group, [(0, False), (1, False), (2, False)])
        bottom = _panel(None, [(4, False), (5, False)], row_group=group)
        with self.assertRaisesRegex(PanelMergeError, "缺少组内行"):
            merge_instrument_panel_observations([top, bottom], group)

    def test_first_frame_must_be_top_prefix(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(group, [(1, False), (2, False), (3, False), (4, False), (5, False)])
        with self.assertRaisesRegex(PanelMergeError, "不是目标组顶部"):
            merge_instrument_panel_observations([top], group)

    def test_conflicting_used_status_is_rejected(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(group, [(0, False), (1, False), (2, False), (3, False), (4, False)])
        bottom = _panel(
            None,
            [(1, True), (2, False), (3, False), (4, False), (5, False)],
            row_group=group,
        )
        with self.assertRaisesRegex(PanelMergeError, "状态在两帧中矛盾"):
            merge_instrument_panel_observations([top, bottom], group)

    def test_wrong_group_frame_is_rejected(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        other = _panel(InstrumentGroup.SUPER_APPRAISAL, [(0, False)], complete=False)
        with self.assertRaisesRegex(PanelMergeError, "与目标"):
            merge_instrument_panel_observations([other], group)

    def test_unmapped_or_foreign_rows_are_rejected(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(group, [(0, False), (1, False), (2, False), (3, False), (4, False)])
        bad_row = InstrumentPanelRow(
            instrument_id=None, text="不认识仪器", used=False
        )
        bottom = InstrumentPanelObservation(
            group=None,
            rows=(bad_row,),
            available_instrument_ids=(),
            complete=False,
            can_refill=False,
            issues=(),
        )
        with self.assertRaisesRegex(PanelMergeError, "无法映射"):
            merge_instrument_panel_observations([top, bottom], group)

        foreign = InstrumentPanelRow(
            instrument_id=InstrumentId.SUPREME_IDENTIFY,
            text="至尊鉴定仪器",
            used=False,
        )
        foreign_panel = InstrumentPanelObservation(
            group=None,
            rows=(foreign,),
            available_instrument_ids=(),
            complete=False,
            can_refill=False,
            issues=(),
        )
        with self.assertRaisesRegex(PanelMergeError, "不属于"):
            merge_instrument_panel_observations([top, foreign_panel], group)

    def test_non_contiguous_frame_is_rejected(self) -> None:
        group = InstrumentGroup.GENERAL_ADVANCED
        top = _panel(group, [(0, False), (2, False)])
        with self.assertRaisesRegex(PanelMergeError, "不是连续递增顺序"):
            merge_instrument_panel_observations([top], group)

    def test_empty_input_and_empty_frame_are_rejected(self) -> None:
        with self.assertRaisesRegex(PanelMergeError, "没有可合并"):
            merge_instrument_panel_observations([], InstrumentGroup.GENERAL_ADVANCED)
        empty = _panel(InstrumentGroup.GENERAL_ADVANCED, [])
        with self.assertRaisesRegex(PanelMergeError, "没有读到任何仪器行"):
            merge_instrument_panel_observations(
                [empty], InstrumentGroup.GENERAL_ADVANCED
            )


if __name__ == "__main__":
    unittest.main()
