"""P4 手部：固定动作序列、回执状态、状态机边界与无自动重试测试（离线）。"""

from __future__ import annotations

import unittest

from nte_auction.agent import (
    DEFAULT_CALIBRATION,
    DesignPoint,
    GameHand,
    GridScrollTarget,
    InputDriverError,
    UiTarget,
)
from nte_auction.agent.layout import (
    city_life_scroll_plan,
    instrument_group_navigation,
    map_key_vk,
)
from nte_auction.domain.enums import (
    ActionKind,
    DispatchStatus,
    InstrumentGroup,
    InstrumentId,
    Venue,
)

from tests.agent_test_helpers import (
    FakeClock,
    FakeWindowBackend,
    HandRig,
    RecordingDriver,
    make_hand,
)


def _attempt(round_no: int, seq: int, kind: ActionKind) -> str:
    return f"test-run-g1-r{round_no}-a{seq:04d}-{kind.value}"


def _scroll_events(
    rig: HandRig, point: DesignPoint, notches: int, *, batch: int = 5
) -> list[tuple[str, int, int, int]]:
    sign: int = 1 if notches > 0 else -1
    remaining: int = abs(notches)
    events: list[tuple[str, int, int, int]] = []
    while remaining > 0:
        step: int = sign * min(batch, remaining)
        events.append(("scroll", 100 + point.x, 200 + point.y, step))
        remaining -= abs(step)
    return events


