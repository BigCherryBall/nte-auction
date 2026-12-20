"""P7 手的只读检查扩展测试：仪器面板打开/预览/滚动/关闭与跳过结算动画。"""

from __future__ import annotations

import unittest

from nte_auction.agent import DEFAULT_CALIBRATION, DesignPoint, UiTarget
from nte_auction.agent.layout import instrument_group_navigation
from nte_auction.domain.enums import ActionKind, DispatchStatus, InstrumentGroup
from tests.agent_test_helpers import HandRig, make_hand


def _attempt(kind: ActionKind) -> str:
    return f"test-run-g1-r0-a0001-{kind.value}"


def _scroll_events(
    rig: HandRig, point: DesignPoint, notches: int, *, batch: int = 5
) -> list[tuple[str, int, int, int]]:
    sign = 1 if notches > 0 else -1
    remaining = abs(notches)
    events: list[tuple[str, int, int, int]] = []
    while remaining > 0:
        step = sign * min(batch, remaining)
        events.append(("scroll", 100 + point.x, 200 + point.y, step))
        remaining -= abs(step)
    return events


class InspectionHandTests(unittest.TestCase):
    def test_open_instrument_panel_clicks_card_only(self) -> None:
        rig: HandRig = make_hand(group=InstrumentGroup.GENERAL_ADVANCED)
        receipt = rig.hand.open_instrument_panel(
            _attempt(ActionKind.OPEN_INSTRUMENT_PANEL)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertIs(receipt.action, ActionKind.OPEN_INSTRUMENT_PANEL)
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.HOME_INSTRUMENT_CARD)
                )
            ],
        )

    def test_preview_instrument_group_navigates_but_never_equips_or_buys(self) -> None:
        for group in InstrumentGroup:
            with self.subTest(group=group):
                original = InstrumentGroup.APPRAISAL_ADVANCED
                rig: HandRig = make_hand(group=original if group is not original else InstrumentGroup.GENERAL_ADVANCED)
                before_group = rig.hand.instrument_group
                receipt = rig.hand.preview_instrument_group(
                    _attempt(ActionKind.PREVIEW_INSTRUMENT_GROUP), group
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
                self.assertIs(receipt.action, ActionKind.PREVIEW_INSTRUMENT_GROUP)
                self.assertEqual(receipt.target, group.value)
                self.assertIs(rig.hand.instrument_group, before_group)
                expected: list[tuple[str, int, int, int]] = [
                    rig.clicked(
                        DEFAULT_CALIBRATION.target(UiTarget.HOME_INSTRUMENT_CARD)
                    )
                ]
                navigation = instrument_group_navigation(group)
                for point, notches in navigation.scrolls:
                    expected.extend(_scroll_events(rig, point, notches))
                expected.append(
                    rig.clicked(DEFAULT_CALIBRATION.group_row_point(group))
                )
                self.assertEqual(rig.driver.events, expected)
                action_point = DEFAULT_CALIBRATION.target(
                    UiTarget.INSTRUMENT_GROUP_ACTION
                )
                confirm_point = DEFAULT_CALIBRATION.target(UiTarget.DIALOG_CONFIRM)
                forbidden = {rig.clicked(action_point), rig.clicked(confirm_point)}
                self.assertTrue(forbidden.isdisjoint(rig.driver.events))

    def test_preview_rejects_invalid_group_without_input(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.preview_instrument_group(
            _attempt(ActionKind.PREVIEW_INSTRUMENT_GROUP),
            "bad",  # type: ignore[arg-type]
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(rig.driver.events, [])

    def test_scroll_instrument_panel_uses_right_list_point_and_capped_batches(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.scroll_instrument_panel(
            _attempt(ActionKind.SCROLL_INSTRUMENT_PANEL), -12
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        point = DEFAULT_CALIBRATION.target(
            UiTarget.HOME_INSTRUMENT_PANEL_SCROLL_AREA
        )
        self.assertEqual(
            rig.driver.events,
            _scroll_events(rig, point, -12),
        )
        self.assertLessEqual(max(abs(event[3]) for event in rig.driver.events), 5)

    def test_scroll_instrument_panel_validation(self) -> None:
        invalid_values: tuple[object, ...] = (0, 81, -81, True, 1.5, "1")
        for value in invalid_values:
            with self.subTest(value=value):
                rig: HandRig = make_hand()
                receipt = rig.hand.scroll_instrument_panel(
                    _attempt(ActionKind.SCROLL_INSTRUMENT_PANEL),
                    value,  # type: ignore[arg-type]
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
                self.assertIn("notches", receipt.error or "")
                self.assertEqual(rig.driver.events, [])

    def test_close_instrument_panel_clicks_close_only(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.close_instrument_panel(
            _attempt(ActionKind.CLOSE_INSTRUMENT_PANEL)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(
                        UiTarget.HOME_INSTRUMENT_PANEL_CLOSE
                    )
                )
            ],
        )

    def test_skip_settlement_animation_does_not_click_exit(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.skip_settlement_animation(
            _attempt(ActionKind.SKIP_SETTLEMENT_ANIMATION)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.SETTLEMENT_SKIP_BUTTON)
                )
            ],
        )
        self.assertNotIn(
            rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.SETTLEMENT_EXIT_BUTTON)),
            rig.driver.events,
        )

    def test_inspection_actions_are_refused_when_foreground_lost(self) -> None:
        rig: HandRig = make_hand()
        rig.backend.set_foreground(False)
        receipts = (
            rig.hand.open_instrument_panel(_attempt(ActionKind.OPEN_INSTRUMENT_PANEL)),
            rig.hand.preview_instrument_group(
                _attempt(ActionKind.PREVIEW_INSTRUMENT_GROUP),
                InstrumentGroup.GENERAL_ADVANCED,
            ),
            rig.hand.scroll_instrument_panel(
                _attempt(ActionKind.SCROLL_INSTRUMENT_PANEL), -5
            ),
            rig.hand.close_instrument_panel(
                _attempt(ActionKind.CLOSE_INSTRUMENT_PANEL)
            ),
            rig.hand.skip_settlement_animation(
                _attempt(ActionKind.SKIP_SETTLEMENT_ANIMATION)
            ),
        )
        for receipt in receipts:
            self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
            self.assertIn("前台", receipt.error or "")
        self.assertEqual(rig.driver.events, [])


if __name__ == "__main__":
    unittest.main()
