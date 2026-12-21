"""P7 手的只读检查扩展测试：仪器面板打开/关闭与跳过结算动画。"""

from __future__ import annotations

import unittest

from nte_auction.agent import DEFAULT_CALIBRATION, UiTarget
from nte_auction.domain.enums import ActionKind, DispatchStatus, InstrumentGroup
from tests.agent_test_helpers import HandRig, make_hand


def _attempt(kind: ActionKind) -> str:
    return f"test-run-g1-r0-a0001-{kind.value}"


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
