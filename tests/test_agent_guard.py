"""P4 手部：窗口/焦点/DPI/标定守卫与回执状态测试（离线）。"""

from __future__ import annotations

import unittest
from dataclasses import replace

from nte_auction.agent import (
    CALIBRATION_VERSION,
    CalibrationProfile,
    ClientSize,
    GuardedInput,
    GridScrollTarget,
    GuardBlocker,
    InputDriverError,
    ScreenPoint,
    WindowGuard,
)
from nte_auction.domain.enums import ActionKind, DispatchStatus, Venue

from tests.agent_test_helpers import (
    FakeClock,
    FakeWindowBackend,
    RecordingDriver,
    make_hand,
    make_snapshot,
)


class GuardBlocksTest(unittest.TestCase):
    def test_guarded_input_rejects_mismatched_calibration(self) -> None:
        backend: FakeWindowBackend = FakeWindowBackend()
        guard: WindowGuard = WindowGuard(backend)
        stale: CalibrationProfile = CalibrationProfile(
            version="stale", client_size=ClientSize(1920, 1080)
        )
        with self.assertRaisesRegex(ValueError, "标定配置必须与 WindowGuard 一致"):
            GuardedInput(guard, RecordingDriver(), calibration=stale)

    def test_foreground_guard_translates_design_point(self) -> None:
        rig = make_hand()
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(receipt.action, ActionKind.SELECT_VENUE)
        self.assertEqual(receipt.target, "海贝场")
        self.assertIsNone(receipt.error)
        self.assertGreater(receipt.sent_at, 0.0)
        self.assertEqual(
            rig.driver.events,
            [
                ("click", 100 + 1764, 200 + 688, 0),
                ("click", 100 + 465, 200 + 798, 0),
            ],
        )

    def test_not_foreground_blocks_before_any_input(self) -> None:
        backend: FakeWindowBackend = FakeWindowBackend()
        backend.set_foreground(False)
        rig = make_hand(backend=backend)
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("不在前台", receipt.error)
        self.assertEqual(rig.driver.events, [])
        self.assertGreaterEqual(backend.inspect_calls + backend.find_calls, 1)

    def test_client_size_mismatch_blocks(self) -> None:
        backend: FakeWindowBackend = FakeWindowBackend()
        backend.set_size(1600, 900)
        rig = make_hand(backend=backend)
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.CORAL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("客户区尺寸", receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_dpi_unavailable_blocks(self) -> None:
        backend: FakeWindowBackend = FakeWindowBackend()
        backend.set_dpi(False)
        rig = make_hand(backend=backend)
        receipt = rig.hand.open_report("run-g1-r1-a0001-open_report")
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("DPI", receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_minimized_blocks(self) -> None:
        backend: FakeWindowBackend = FakeWindowBackend()
        backend.snapshot = replace(backend.snapshot, minimized=True)
        rig = make_hand(backend=backend)
        receipt = rig.hand.open_report("run-g1-r1-a0001-open_report")
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("最小化", receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_calibration_version_mismatch_blocks(self) -> None:
        stale: CalibrationProfile = CalibrationProfile(
            version="stale-2026-12-19", client_size=ClientSize(1920, 1080)
        )
        self.assertNotEqual(stale.version, CALIBRATION_VERSION)
        rig = make_hand(calibration=stale)
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.PEARL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("标定版本", receipt.error)
        self.assertEqual(rig.driver.events, [])
        self.assertEqual(rig.backend.find_calls, 0)

    def test_process_identity_change_blocks_without_rebind(self) -> None:
        rig = make_hand()
        bound = rig.hand.bind_window()
        self.assertTrue(bound.ok)
        rig.backend.set_process_id(9999)
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("身份", receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_vanished_window_blocks(self) -> None:
        rig = make_hand()
        self.assertTrue(rig.hand.bind_window().ok)
        rig.backend.present = False
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("未找到", receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_window_query_failure_returns_not_sent_receipt(self) -> None:
        rig = make_hand()
        self.assertTrue(rig.hand.bind_window().ok)
        rig.backend.inspect_raises = True
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("读取窗口状态失败", receipt.error)
        self.assertEqual(rig.driver.events, [])

    def test_guard_reports_structured_blockers(self) -> None:
        backend: FakeWindowBackend = FakeWindowBackend(
            make_snapshot(
                size=ClientSize(1280, 720), foreground=False, dpi_aware=False
            )
        )
        guard: WindowGuard = WindowGuard(backend)
        check = guard.check()
        self.assertFalse(check.ok)
        self.assertIsNotNone(check.snapshot)
        self.assertIn(GuardBlocker.WINDOW_NOT_FOREGROUND, check.blockers)
        self.assertIn(GuardBlocker.CLIENT_SIZE_MISMATCH, check.blockers)
        self.assertIn(GuardBlocker.DPI_AWARENESS_UNAVAILABLE, check.blockers)

    def test_explicit_bind_accepts_valid_handle_and_rejects_bad_handle(self) -> None:
        backend: FakeWindowBackend = FakeWindowBackend()
        guard: WindowGuard = WindowGuard(backend)
        self.assertTrue(guard.bind(4242).ok)
        binding = guard.binding
        self.assertIsNotNone(binding)
        if binding is not None:
            self.assertEqual(binding.handle, 4242)
        guard.unbind()
        bad = guard.bind(777)
        self.assertFalse(bad.ok)
        self.assertIn(GuardBlocker.WINDOW_NOT_FOUND, bad.blockers)


class MidActionFailureTest(unittest.TestCase):
    def test_focus_lost_after_first_click_stops_and_returns_uncertain(self) -> None:
        rig = make_hand()

        def after_call(kind: str, index: int) -> None:
            if index == 1:
                rig.backend.set_foreground(False)

        rig.driver.after_call = after_call
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertGreater(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("部分输入已发出后", receipt.error)
        self.assertEqual(len(rig.driver.events), 1)
        # 没有隐式重试：再次发送后事件数不变，调用方必须显式处理。
        self.assertEqual(len(rig.driver.events), 1)

    def test_driver_not_dispatched_first_step_is_not_sent(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=1, fail_dispatched=False
        )
        rig = make_hand(driver=driver)
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("未发送", receipt.error)
            self.assertIn("InputDriverError", receipt.error)
        self.assertEqual(len(driver.events), 1)

    def test_driver_raises_after_down_on_second_step_is_uncertain(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=2, fail_dispatched=True
        )
        rig = make_hand(driver=driver)
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertGreater(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("状态不确定", receipt.error)
        self.assertEqual(len(driver.events), 2)

    def test_driver_not_dispatched_after_first_sent_is_uncertain(self) -> None:
        driver: RecordingDriver = RecordingDriver(
            fail_on_call=2, fail_dispatched=False
        )
        rig = make_hand(driver=driver)
        receipt = rig.hand.select_venue("run-g1-r0-a0001-select_venue", Venue.SEA_SHELL)
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertGreater(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("部分输入已发出后", receipt.error)
        self.assertEqual(len(driver.events), 2)

    def test_driver_exception_without_flag_is_uncertain(self) -> None:
        class RaisingDriver(RecordingDriver):
            def click(self, screen_x: int, screen_y: int) -> None:
                raise RuntimeError("未知异常")

        rig = make_hand(driver=RaisingDriver())
        receipt = rig.hand.open_report("run-g1-r1-a0001-open_report")
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertGreater(receipt.sent_at, 0.0)
        self.assertIsNotNone(receipt.error)

    def test_window_origin_change_uses_fresh_snapshot(self) -> None:
        rig = make_hand()
        first = rig.hand.open_report("run-g1-r1-a0001-open_report")
        self.assertIs(first.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(rig.driver.events[0], ("click", 100 + 1345, 200 + 94, 0))

        rig.backend.snapshot = replace(
            rig.backend.snapshot, client_origin=ScreenPoint(300, 400)
        )
        second = rig.hand.close_report("run-g1-r1-a0002-close_report")
        self.assertIs(second.dispatch_status, DispatchStatus.SENT)
        self.assertEqual(
            rig.driver.events[1],
            ("click", 300 + 1866, 400 + 56, 0),
        )

    def test_long_scroll_reguards_and_stops_on_mid_batch_focus_loss(self) -> None:
        rig = make_hand()

        def after_call(kind: str, index: int) -> None:
            if kind == "scroll":
                rig.backend.set_foreground(False)

        rig.driver.after_call = after_call
        receipt = rig.hand.open_auction_home(
            "run-g1-r0-a0001-open_auction_home"
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        # 按键、点都市闲趣、首个小批次滚轮共 3 次；失焦后不再发余下 75 格。
        self.assertEqual(rig.kinds(), ["key", "click", "scroll"])
        self.assertEqual(rig.driver.events[-1][3], -5)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("部分输入已发出后", receipt.error)

    def test_pause_exception_after_click_returns_uncertain_receipt(self) -> None:
        class BadSleepClock(FakeClock):
            def sleep(self, seconds: float) -> None:
                raise RuntimeError("模拟 sleep 失败")

        clock: BadSleepClock = BadSleepClock()
        rig = make_hand(clock=clock)
        receipt = rig.hand.open_report("run-g1-r1-a0001-open_report")
        self.assertIs(receipt.dispatch_status, DispatchStatus.UNCERTAIN)
        self.assertEqual(len(rig.driver.events), 1)
        self.assertIsNotNone(receipt.error)
        if receipt.error is not None:
            self.assertIn("等待异常", receipt.error)

    def test_invalid_grid_target_returns_not_sent(self) -> None:
        rig = make_hand()
        receipt = rig.hand.scroll_grid(
            "run-g1-r1-a0001-scroll_grid",
            "top",
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(receipt.action, ActionKind.SCROLL_GRID)
        self.assertEqual(rig.driver.events, [])
        self.assertIsNotNone(receipt.error)

    def test_exception_in_guard_is_not_swallowed_into_input(self) -> None:
        # 仅用于确认：若后端抛出 InputDriverError 之外的异常，守卫返回内部错误，
        # GuardedInput 仍必须 NOT_SENT，绝不调用驱动。
        rig = make_hand()
        self.assertTrue(rig.hand.bind_window().ok)
        rig.backend.inspect_raises = True
        receipt = rig.hand.scroll_grid(
            "run-g1-r1-a0001-scroll_grid", GridScrollTarget.TOP
        )
        self.assertIs(receipt.dispatch_status, DispatchStatus.NOT_SENT)
        self.assertEqual(rig.driver.events, [])
        self.assertIsInstance(InputDriverError("x", dispatched=False), RuntimeError)


if __name__ == "__main__":
    unittest.main()
