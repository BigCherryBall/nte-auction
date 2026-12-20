"""P7 实时准备编排：真实夹具小区域 OCR + 脚本化手，验证单面板/先补全/顺序。"""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile

from nte_auction.app.live_setup import LiveSetupController, classify_panel_action
from nte_auction.automation.ports import SetupPreparation
from nte_auction.domain.actions import ActionKind, DispatchStatus, InputReceipt
from nte_auction.domain.enums import (
    InstrumentGroup,
    InstrumentId,
    RunEndReason,
    RunStatus,
    Venue,
)
from nte_auction.models.bidding import AssistantRole
from nte_auction.perception.frame import Frame
from nte_auction.perception.hud import ReadOnlyInterpreter
from nte_auction.perception.observe import (
    FrameObservation,
    observe_frame,
)
from nte_auction.perception.quick_probe import (
    GROUP_TARGET_LABEL_QUICK_REGIONS,
    preview_rows_match_group,
    quick_panel_preview_rows,
    quick_panel_texts,
)
from nte_auction.perception.textutil import compact_text

from tests.automation_test_helpers import (
    DEFAULT_TEST_TIMING,
    FakeAuctionWorld,
    make_config,
    make_engine,
    make_ledger,
    make_setup_observation,
)
from tests.perception_fixture_support import load_fixture_frame

FIXTURES: Path = Path(__file__).resolve().parent / "fixtures"
P7_EXTRA: Path = FIXTURES / "p7_extra"
P4_EXTRA: Path = FIXTURES / "p4_extra"

_IMAGES: dict[str, Path] = {
    "home_old_unsupported": P7_EXTRA / "超估流程-主页旧组.png",
    "panel_partial_old": P7_EXTRA / "超估流程-旧组部分使用弹层.png",
    "home_after_refill": P7_EXTRA / "超估流程-补全后主页.png",
    "panel_top": P7_EXTRA / "超估流程-补全后弹层顶部.png",
    "panel_bottom": P7_EXTRA / "超估流程-弹层滚到底.png",
    "panel_selected_super_valuation": P7_EXTRA / "超估流程-已选超级估值.png",
    "home_super_valuation": P7_EXTRA / "超估流程-最终主页超级估值.png",
    "home_general": P4_EXTRA / "拍卖主界面-已装备高级泛用.png",
    "home_no_group": P4_EXTRA / "拍卖主界面-无仪器组.png",
    "panel_partial_general": P4_EXTRA / "拍卖主界面-仪器组部分使用.png",
    "panel_top_basic": P4_EXTRA / "拍卖主界面-仪器组弹层-顶部.png",
    "panel_bottom_old": P4_EXTRA / "拍卖主界面-仪器组弹层-底部.png",
    "panel_selected_general": P4_EXTRA / "拍卖主界面-仪器组弹层-高级泛用已选.png",
}

_FRAMES: dict[str, Frame] = {}
_OBSERVATIONS: dict[str, FrameObservation] = {}
_INTERPRETER: ReadOnlyInterpreter | None = None


def _interpreter() -> ReadOnlyInterpreter:
    global _INTERPRETER
    if _INTERPRETER is None:
        _INTERPRETER = ReadOnlyInterpreter()
    return _INTERPRETER


def _frame(name: str) -> Frame:
    frame: Frame | None = _FRAMES.get(name)
    if frame is None:
        frame = load_fixture_frame(_IMAGES[name])
        _FRAMES[name] = frame
    return frame


def _full_observation(name: str) -> FrameObservation:
    obs: FrameObservation | None = _OBSERVATIONS.get(name)
    if obs is None:
        obs = observe_frame(_frame(name), _interpreter())
        _OBSERVATIONS[name] = obs
    return obs