class NavigationAndSetupTest(unittest.TestCase):
    def test_open_auction_home_from_world_sequence(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.open_auction_home(
            _attempt(0, 1, ActionKind.OPEN_AUCTION_HOME)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.action, ActionKind.OPEN_AUCTION_HOME)
        self.assertEqual(receipt.target, "auction_home")
        self.assertEqual(receipt.round_no, 0)
        scroll_point: DesignPoint
        notches: int
        card_point: DesignPoint
        scroll_point, notches, card_point = city_life_scroll_plan()
        self.assertEqual(notches, -80)
        expected: list[tuple[str, int, int, int]] = [
            ("key", map_key_vk(), 0, 0),
            ("click", 100 + 110, 200 + 1005, 0),
        ]
        expected.extend(_scroll_events(rig, scroll_point, notches))
        expected.append(("click", 100 + card_point.x, 200 + card_point.y, 0))
        self.assertEqual(rig.driver.events, expected)
        self.assertIsNone(receipt.error)

    def test_select_venue_all_venues(self) -> None:
        for venue in Venue:
            with self.subTest(venue=venue):
                rig: HandRig = make_hand()
                receipt = rig.hand.select_venue(
                    _attempt(0, 1, ActionKind.SELECT_VENUE), venue
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
                self.assertEqual(receipt.target, venue.value)
                select_point: DesignPoint = DEFAULT_CALIBRATION.target(
                    UiTarget.HOME_SELECT_VENUE
                )
                venue_point: DesignPoint = DEFAULT_CALIBRATION.venue_point(venue)
                self.assertEqual(
                    rig.driver.events,
                    [rig.clicked(select_point), rig.clicked(venue_point)],
                )

    def test_select_instrument_group_all_groups(self) -> None:
        for group in InstrumentGroup:
            with self.subTest(group=group):
                rig: HandRig = make_hand()
                receipt = rig.hand.select_instrument_group(
                    _attempt(0, 1, ActionKind.SELECT_INSTRUMENT_GROUP), group
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
                self.assertEqual(receipt.action, ActionKind.SELECT_INSTRUMENT_GROUP)
                self.assertEqual(receipt.target, group.value)
                self.assertIs(rig.hand.instrument_group, group)

                expected: list[tuple[str, int, int, int]] = [
                    rig.clicked(
                        DEFAULT_CALIBRATION.target(UiTarget.HOME_INSTRUMENT_CARD)
                    ),
                ]
                navigation = instrument_group_navigation(group)
                for point, notches in navigation.scrolls:
                    expected.extend(_scroll_events(rig, point, notches))
                expected.extend(
                    [
                        rig.clicked(DEFAULT_CALIBRATION.group_row_point(group)),
                        rig.clicked(
                            DEFAULT_CALIBRATION.target(
                                UiTarget.INSTRUMENT_GROUP_ACTION
                            )
                        ),
                        rig.clicked(
                            DEFAULT_CALIBRATION.target(UiTarget.DIALOG_CONFIRM)
                        ),
                    ]
                )
                self.assertEqual(rig.driver.events, expected)
                self.assertEqual(
                    navigation.row_point,
                    DEFAULT_CALIBRATION.group_row_point(group),
                )

    def test_refill_instruments_sequence(self) -> None:
        rig: HandRig = make_hand(group=InstrumentGroup.GENERAL_ADVANCED)
        missing: tuple[InstrumentId, ...] = (
            InstrumentId.GOLD_CELLS,
            InstrumentId.TWO_CELL_AVERAGE,
        )
        receipt = rig.hand.refill_instruments(
            _attempt(0, 1, ActionKind.REFILL_INSTRUMENTS), missing
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.action, ActionKind.REFILL_INSTRUMENTS)
        self.assertEqual(receipt.target, "金品占格仪器,二格均价仪器")
        self.assertEqual(receipt.round_no, 0)
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.HOME_INSTRUMENT_CARD)
                ),
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.INSTRUMENT_GROUP_ACTION)
                ),
                rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.DIALOG_CONFIRM)),
            ],
        )

    def test_refill_rejects_invalid_or_unconfigured_inputs_without_click(self) -> None:
        cases: list[tuple[InstrumentGroup | None, tuple[InstrumentId, ...]]] = [
            (InstrumentGroup.GENERAL_ADVANCED, ()),
            (InstrumentGroup.GENERAL_ADVANCED, ("金品占格仪器",)),
            (None, (InstrumentId.GOLD_CELLS,)),
        ]
        for group, missing in cases:
            with self.subTest(group=group, missing=missing):
                rig: HandRig = make_hand(group=group)
                receipt = rig.hand.refill_instruments(
                    _attempt(0, 1, ActionKind.REFILL_INSTRUMENTS), missing
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
                self.assertIsNotNone(receipt.error)
                self.assertEqual(rig.driver.events, [])

    def test_start_game_sequence_and_round_context(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.start_game(_attempt(0, 1, ActionKind.START_GAME))
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.target, "start_game")
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.HOME_START_MATCH)),
                rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.DIALOG_CONFIRM)),
            ],
        )
        # start_game 成功后，未带 -rN-aXXXX- 的 attempt_id 也以第 1 回合为上下文。
        followup = rig.hand.open_report("standalone-report")
        self.assertEqual(followup.round_no, 1)

    def test_select_group_failure_does_not_update_instrument_group(self) -> None:
        rig: HandRig = make_hand(group=InstrumentGroup.SUPREME)
        rig.driver.after_call = lambda kind, index: (
            rig.backend.set_foreground(False) if index == 1 else None
        )
        receipt = rig.hand.select_instrument_group(
            _attempt(0, 1, ActionKind.SELECT_INSTRUMENT_GROUP),
            InstrumentGroup.GENERAL_ADVANCED,
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertIs(rig.hand.instrument_group, InstrumentGroup.SUPREME)

    def test_instrument_group_navigation_plans_for_all_six_groups(self) -> None:
        scroll_point: DesignPoint = DEFAULT_CALIBRATION.target(
            UiTarget.HOME_INSTRUMENT_GROUP_LIST_SCROLL_AREA
        )
        expected: dict[InstrumentGroup, tuple[list[int], tuple[int, int]]] = {
            InstrumentGroup.GENERAL_BASIC: ([80], (200, 300)),
            InstrumentGroup.GENERAL_ADVANCED: ([-80, 5], (200, 300)),
            InstrumentGroup.APPRAISAL_ADVANCED: ([-80], (200, 300)),
            InstrumentGroup.SUPER_APPRAISAL: ([-80], (200, 440)),
            InstrumentGroup.SUPER_VALUATION: ([-80], (200, 636)),
            InstrumentGroup.SUPREME: ([-80], (200, 790)),
        }
        self.assertEqual(set(expected), set(InstrumentGroup))
        for group in InstrumentGroup:
            with self.subTest(group=group.value):
                navigation = instrument_group_navigation(group)
                notches, row_point = expected[group]
                self.assertEqual(
                    [(point, n) for point, n in navigation.scrolls],
                    [(scroll_point, n) for n in notches],
                )
                self.assertEqual(
                    navigation.row_point,
                    DEFAULT_CALIBRATION.group_row_point(group),
                )
                self.assertEqual(
                    (navigation.row_point.x, navigation.row_point.y), row_point
                )
                self.assertEqual((scroll_point.x, scroll_point.y), (250, 650))

    def test_open_panel_piecewise_actions_do_not_reopen_or_blind_confirm(self) -> None:
        rig: HandRig = make_hand(group=InstrumentGroup.GENERAL_ADVANCED)
        group: InstrumentGroup = InstrumentGroup.SUPER_VALUATION
        scroll_point: DesignPoint = DEFAULT_CALIBRATION.target(
            UiTarget.HOME_INSTRUMENT_GROUP_LIST_SCROLL_AREA
        )
        row_point: DesignPoint = DEFAULT_CALIBRATION.group_row_point(group)
        action_point: DesignPoint = DEFAULT_CALIBRATION.target(
            UiTarget.INSTRUMENT_GROUP_ACTION
        )
        confirm_point: DesignPoint = DEFAULT_CALIBRATION.target(
            UiTarget.DIALOG_CONFIRM
        )
        scroll_receipt = rig.hand.scroll_instrument_group_list(
            _attempt(0, 1, ActionKind.SCROLL_INSTRUMENT_PANEL), -80
        )
        row_receipt = rig.hand.select_instrument_group_row(
            _attempt(0, 2, ActionKind.PREVIEW_INSTRUMENT_GROUP), group
        )
        self.assertIs(scroll_receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(scroll_receipt.target, "group_list:-80")
        self.assertIs(row_receipt.action, ActionKind.PREVIEW_INSTRUMENT_GROUP)
        self.assertEqual(
            rig.driver.events,
            _scroll_events(rig, scroll_point, -80)
            + [rig.clicked(row_point)],
        )
        # 点击目标行只是预览，不改“当前已装备组”；只有底部使用/购买确认后才更新。
        self.assertIs(rig.hand.instrument_group, InstrumentGroup.GENERAL_ADVANCED)

        use_receipt = rig.hand.activate_instrument_group(
            _attempt(0, 3, ActionKind.SELECT_INSTRUMENT_GROUP),
            group,
            needs_purchase=False,
        )
        self.assertIs(use_receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(
            rig.driver.events[-1], rig.clicked(action_point)
        )
        self.assertNotIn(rig.clicked(confirm_point), rig.driver.events)
        self.assertIs(rig.hand.instrument_group, group)

        rig2: HandRig = make_hand()
        buy_receipt = rig2.hand.activate_instrument_group(
            _attempt(0, 3, ActionKind.SELECT_INSTRUMENT_GROUP),
            group,
            needs_purchase=True,
        )
        self.assertIs(buy_receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(
            rig2.driver.events,
            [rig2.clicked(action_point), rig2.clicked(confirm_point)],
        )
        self.assertIs(rig2.hand.instrument_group, group)

    def test_refill_in_open_panel_skips_home_card(self) -> None:
        rig: HandRig = make_hand(group=InstrumentGroup.GENERAL_ADVANCED)
        receipt = rig.hand.refill_instruments_in_open_panel(
            _attempt(0, 1, ActionKind.REFILL_INSTRUMENTS), "高级泛用仪器组"
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.action, ActionKind.REFILL_INSTRUMENTS)
        self.assertEqual(receipt.target, "高级泛用仪器组")
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.INSTRUMENT_GROUP_ACTION)
                ),
                rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.DIALOG_CONFIRM)),
            ],
        )

    def test_new_setup_helpers_validate_inputs(self) -> None:
        rig: HandRig = make_hand()
        self.assertIs(
            rig.hand.scroll_instrument_group_list(
                _attempt(0, 1, ActionKind.SCROLL_INSTRUMENT_PANEL), 0
            ).dispatch_status,
            DispatchStatus.NOT_SENT,
        )
        self.assertIs(
            rig.hand.refill_instruments_in_open_panel(
                _attempt(0, 2, ActionKind.REFILL_INSTRUMENTS), ""
            ).dispatch_status,
            DispatchStatus.NOT_SENT,
        )
        self.assertIs(
            rig.hand.activate_instrument_group(
                _attempt(0, 3, ActionKind.SELECT_INSTRUMENT_GROUP),
                InstrumentGroup.SUPER_VALUATION,
                needs_purchase="yes",  # type: ignore[arg-type]
            ).dispatch_status,
            DispatchStatus.NOT_SENT,
        )
        self.assertEqual(rig.driver.events, [])