class _ManualClock:
    def __init__(self, *, sleep_seconds: float = 0.25) -> None:
        self.now: float = 1000.0
        self.sleep_seconds = sleep_seconds
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += max(seconds, self.sleep_seconds)

    def utc_now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class _ScriptedSetupObserver:
    """``capture_stable`` 返回当前状态对应真实截图；``observe`` 返回缓存整页读数。"""

    last_error: str | None

    def __init__(self, initial_state: str) -> None:
        self.state: str = initial_state
        self.current: str = initial_state
        self.capture_calls: int = 0
        self.observe_calls: int = 0
        self.last_error = None

    def set_state(self, state: str) -> None:
        self.current = state

    def observe(self, *, frame_id: int, batch_id: int) -> FrameObservation | None:
        self.observe_calls += 1
        obs: FrameObservation = _full_observation(self.current)
        return replace(
            obs,
            frame=replace(obs.frame, frame_id=frame_id, batch_id=batch_id),
        )

    def capture_stable(
        self,
        *,
        frame_id: int,
        batch_id: int,
        roi: tuple[int, int, int, int] | None = None,
    ) -> Frame | None:
        self.capture_calls += 1
        return replace(
            _frame(self.current), frame_id=frame_id, batch_id=batch_id
        )


class _ScriptedSetupHand:
    """按真实按钮/滚动语义推进观察器状态，并记录输入序列与回执。"""

    def __init__(self, observer: _ScriptedSetupObserver, clock: _ManualClock) -> None:
        self.observer = observer
        self.clock = clock
        self.calls: list[tuple[object, ...]] = []
        self.receipts: list[InputReceipt] = []
        self.first_open_state: str = "panel_top"
        self.after_refill_home: str = "home_after_refill"
        self.second_open_state: str = "panel_top"
        self.bottom_state: str = "panel_bottom"
        self.selected_state: str = "panel_selected_super_valuation"
        self.final_home: str = "home_super_valuation"
        self.close_home: str = "home_general"
        self.refuse_scroll: bool = False
        self.refuse_preview_change: bool = False
        self._open_count: int = 0
        self._after_refill: bool = False

    def _receipt(
        self,
        attempt_id: str,
        kind: ActionKind,
        target: str,
        status: DispatchStatus = DispatchStatus.SENT,
    ) -> InputReceipt:
        receipt = InputReceipt(
            attempt_id=attempt_id,
            action=kind,
            target=target,
            round_no=0,
            dispatch_status=status,
            sent_at=self.clock.monotonic() if status is not DispatchStatus.NOT_SENT else 0.0,
            error="模拟未发送" if status is DispatchStatus.NOT_SENT else None,
        )
        self.receipts.append(receipt)
        return receipt

    def open_instrument_panel(self, attempt_id: str) -> InputReceipt:
        self.calls.append(("open",))
        self._open_count += 1
        self.observer.set_state(
            self.second_open_state
            if self._after_refill or self._open_count > 1
            else self.first_open_state
        )
        return self._receipt(attempt_id, ActionKind.OPEN_INSTRUMENT_PANEL, "instrument_panel")

    def refill_instruments_in_open_panel(
        self, attempt_id: str, group_label: str
    ) -> InputReceipt:
        self.calls.append(("refill", group_label))
        self._after_refill = True
        self.observer.set_state(self.after_refill_home)
        return self._receipt(attempt_id, ActionKind.REFILL_INSTRUMENTS, group_label)

    def scroll_instrument_group_list(
        self, attempt_id: str, notches: int
    ) -> InputReceipt:
        self.calls.append(("scroll", notches))
        target = f"group_list:{notches}"
        if self.refuse_scroll:
            return self._receipt(
                attempt_id,
                ActionKind.SCROLL_INSTRUMENT_PANEL,
                target,
                DispatchStatus.NOT_SENT,
            )
        if notches == -80:
            self.observer.set_state(self.bottom_state)
        return self._receipt(attempt_id, ActionKind.SCROLL_INSTRUMENT_PANEL, target)

    def select_instrument_group_row(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        self.calls.append(("row", group.value))
        if not self.refuse_preview_change:
            self.observer.set_state(self.selected_state)
        return self._receipt(
            attempt_id, ActionKind.PREVIEW_INSTRUMENT_GROUP, group.value
        )

    def activate_instrument_group(
        self,
        attempt_id: str,
        group: InstrumentGroup,
        *,
        needs_purchase: bool,
    ) -> InputReceipt:
        self.calls.append(("activate", group.value, needs_purchase))
        self.observer.set_state(self.final_home)
        return self._receipt(attempt_id, ActionKind.SELECT_INSTRUMENT_GROUP, group.value)

    def close_instrument_panel(self, attempt_id: str) -> InputReceipt:
        self.calls.append(("close",))
        self.observer.set_state(self.close_home)
        return self._receipt(
            attempt_id, ActionKind.CLOSE_INSTRUMENT_PANEL, "instrument_panel_close"
        )


def _config(
    group: InstrumentGroup = InstrumentGroup.SUPER_VALUATION,
    *,
    assistant: AssistantRole = AssistantRole.XIAOZHI,
    venue: Venue = Venue.PEARL,
    required_min_assets: int = 0,
):
    return make_config(
        instrument_group=group,
        assistant=assistant,
        venue=venue,
        required_min_assets=required_min_assets,
        timing=replace(DEFAULT_TEST_TIMING, observation_timeout_seconds=30.0),
    )


class _SetupRig:
    def __init__(self, initial_state: str, *, sleep_seconds: float = 0.25) -> None:
        self.clock = _ManualClock(sleep_seconds=sleep_seconds)
        self.observer = _ScriptedSetupObserver(initial_state)
        self.hand = _ScriptedSetupHand(self.observer, self.clock)
        self.controller = LiveSetupController(
            hand=self.hand,
            observer=self.observer,
            interpreter=_interpreter(),
            clock=self.clock,
            run_id="setup-test",
        )


class LiveSetupControllerTests(unittest.TestCase):
    def test_fast_flow_refills_current_then_switches_super_valuation(self) -> None:
        rig = _SetupRig("home_old_unsupported")
        rig.hand.first_open_state = "panel_partial_old"
        rig.hand.second_open_state = "panel_top"
        rig.hand.after_refill_home = "home_after_refill"
        rig.hand.bottom_state = "panel_bottom"
        rig.hand.selected_state = "panel_selected_super_valuation"
        rig.hand.final_home = "home_super_valuation"
        result: SetupPreparation = rig.controller.prepare(_config())
        self.assertIsNone(result.error)
        self.assertIsNotNone(result.setup)
        if result.setup is not None:
            self.assertIs(result.setup.venue, Venue.PEARL)
            self.assertIs(result.setup.assistant, AssistantRole.XIAOZHI)
            self.assertIs(result.setup.instrument_group, InstrumentGroup.SUPER_VALUATION)
            self.assertEqual(
                result.setup.available_instrument_ids,
                InstrumentGroup.SUPER_VALUATION.instruments,
            )
            self.assertFalse(result.setup.needs_refill)
            self.assertEqual(result.setup.assets, 221_761_143)  # 初始主页 OCR 读数
        # 一次补全当前旧组 → 一次重开面板 → 滚到底 → 点目标行 → 购买并使用+确认。
        self.assertEqual(
            rig.hand.calls,
            [
                ("open",),
                ("refill", "中级价值仪器组"),
                ("open",),
                ("scroll", -80),
                ("row", "超级估值仪器组"),
                ("activate", "超级估值仪器组", True),
            ],
        )
        self.assertEqual(
            [r.action for r in result.receipts],
            [
                ActionKind.REFILL_INSTRUMENTS,
                ActionKind.PREVIEW_INSTRUMENT_GROUP,
                ActionKind.SELECT_INSTRUMENT_GROUP,
            ],
        )
        self.assertEqual(
            [r.target for r in result.receipts],
            ["中级价值仪器组", "超级估值仪器组", "超级估值仪器组"],
        )
        self.assertTrue(all(r.dispatch_status is DispatchStatus.SENT for r in result.receipts))
        self.assertNotIn(("close",), rig.hand.calls)
        self.assertEqual(rig.observer.observe_calls, 1)

    def test_current_target_complete_only_opens_checks_and_closes_once(self) -> None:
        rig = _SetupRig("home_general")
        rig.hand.first_open_state = "panel_top_basic"
        rig.hand.close_home = "home_general"
        config = _config(InstrumentGroup.GENERAL_ADVANCED)
        result = rig.controller.prepare(config)
        self.assertIsNone(result.error)
        self.assertEqual(result.receipts, ())
        self.assertEqual(rig.hand.calls, [("open",), ("close",)])
        self.assertIsNotNone(result.setup)
        if result.setup is not None:
            self.assertIs(result.setup.instrument_group, InstrumentGroup.GENERAL_ADVANCED)
            self.assertEqual(
                result.setup.available_instrument_ids,
                InstrumentGroup.GENERAL_ADVANCED.instruments,
            )

    def test_refill_same_target_reopens_only_to_confirm_no_duplicate_refill(self) -> None:
        rig = _SetupRig("home_general")
        rig.hand.first_open_state = "panel_partial_general"
        rig.hand.second_open_state = "panel_top_basic"
        rig.hand.after_refill_home = "home_general"
        rig.hand.close_home = "home_general"
        result = rig.controller.prepare(_config(InstrumentGroup.GENERAL_ADVANCED))
        self.assertIsNone(result.error)
        self.assertEqual(
            rig.hand.calls,
            [("open",), ("refill", "高级泛用仪器组"), ("open",), ("close",)],
        )
        self.assertEqual(
            [r.action for r in result.receipts], [ActionKind.REFILL_INSTRUMENTS]
        )
        self.assertNotIn("scroll", [call[0] for call in rig.hand.calls])

    def test_scroll_not_sent_stops_before_row_click_and_cleans_panel(self) -> None:
        rig = _SetupRig("home_no_group")
        rig.hand.first_open_state = "panel_top_basic"
        rig.hand.close_home = "home_no_group"
        rig.hand.refuse_scroll = True
        result = rig.controller.prepare(
            _config(InstrumentGroup.SUPER_APPRAISAL, venue=Venue.SEA_SHELL)
        )
        self.assertIsNotNone(result.error)
        self.assertIn("滚动", result.error or "")
        self.assertNotIn("row", [call[0] for call in rig.hand.calls])
        self.assertNotIn("activate", [call[0] for call in rig.hand.calls])
        self.assertEqual(rig.hand.calls[-1], ("close",))
        self.assertEqual(result.receipts, ())

    def test_preview_mismatch_refuses_use_and_closes_panel(self) -> None:
        rig = _SetupRig("home_no_group", sleep_seconds=1.0)
        rig.hand.first_open_state = "panel_top_basic"
        rig.hand.bottom_state = "panel_bottom"
        rig.hand.refuse_preview_change = True
        rig.hand.close_home = "home_no_group"
        result = rig.controller.prepare(
            _config(InstrumentGroup.SUPER_APPRAISAL, venue=Venue.SEA_SHELL)
        )
        self.assertIsNotNone(result.error)
        self.assertIn("预览", result.error or "")
        self.assertNotIn("activate", [call[0] for call in rig.hand.calls])
        self.assertEqual(rig.hand.calls[-1], ("close",))

    def test_role_mismatch_returns_setup_without_any_input(self) -> None:
        rig = _SetupRig("home_general")
        result = rig.controller.prepare(
            _config(InstrumentGroup.GENERAL_ADVANCED, assistant=AssistantRole.ADLER)
        )
        self.assertIsNone(result.error)
        self.assertEqual(result.receipts, ())
        self.assertEqual(rig.hand.calls, [])
        self.assertEqual(rig.observer.observe_calls, 1)
        self.assertIsNotNone(result.setup)
        if result.setup is not None:
            self.assertIs(result.setup.assistant, AssistantRole.XIAOZHI)


class SetupQuickProbeFixtureTests(unittest.TestCase):
    def test_target_label_regions_on_real_bottom_top_and_selected_frames(self) -> None:
        cases: tuple[tuple[str, InstrumentGroup], ...] = (
            ("panel_top", InstrumentGroup.GENERAL_BASIC),
            ("panel_bottom_old", InstrumentGroup.APPRAISAL_ADVANCED),
            ("panel_bottom_old", InstrumentGroup.SUPER_APPRAISAL),
            ("panel_bottom_old", InstrumentGroup.SUPER_VALUATION),
            ("panel_bottom_old", InstrumentGroup.SUPREME),
            ("panel_bottom", InstrumentGroup.SUPER_VALUATION),
            ("panel_selected_super_valuation", InstrumentGroup.SUPER_VALUATION),
        )
        for state, group in cases:
            with self.subTest(state=state, group=group.value):
                image = _frame(state).image
                region = GROUP_TARGET_LABEL_QUICK_REGIONS[group]
                text = compact_text(_interpreter().read_region(image, region))
                self.assertIn(group.value, text)

    def test_preview_row_fingerprints_identify_groups_on_real_frames(self) -> None:
        top = quick_panel_preview_rows(_frame("panel_top").image, _interpreter())
        self.assertTrue(preview_rows_match_group(top, InstrumentGroup.GENERAL_BASIC))
        general = _frame("panel_selected_general").image
        rows = quick_panel_preview_rows(general, _interpreter())
        self.assertEqual(rows, InstrumentGroup.GENERAL_ADVANCED.instruments[:5])
        self.assertTrue(preview_rows_match_group(rows, InstrumentGroup.GENERAL_ADVANCED))
        self.assertFalse(preview_rows_match_group(rows, InstrumentGroup.APPRAISAL_ADVANCED))
        selected = _frame("panel_selected_super_valuation").image
        rows = quick_panel_preview_rows(selected, _interpreter())
        self.assertEqual(rows, InstrumentGroup.SUPER_VALUATION.instruments)
        self.assertTrue(preview_rows_match_group(rows, InstrumentGroup.SUPER_VALUATION))
        self.assertFalse(preview_rows_match_group(rows, InstrumentGroup.SUPER_APPRAISAL))
        self.assertFalse(preview_rows_match_group(rows, InstrumentGroup.SUPREME))

    def test_panel_action_classification(self) -> None:
        self.assertEqual(classify_panel_action("5000一龍补全"), "refill")
        self.assertEqual(classify_panel_action("1000一键补全"), "refill")
        self.assertEqual(classify_panel_action("🌞2,000购买并使用"), "purchase")
        self.assertEqual(classify_panel_action("150,000购买并使用"), "purchase")
        self.assertEqual(classify_panel_action("使用"), "use")
        self.assertIsNone(classify_panel_action(""))
        self.assertIsNone(classify_panel_action("5000"))
        self.assertIsNone(classify_panel_action("已达上限"))


class _StaticPreparer:
    def __init__(self, builder) -> None:  # type: ignore[no-untyped-def]
        self.builder = builder
        self.calls: list[object] = []

    def prepare(self, config, checkpoint=None):  # type: ignore[no-untyped-def]
        self.calls.append(config)
        return self.builder(config, checkpoint)


def _engine_receipt(
    attempt_id: str, kind: ActionKind, target: str
) -> InputReceipt:
    return InputReceipt(
        attempt_id=attempt_id,
        action=kind,
        target=target,
        round_no=0,
        dispatch_status=DispatchStatus.SENT,
        sent_at=101.0,
    )


class EngineLivePrepIntegrationTests(unittest.TestCase):
    """中枢接入 SetupPreparationPort 后的成功/失败/停止语义（不碰游戏）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_success_emits_receipts_and_skips_generic_setup_hand_calls(self) -> None:
        config = make_config(max_games=1)
        world = FakeAuctionWorld(config)
        refill = _engine_receipt(
            "prep-g0-r0-a0001-refill_instruments",
            ActionKind.REFILL_INSTRUMENTS,
            "高级泛用仪器组",
        )
        select = _engine_receipt(
            "prep-g0-r0-a0002-select_instrument_group",
            ActionKind.SELECT_INSTRUMENT_GROUP,
            config.instrument_group.value,
        )
        preparer = _StaticPreparer(
            lambda cfg, _cp: SetupPreparation(
                setup=make_setup_observation(cfg),
                receipts=(refill, select),
            )
        )
        engine = make_engine(
            world, make_ledger(self._tmp.name), setup_preparer=preparer
        )
        outcome = engine.run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.saved_games, 1)
        self.assertEqual(len(preparer.calls), 1)
        self.assertNotIn("refill_instruments", world.hand_calls)
        self.assertNotIn("select_instrument_group", world.hand_calls)
        self.assertIn("start_game", world.hand_calls)
        messages = [event.message for event in engine.events()]
        self.assertTrue(any("refill_instruments" in m for m in messages))
        self.assertTrue(any("select_instrument_group" in m for m in messages))
        self.assertTrue(any("实时准备完成" in m for m in messages))

    def test_role_mismatch_stops_before_start_game(self) -> None:
        config = make_config(max_games=1, assistant=AssistantRole.XIAOZHI)
        world = FakeAuctionWorld(config)
        preparer = _StaticPreparer(
            lambda cfg, _cp: SetupPreparation(
                setup=replace(
                    make_setup_observation(cfg), assistant=AssistantRole.ADLER
                )
            )
        )
        outcome = make_engine(
            world, make_ledger(self._tmp.name), setup_preparer=preparer
        ).run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.ROLE_MISMATCH)
        self.assertNotIn("start_game", world.hand_calls)
        self.assertEqual(world.saved_records, [])

    def test_preparer_error_emits_receipts_then_aborts_without_retry(self) -> None:
        config = make_config(max_games=1)
        world = FakeAuctionWorld(config)
        failed_refill = _engine_receipt(
            "prep-g0-r0-a0001-refill_instruments",
            ActionKind.REFILL_INSTRUMENTS,
            "高级泛用仪器组",
        )
        preparer = _StaticPreparer(
            lambda _cfg, _cp: SetupPreparation(
                setup=None,
                receipts=(failed_refill,),
                error="补全后未确认回到主页；不重复补全",
            )
        )
        engine = make_engine(
            world, make_ledger(self._tmp.name), setup_preparer=preparer
        )
        outcome = engine.run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.SETUP_FAILED)
        self.assertIn("补全后未确认回到主页", outcome.message)
        self.assertNotIn("refill_instruments", world.hand_calls)
        self.assertNotIn("start_game", world.hand_calls)
        self.assertTrue(
            any("refill_instruments" in event.message for event in engine.events())
        )

    def test_incomplete_available_instruments_aborts_before_start_game(self) -> None:
        config = make_config(max_games=1)
        world = FakeAuctionWorld(config)
        incomplete = InstrumentGroup.GENERAL_ADVANCED.instruments[:-1]
        preparer = _StaticPreparer(
            lambda cfg, _cp: SetupPreparation(
                setup=replace(
                    make_setup_observation(cfg),
                    available_instrument_ids=incomplete,
                )
            )
        )
        outcome = make_engine(
            world, make_ledger(self._tmp.name), setup_preparer=preparer
        ).run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.SETUP_FAILED)
        self.assertIn("全部仪器可用", outcome.message)
        self.assertNotIn("start_game", world.hand_calls)

    def test_stop_during_prepare_propagates_as_stopped(self) -> None:
        config = make_config(max_games=1)
        world = FakeAuctionWorld(config)

        def stop_then_checkpoint(_cfg, checkpoint):  # type: ignore[no-untyped-def]
            assert checkpoint is not None
            assert world.stop_token is not None
            world.stop_token.request()
            checkpoint()
            raise AssertionError("checkpoint 应立即抛出停止信号")

        preparer = _StaticPreparer(stop_then_checkpoint)
        outcome = make_engine(
            world, make_ledger(self._tmp.name), setup_preparer=preparer
        ).run()
        self.assertIs(outcome.status, RunStatus.STOPPED)
        self.assertNotIn("start_game", world.hand_calls)


if __name__ == "__main__":
    unittest.main()