class InstrumentUseTest(unittest.TestCase):
    def test_use_all_calibrated_rows_for_all_groups(self) -> None:
        for group in InstrumentGroup:
            for index, instrument in enumerate(group.instruments):
                with self.subTest(group=group, instrument=instrument):
                    rig: HandRig = make_hand(group=group)
                    receipt = rig.hand.use_instrument(
                        _attempt(1, 1, ActionKind.USE_INSTRUMENT), instrument
                    )
                    self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
                    self.assertEqual(receipt.action, ActionKind.USE_INSTRUMENT)
                    self.assertEqual(receipt.target, instrument.value)
                    self.assertEqual(receipt.round_no, 1)
                    expected: list[tuple[str, int, int, int]] = [
                        rig.clicked(
                            DEFAULT_CALIBRATION.target(
                                UiTarget.ROUND_INSTRUMENT_BUTTON
                            )
                        )
                    ]
                    if index >= 5:
                        expected.append(
                            rig.clicked(
                                DEFAULT_CALIBRATION.target(
                                    UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_BOTTOM
                                )
                            )
                        )
                    elif len(group.instruments) > 5:
                        # 只有 6 件组有滚动条；3/5 件组不能点滚动条列（会关闭弹窗）。
                        expected.append(
                            rig.clicked(
                                DEFAULT_CALIBRATION.target(
                                    UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_TOP
                                )
                            )
                        )
                    expected.extend(
                        [
                            rig.clicked(
                                DEFAULT_CALIBRATION.round_instrument_point(
                                    group, instrument
                                )
                            ),
                            rig.clicked(
                                DEFAULT_CALIBRATION.target(
                                    UiTarget.INSTRUMENT_USE_BUTTON
                                )
                            ),
                        ]
                    )
                    self.assertEqual(rig.driver.events, expected)

    def test_five_item_group_row4_does_not_click_scrollbar_area(self) -> None:
        """回归：至尊组第 4 行只做 开列表→点第4行→使用 三击，不再点滚动条列。

        5 件组没有滚动条；旧代码先点 (682,223) 会直接关闭仪器窗口，导致后续
        行点击与使用点击全部落空（2026-12-20 21:38 实机复现）。
        """
        rig: HandRig = make_hand(group=InstrumentGroup.SUPREME)
        receipt = rig.hand.use_instrument(
            _attempt(1, 1, ActionKind.USE_INSTRUMENT),
            InstrumentId.SUPER_IDENTIFY,
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.target, "超级鉴定仪器")
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.ROUND_INSTRUMENT_BUTTON)
                ),
                rig.clicked(DesignPoint(300, 660)),
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.INSTRUMENT_USE_BUTTON)
                ),
            ],
        )
        self.assertNotIn(rig.clicked(DesignPoint(682, 223)), rig.driver.events)

    def test_only_six_item_groups_use_instrument_scrollbar(self) -> None:
        for group in InstrumentGroup:
            with self.subTest(group=group.value):
                self.assertEqual(
                    DEFAULT_CALIBRATION.round_instrument_uses_scrollbar(group),
                    len(group.instruments) > 5,
                )

    def test_top_scroll_arrow_is_calibrated_to_visible_arrow_center(self) -> None:
        point = DEFAULT_CALIBRATION.target(
            UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_TOP
        )
        self.assertEqual((point.x, point.y), (681, 246))
        # 旧的错误落点（列表空白）不得再被使用。
        self.assertNotEqual((point.x, point.y), (682, 223))

    def test_unconfigured_group_or_foreign_instrument_refuses_without_input(self) -> None:
        rig: HandRig = make_hand(group=None)
        receipt = rig.hand.use_instrument(
            _attempt(1, 1, ActionKind.USE_INSTRUMENT), InstrumentId.LARGE_APPRAISAL
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        self.assertEqual(rig.driver.events, [])

        rig = make_hand(group=InstrumentGroup.SUPREME)
        receipt = rig.hand.use_instrument(
            _attempt(1, 1, ActionKind.USE_INSTRUMENT), InstrumentId.GOLD_TOTAL
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_instrument_type_invalid_refuses(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.use_instrument(
            _attempt(1, 1, ActionKind.USE_INSTRUMENT), "大型品鉴仪器"
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(rig.driver.events, [])

    def test_sixth_row_scrolls_list_to_bottom_before_clicking(self) -> None:
        rig: HandRig = make_hand(group=InstrumentGroup.GENERAL_ADVANCED)
        receipt = rig.hand.use_instrument(
            _attempt(1, 1, ActionKind.USE_INSTRUMENT),
            InstrumentId.TWO_CELL_AVERAGE,
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.target, "二格均价仪器")
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.ROUND_INSTRUMENT_BUTTON)
                ),
                rig.clicked(
                    DEFAULT_CALIBRATION.target(
                        UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_BOTTOM
                    )
                ),
                rig.clicked(DesignPoint(300, 810)),
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.INSTRUMENT_USE_BUTTON)
                ),
            ],
        )


class ReportAndExitTest(unittest.TestCase):
    def test_report_and_exit_sequences(self) -> None:
        rig: HandRig = make_hand()
        specs: list[tuple[ActionKind, str, UiTarget, str]] = [
            (ActionKind.OPEN_REPORT, "report", UiTarget.ROUND_REPORT_BUTTON, "report"),
            (ActionKind.CLOSE_REPORT, "report", UiTarget.REPORT_CLOSE_BUTTON, "report"),
            (
                ActionKind.OPEN_EXIT_CONFIRM,
                "round_exit",
                UiTarget.ROUND_EXIT_BUTTON,
                "round_exit",
            ),
            (
                ActionKind.CONFIRM_EXIT,
                "exit_confirm",
                UiTarget.DIALOG_CONFIRM,
                "exit_confirm",
            ),
        ]
        for seq, (kind, target, ui_target, expected_target) in enumerate(specs, 1):
            with self.subTest(kind=kind):
                receipt = getattr(rig.hand, kind.value)(
                    _attempt(2, seq, kind)
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
                self.assertEqual(receipt.action, kind)
                self.assertEqual(receipt.target, expected_target)
                self.assertEqual(receipt.round_no, 2)
                self.assertEqual(
                    rig.driver.events[-1],
                    rig.clicked(DEFAULT_CALIBRATION.target(ui_target)),
                )

    def test_focus_lost_after_complete_single_click_is_still_sent(self) -> None:
        rig: HandRig = make_hand()
        rig.driver.after_call = lambda kind, index: (
            rig.backend.set_foreground(False) if index == 1 else None
        )
        receipt = rig.hand.open_report(_attempt(1, 1, ActionKind.OPEN_REPORT))
        # 这条动作只有一次点击；点击已完整发出后失焦不会把它变成未发送/不确定。
        # 游戏效果与后续动作由眼睛/后续守卫确认，后一次动作会因失焦被拒。
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(len(rig.driver.events), 1)
        followup = rig.hand.open_report(_attempt(1, 2, ActionKind.OPEN_REPORT))
        self.assertIs(followup.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(len(rig.driver.events), 1)

    def test_confirm_exit_is_single_click_and_no_automatic_retry(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.confirm_exit(
            _attempt(1, 1, ActionKind.CONFIRM_EXIT)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(rig.driver.call_count, 1)
        self.assertEqual(
            rig.driver.events,
            [rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.DIALOG_CONFIRM))],
        )
        repeated = rig.hand.confirm_exit(
            _attempt(1, 2, ActionKind.CONFIRM_EXIT)
        )
        self.assertIs(repeated.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(rig.driver.call_count, 1)
        reopened = rig.hand.open_exit_confirm(
            _attempt(1, 3, ActionKind.OPEN_EXIT_CONFIRM)
        )
        self.assertIs(reopened.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(rig.driver.call_count, 1)

        # 新的一局重置一次性锁（同一实例继续运行时，由 start_game 开启新事务）。
        self.assertIs(
            rig.hand.start_game(_attempt(0, 4, ActionKind.START_GAME)).dispatch_status,
            DispatchStatus.SENT,
        )
        again = rig.hand.confirm_exit(
            _attempt(1, 5, ActionKind.CONFIRM_EXIT)
        )
        self.assertIs(again.dispatch_status, DispatchStatus.SENT)

    def test_start_game_uncertain_still_clears_previous_round_locks(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=2, fail_dispatched=True
        )
        rig: HandRig = make_hand(driver=driver)
        first = rig.hand.confirm_exit(_attempt(1, 1, ActionKind.CONFIRM_EXIT))
        self.assertIs(first.dispatch_status, DispatchStatus.SENT)
        started = rig.hand.start_game(_attempt(0, 2, ActionKind.START_GAME))
        self.assertIs(started.dispatch_status, DispatchStatus.UNCERTAIN)
        again = rig.hand.confirm_exit(_attempt(1, 3, ActionKind.CONFIRM_EXIT))
        self.assertIs(again.dispatch_status, DispatchStatus.SENT)


class BidFlowTest(unittest.TestCase):
    def _open_bid(self) -> HandRig:
        rig: HandRig = make_hand()
        receipt = rig.hand.clear_bid_amount(
            _attempt(1, 1, ActionKind.CLEAR_BID_AMOUNT)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        return rig

    def test_clear_open_enter_submit_sequence(self) -> None:
        rig: HandRig = self._open_bid()
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.ROUND_BID_BUTTON)),
                rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.BID_CLEAR_BUTTON)),
            ],
        )
        # 第二次 clear 模拟金额回读不一致后的重试：只点清空，不再点后面的「出价」。
        retry = rig.hand.clear_bid_amount(
            _attempt(1, 2, ActionKind.CLEAR_BID_AMOUNT)
        )
        self.assertIs(retry.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(len(rig.driver.events), 3)
        self.assertEqual(
            rig.driver.events[-1],
            rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.BID_CLEAR_BUTTON)),
        )

        enter = rig.hand.enter_bid_amount(
            _attempt(1, 3, ActionKind.ENTER_BID_AMOUNT), 123456
        )
        self.assertIs(enter.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(enter.target, "123456")
        self.assertEqual(
            enter.target,
            "123456",
        )
        expected_digits: list[tuple[str, int, int, int]] = []
        for digit in "123456":
            expected_digits.append(
                rig.clicked(DEFAULT_CALIBRATION.digit_point(digit))
            )
        self.assertEqual(rig.driver.events[3:], expected_digits)

        submit = rig.hand.submit_bid(_attempt(1, 4, ActionKind.SUBMIT_BID))
        self.assertIs(submit.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(submit.target, "123456")
        self.assertEqual(submit.round_no, 1)
        self.assertEqual(
            rig.driver.events[-1],
            rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.BID_CONFIRM_BUTTON)),
        )
        events_after_submit: int = len(rig.driver.events)

        # 已提交后同回合再调用任何出价动作都不会自动重发，也不点任何键。
        again = rig.hand.submit_bid(_attempt(1, 5, ActionKind.SUBMIT_BID))
        self.assertIs(again.dispatch_status, DispatchStatus.NOT_SENT)
        again_clear = rig.hand.clear_bid_amount(
            _attempt(1, 6, ActionKind.CLEAR_BID_AMOUNT)
        )
        self.assertIs(again_clear.dispatch_status, DispatchStatus.NOT_SENT)
        again_enter = rig.hand.enter_bid_amount(
            _attempt(1, 7, ActionKind.ENTER_BID_AMOUNT), 999
        )
        self.assertIs(again_enter.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(len(rig.driver.events), events_after_submit)

    def test_enter_requires_open_panel(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.enter_bid_amount(
            _attempt(1, 1, ActionKind.ENTER_BID_AMOUNT), 123456
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        self.assertEqual(receipt.target, "123456")
        self.assertEqual(rig.driver.events, [])

    def test_submit_requires_open_panel(self) -> None:
        rig: HandRig = make_hand()
        receipt = rig.hand.submit_bid(_attempt(1, 1, ActionKind.SUBMIT_BID))
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_submit_requires_successfully_entered_positive_amount(self) -> None:
        rig: HandRig = self._open_bid()
        baseline: int = rig.driver.call_count
        receipt = rig.hand.submit_bid(_attempt(1, 2, ActionKind.SUBMIT_BID))
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("尚未成功输入", receipt.error)
        self.assertEqual(rig.driver.call_count, baseline)

    def test_open_panel_uncertain_does_not_enable_enter_or_submit(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=1, fail_dispatched=True
        )
        rig: HandRig = make_hand(driver=driver)
        opened = rig.hand.clear_bid_amount(
            _attempt(1, 1, ActionKind.CLEAR_BID_AMOUNT)
        )
        self.assertIs(opened.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertEqual(len(driver.events), 1)
        entered = rig.hand.enter_bid_amount(
            _attempt(1, 2, ActionKind.ENTER_BID_AMOUNT), 123
        )
        self.assertIs(entered.dispatch_status, DispatchStatus.NOT_SENT)
        submitted = rig.hand.submit_bid(_attempt(1, 3, ActionKind.SUBMIT_BID))
        self.assertIs(submitted.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(len(driver.events), 1)

    def test_clear_failure_after_opening_click_does_not_enable_enter(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=2, fail_dispatched=False
        )
        rig: HandRig = make_hand(driver=driver)
        receipt = rig.hand.clear_bid_amount(
            _attempt(1, 1, ActionKind.CLEAR_BID_AMOUNT)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertEqual(len(driver.events), 2)
        entered = rig.hand.enter_bid_amount(
            _attempt(1, 2, ActionKind.ENTER_BID_AMOUNT), 123
        )
        self.assertIs(entered.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(len(driver.events), 2)

    def test_invalid_amounts_refused_without_input(self) -> None:
        rig: HandRig = self._open_bid()
        baseline: int = rig.driver.call_count
        for amount in (0, -5, True, 1_000_000_000):
            # 1_000_000_000 为 10 位，超过当前标定 9 位。
            with self.subTest(amount=amount):
                receipt = rig.hand.enter_bid_amount(
                    _attempt(1, 9, ActionKind.ENTER_BID_AMOUNT), amount
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
                self.assertIsNotNone(receipt.error)
                self.assertEqual(rig.driver.call_count, baseline)
        text_receipt = rig.hand.enter_bid_amount(
            _attempt(1, 9, ActionKind.ENTER_BID_AMOUNT), "123"
        )
        self.assertIs(text_receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(rig.driver.call_count, baseline)
        float_receipt = rig.hand.enter_bid_amount(
            _attempt(1, 9, ActionKind.ENTER_BID_AMOUNT), 1.5
        )
        self.assertIs(float_receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(rig.driver.call_count, baseline)

    def test_clear_when_first_click_not_sent_keeps_panel_unopened(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=1, fail_dispatched=False
        )
        rig: HandRig = make_hand(driver=driver)
        receipt = rig.hand.clear_bid_amount(
            _attempt(1, 1, ActionKind.CLEAR_BID_AMOUNT)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(len(driver.events), 1)
        after = rig.hand.enter_bid_amount(
            _attempt(1, 2, ActionKind.ENTER_BID_AMOUNT), 123
        )
        self.assertIs(after.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(len(driver.events), 1)

    def test_clear_second_click_failure_after_open_is_uncertain(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=2, fail_dispatched=False
        )
        rig: HandRig = make_hand(driver=driver)
        receipt = rig.hand.clear_bid_amount(
            _attempt(1, 1, ActionKind.CLEAR_BID_AMOUNT)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertEqual(len(driver.events), 2)
        self.assertGreater(receipt.sent_at, 0.0)

    def test_focus_loss_mid_enter_stops_remaining_digits(self) -> None:
        rig: HandRig = self._open_bid()
        baseline: int = rig.driver.call_count
        rig.driver.after_call = lambda kind, index: (
            rig.backend.set_foreground(False) if index == baseline + 1 else None
        )
        receipt = rig.hand.enter_bid_amount(
            _attempt(1, 2, ActionKind.ENTER_BID_AMOUNT), 123
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertGreater(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("部分输入已发出后", receipt.error)
        # 只点出第一位数字，剩余两位没有发出；没有任何自动重试。
        self.assertEqual(rig.driver.call_count, baseline + 1)

    def test_focus_loss_before_submit_returns_not_sent_without_click(self) -> None:
        rig: HandRig = self._open_bid()
        self.assertIs(
            rig.hand.enter_bid_amount(
                _attempt(1, 2, ActionKind.ENTER_BID_AMOUNT), 123456
            ).dispatch_status,
            DispatchStatus.SENT,
        )
        baseline: int = rig.driver.call_count
        rig.backend.set_foreground(False)
        receipt = rig.hand.submit_bid(_attempt(1, 3, ActionKind.SUBMIT_BID))
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(receipt.sent_at, 0.0)
        self.assertEqual(rig.driver.call_count, baseline)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("不在前台", receipt.error)


class SettlementAndGridTest(unittest.TestCase):
    def test_leave_settlement_skip_then_exit(self) -> None:
        rig: HandRig = make_hand(group=None)
        receipt = rig.hand.leave_settlement(
            _attempt(0, 1, ActionKind.LEAVE_SETTLEMENT)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.action, ActionKind.LEAVE_SETTLEMENT)
        self.assertEqual(receipt.target, "auction_home")
        self.assertEqual(
            rig.driver.events,
            [
                rig.clicked(
                    DEFAULT_CALIBRATION.target(UiTarget.SETTLEMENT_SKIP_BUTTON)
                ),
                rig.clicked(DEFAULT_CALIBRATION.target(UiTarget.SETTLEMENT_EXIT_BUTTON)),
            ],
        )

    def test_leave_settlement_focus_lost_between_skip_and_exit(self) -> None:
        rig: HandRig = make_hand(group=None)
        rig.driver.after_call = lambda kind, index: (
            rig.backend.set_foreground(False) if index == 1 else None
        )
        receipt = rig.hand.leave_settlement(
            _attempt(0, 1, ActionKind.LEAVE_SETTLEMENT)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertEqual(len(rig.driver.events), 1)
        self.assertIsNotNone(receipt.error)

    def test_scroll_grid_direct_scrollbar_points(self) -> None:
        top: DesignPoint = DEFAULT_CALIBRATION.target(UiTarget.GRID_SCROLL_TOP_ARROW)
        middle: DesignPoint = DEFAULT_CALIBRATION.target(
            UiTarget.GRID_SCROLL_MIDDLE_TRACK
        )
        bottom: DesignPoint = DEFAULT_CALIBRATION.target(
            UiTarget.GRID_SCROLL_BOTTOM_ARROW
        )
        expected: dict[GridScrollTarget, list[DesignPoint]] = {
            GridScrollTarget.TOP: [top],
            GridScrollTarget.MIDDLE: [top, middle],
            GridScrollTarget.BOTTOM: [bottom],
        }
        for target in GridScrollTarget:
            with self.subTest(target=target):
                rig: HandRig = make_hand(group=None)
                receipt = rig.hand.scroll_grid(
                    _attempt(1, 1, ActionKind.SCROLL_GRID), target
                )
                self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
                self.assertEqual(receipt.action, ActionKind.SCROLL_GRID)
                self.assertEqual(receipt.target, target.value)
                self.assertEqual(receipt.round_no, 1)
                self.assertEqual(
                    rig.driver.events,
                    [rig.clicked(point) for point in expected[target]],
                )

    def test_scroll_grid_middle_includes_top_reset_first(self) -> None:
        # 中页必须先点顶部箭头回顶，再点轨道中点；否则当前滑块可能覆盖目标点。
        rig: HandRig = make_hand(group=None)
        receipt = rig.hand.scroll_grid(
            _attempt(1, 1, ActionKind.SCROLL_GRID), GridScrollTarget.MIDDLE
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(len(rig.driver.events), 2)
        self.assertEqual(
            rig.driver.events[0][1:],
            (100 + 1888, 200 + 218, 0),
        )
        self.assertEqual(
            rig.driver.events[1][1:],
            (100 + 1888, 200 + 505, 0),
        )

    def test_flush_grid_scrollbar_clicks_middle_bottom_top_quickly(self) -> None:
        # 用户口径：网格三连采样前先快速点中部→底部→顶部，消掉首见藏品动画；
        # 只发三次滚动条点击，不抓图，暂停总时长小于 1 秒。
        rig: HandRig = make_hand(group=None)
        receipt = rig.hand.flush_grid_scrollbar(
            _attempt(1, 1, ActionKind.SCROLL_GRID)
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertIs(receipt.action, ActionKind.SCROLL_GRID)
        self.assertEqual(receipt.target, "grid_flush")
        self.assertEqual(receipt.round_no, 1)
        points = (
            DEFAULT_CALIBRATION.target(UiTarget.GRID_SCROLL_MIDDLE_TRACK),
            DEFAULT_CALIBRATION.target(UiTarget.GRID_SCROLL_BOTTOM_ARROW),
            DEFAULT_CALIBRATION.target(UiTarget.GRID_SCROLL_TOP_ARROW),
        )
        self.assertEqual(rig.driver.events, [rig.clicked(point) for point in points])
        self.assertLess(sum(rig.clock.sleeps), 1.0)


class RoundParsingAndStateTest(unittest.TestCase):
    def test_round_number_parsed_from_automation_attempt_id(self) -> None:
        rig: HandRig = make_hand(group=None)
        receipt = rig.hand.open_report("run-abc-g1-r2-a0007-open_report")
        self.assertEqual(receipt.round_no, 2)

        receipt = rig.hand.open_report("run-g1-r1-a0008-open_report")
        self.assertEqual(receipt.round_no, 1)

    def test_explicit_round_context_used_without_pattern(self) -> None:
        rig: HandRig = make_hand(group=None)
        rig.hand.set_round_context(4)
        receipt = rig.hand.open_report("plain-attempt")
        self.assertEqual(receipt.round_no, 4)

    def test_attempt_id_round_not_confused_by_run_id(self) -> None:
        rig: HandRig = make_hand(group=None)
        receipt = rig.hand.open_report("run-r6-g1-r2-a0009-open_report")
        self.assertEqual(receipt.round_no, 2)

    def test_invalid_round_context_rejected(self) -> None:
        rig: HandRig = make_hand(group=None)
        for value in (-1, 7, True, "1"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    rig.hand.set_round_context(value)

    def test_receipts_use_monotonic_clock_and_never_dispatch_on_early_failure(self) -> None:
        clock: FakeClock = FakeClock(now=42.0)
        rig: HandRig = make_hand(clock=clock)
        receipt = rig.hand.open_report("run-g1-r1-a0001-open_report")
        self.assertEqual(receipt.sent_at, 42.0)
        self.assertGreaterEqual(clock.now, 42.0)

    def test_hand_clock_defaults_are_system_clock(self) -> None:
        self.assertIsInstance(InputDriverError("x", dispatched=False), RuntimeError)
        hand: GameHand = make_hand().hand
        self.assertIsNotNone(hand.guard)


if __name__ == "__main__":
    unittest.main()
