"""P7 真实眼睛编排测试：真实截图读数 + 注入观察器/检查手，不触碰游戏。"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from nte_auction.agent.layout import GridScrollTarget
from nte_auction.app.live_context import LiveRoundContext
from nte_auction.app.live_eye import (
    GameEye,
    _assess_grid_stability,
    _mean_abs_image_difference,
)
from nte_auction.automation.time_budget import SystemClock
from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import (
    ActionKind,
    DispatchStatus,
    InstrumentGroup,
    InstrumentId,
    PageKind,
)
from nte_auction.models.bidding import AssistantRole
from nte_auction.perception.hud import ReadOnlyInterpreter
from nte_auction.perception.observe import FrameObservation, observe_frame
from tests.perception_fixture_support import load_fixture_frame

FIXTURES: Path = Path(__file__).resolve().parent / "fixtures"


class _ManualClock:
    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def utc_now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


def _clone(observation: FrameObservation, frame_id: int, batch_id: int) -> FrameObservation:
    return replace(
        observation,
        frame=replace(observation.frame, frame_id=frame_id, batch_id=batch_id),
    )


class _SequenceObserver:
    """按脚本返回预读取的真实截图观测；记录 (frame_id, batch_id)。"""

    last_error: str | None

    def __init__(self, items: list[FrameObservation]) -> None:
        self.items = list(items)
        self.calls: list[tuple[int, int]] = []
        self.rois: list[tuple[int, int, int, int] | None] = []
        self.last_error = None

    def observe(self, *, frame_id: int, batch_id: int) -> FrameObservation | None:
        self.calls.append((frame_id, batch_id))
        if not self.items:
            self.last_error = "脚本已耗尽"
            return None
        return _clone(self.items.pop(0), frame_id, batch_id)

    def capture_stable(
        self,
        *,
        frame_id: int,
        batch_id: int,
        roi: tuple[int, int, int, int] | None = None,
    ):
        self.calls.append((frame_id, batch_id))
        self.rois.append(roi)
        if not self.items:
            self.last_error = "脚本已耗尽"
            return None
        return _clone(self.items.pop(0), frame_id, batch_id).frame


class _EmptyObserver:
    last_error: str | None

    def __init__(self, message: str = "抓屏失败") -> None:
        self.last_error = message

    def observe(self, *, frame_id: int, batch_id: int) -> FrameObservation | None:
        return None

    def capture_stable(
        self,
        *,
        frame_id: int,
        batch_id: int,
        roi: tuple[int, int, int, int] | None = None,
    ):
        return None


class _InspectionHand:
    """仅实现 GameEye 使用的 3 个只读编排动作。"""

    def __init__(
        self,
        *,
        scroll_status: DispatchStatus = DispatchStatus.SENT,
    ) -> None:
        self.scroll_status = scroll_status
        self.calls: list[tuple[str, str]] = []

    def _receipt(
        self, kind: ActionKind, target: str, status: DispatchStatus
    ) -> InputReceipt:
        return InputReceipt(
            attempt_id=f"eye-{len(self.calls)}",
            action=kind,
            target=target,
            round_no=0,
            dispatch_status=status,
            sent_at=1.0 if status is not DispatchStatus.NOT_SENT else 0.0,
            error="refused" if status is DispatchStatus.NOT_SENT else None,
        )

    def scroll_grid(
        self, attempt_id: str, target: GridScrollTarget
    ) -> InputReceipt:
        self.calls.append(("scroll_grid", target.value))
        return self._receipt(ActionKind.SCROLL_GRID, target.value, self.scroll_status)

    def flush_grid_scrollbar(self, attempt_id: str) -> InputReceipt:
        self.calls.append(("flush_grid", "grid_flush"))
        return self._receipt(
            ActionKind.SCROLL_GRID, "grid_flush", self.scroll_status
        )

    def skip_settlement_animation(self, attempt_id: str) -> InputReceipt:
        self.calls.append(("skip_settle", attempt_id))
        return self._receipt(
            ActionKind.SKIP_SETTLEMENT_ANIMATION,
            "settlement_skip",
            self.scroll_status,
        )


class LiveEyeTests(unittest.TestCase):
    observations: dict[str, FrameObservation]

    @classmethod
    def setUpClass(cls) -> None:
        interpreter = ReadOnlyInterpreter()
        grid_fixtures: dict[str, str] = {
            "new_shot/网格-中.png": "p7_extra/固定切片-回合-中.png",
            "new_shot/结算-网格-中.png": "p7_extra/固定切片-结算-中.png",
        }

        def load(relative: str) -> FrameObservation:
            path = FIXTURES / grid_fixtures.get(relative, relative)
            return observe_frame(load_fixture_frame(path), interpreter)

        cls.observations = {
            "home_general": load("p4_extra/拍卖主界面-已装备高级泛用.png"),
            "round_top": load("new_shot/网格-顶.png"),
            "round_middle": load("new_shot/网格-中.png"),
            "round_bottom": load("new_shot/网格-底.png"),
            "settle_top": load("new_shot/结算-网格-顶.png"),
            "settle_middle": load("new_shot/结算-网格-中.png"),
            "settle_bottom": load("new_shot/结算-网格-底.png"),
            "settle_animating": load("p4_extra/拍卖结算-动画中.png"),
            "bid_123456": load("p4_extra/拍卖局内-出价面板-已输入123456.png"),
            "round_used_identify": load("p7_extra/局内-实际卡片大型鉴定.png"),
        }

    def _eye(
        self,
        items: list[FrameObservation] | None = None,
        *,
        hand: _InspectionHand | None = None,
        context: LiveRoundContext | None = None,
        expected_group: InstrumentGroup = InstrumentGroup.GENERAL_ADVANCED,
        observer: object | None = None,
        clock: object | None = None,
        grid_debug_dir: Path | None = None,
    ) -> tuple[GameEye, _InspectionHand, _SequenceObserver | None]:
        actual_hand: _InspectionHand = hand if hand is not None else _InspectionHand()
        actual_observer = (
            observer
            if observer is not None
            else _SequenceObserver(items if items is not None else [])
        )
        eye = GameEye(
            hand=actual_hand,
            clock=clock if clock is not None else SystemClock(),  # type: ignore[arg-type]
            expected_group=expected_group,
            context=context if context is not None else LiveRoundContext(),
            observer=actual_observer,
            run_id="test-run",
            grid_debug_dir=grid_debug_dir,
        )
        return eye, actual_hand, actual_observer

    def test_read_round_uses_real_fixtures_and_sent_instrument_context(self) -> None:
        context = LiveRoundContext()
        context.note_instrument_sent(
            1, InstrumentId.SUPER_IDENTIFY, "test-run-g1-r1-a1-use_instrument"
        )
        eye, hand, observer = self._eye(
            [
                self.observations["round_top"],
                self.observations["round_top"],
                self.observations["round_middle"],
                self.observations["round_bottom"],
            ],
            context=context,
        )
        observation = eye.read_round()
        self.assertIsNotNone(observation)
        if observation is not None:
            self.assertEqual(observation.round_no, 1)
            self.assertEqual(len(observation.grid), 17)
            self.assertEqual(observation.system_estimate, 165996)
            self.assertEqual(observation.buff.value, "天黑了")
            self.assertIs(
                observation.used_instrument_this_round, InstrumentId.SUPER_IDENTIFY
            )
            self.assertEqual(observation.assistant, AssistantRole.UNKNOWN)
            self.assertEqual(
                [p.name for p in observation.players if p.is_myself],
                ["爱愿妖精"],
            )
        self.assertEqual(
            [name for name, _ in hand.calls],
            ["flush_grid", "scroll_grid", "scroll_grid", "scroll_grid", "scroll_grid"],
        )
        self.assertEqual(
            hand.calls,
            [
                ("flush_grid", "grid_flush"),
                ("scroll_grid", "grid_top"),
                ("scroll_grid", "grid_middle"),
                ("scroll_grid", "grid_bottom"),
                ("scroll_grid", "grid_top"),
            ],
        )
        assert observer is not None
        grid_calls = observer.calls[-3:]
        self.assertEqual(len({batch for _frame, batch in grid_calls}), 1)
        self.assertEqual(len({frame for frame, _batch in grid_calls}), 3)
        self.assertEqual(observer.rois, [(1313, 212, 1879, 776)] * 3)
        self.assertIsNone(eye.last_error)

    def test_read_round_after_home_sample_passes_assistant_into_players(self) -> None:
        home = self.observations["home_general"]
        eye, hand, _obs = self._eye(
            [
                home,
                self.observations["round_top"],
                self.observations["round_top"],
                self.observations["round_middle"],
                self.observations["round_bottom"],
            ]
        )
        page = eye.sample_page()
        self.assertIs(page.page, PageKind.AUCTION_HOME)
        observation = eye.read_round()
        self.assertIsNotNone(observation)
        if observation is not None:
            myself = [p for p in observation.players if p.is_myself]
            self.assertEqual(len(myself), 1)
            self.assertIs(myself[0].assistant, AssistantRole.XIAOZHI)
            self.assertIsNone(observation.used_instrument_this_round)
        self.assertEqual(
            [name for name, _ in hand.calls],
            ["flush_grid", "scroll_grid", "scroll_grid", "scroll_grid", "scroll_grid"],
        )

    def test_read_round_page_unknown_returns_none_without_scroll(self) -> None:
        eye, hand, _obs = self._eye([self.observations["home_general"]])
        self.assertIsNone(eye.read_round())
        self.assertEqual(hand.calls, [])
        self.assertIsNotNone(eye.last_error)

    def test_debug_mode_saves_grid_only_samples_and_stitched_canvas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            debug_dir: Path = Path(tmp) / "debug_grid"
            eye, _hand, _obs = self._eye(
                [
                    self.observations["round_top"],
                    self.observations["round_top"],
                    self.observations["round_middle"],
                    self.observations["round_bottom"],
                ],
                grid_debug_dir=debug_dir,
            )
            self.assertIsNotNone(eye.read_round())
            directories: list[Path] = [p for p in debug_dir.iterdir() if p.is_dir()]
            self.assertEqual(len(directories), 1)
            target: Path = directories[0]
            self.assertEqual(
                {p.name for p in target.iterdir()},
                {
                    "01_top_grid.png",
                    "02_middle_grid.png",
                    "03_bottom_grid.png",
                    "stitched.png",
                    "meta.json",
                },
            )
            with Image.open(target / "stitched.png") as stitched:
                self.assertEqual(stitched.size, (566, 1409))
            for name in ("01_top_grid.png", "02_middle_grid.png", "03_bottom_grid.png"):
                with Image.open(target / name) as sample:
                    self.assertEqual(sample.size, (566, 564))
            meta = json.loads((target / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["sample_box"], [1313, 212, 1879, 776])
            self.assertEqual(meta["stitched_box"], [1313, 212, 1879, 1621])
            self.assertEqual(meta["round_no"], 1)
            self.assertTrue(meta["complete"])
            self.assertTrue(meta["verified"])
            self.assertEqual(len(meta["pages"]), 3)
            self.assertEqual(
                [page["role"] for page in meta["pages"]],
                ["top", "middle", "bottom"],
            )
            self.assertEqual(
                [page["sampled_rows"] for page in meta["pages"]],
                [list(range(0, 8)), list(range(8, 18)), list(range(18, 25))],
            )

    def test_observer_failure_sample_page_is_untrusted_unknown(self) -> None:
        eye, hand, _obs = self._eye(observer=_EmptyObserver("抓屏失败：窗口最小化"))
        page = eye.sample_page()
        self.assertIs(page.page, PageKind.UNKNOWN)
        self.assertFalse(page.stable)
        self.assertFalse(page.foreground)
        self.assertFalse(page.window_ok)
        self.assertIn("抓屏失败", eye.last_error or "")
        self.assertEqual(hand.calls, [])

    def test_round_page_cache_avoids_duplicate_ocr_and_expires(self) -> None:
        clock = _ManualClock()
        eye, hand, observer = self._eye(
            [
                self.observations["round_top"],
                self.observations["round_top"],
                self.observations["round_middle"],
                self.observations["round_bottom"],
            ],
            clock=clock,
        )
        assert observer is not None
        first = eye.sample_page()
        second = eye.sample_page()
        self.assertEqual(first, second)
        self.assertEqual(len(observer.calls), 1)
        # read_round 复用刚观察到的回合页；只抓取顶/中/底三页，不再额外初读。
        observation = eye.read_round()
        self.assertIsNotNone(observation)
        self.assertEqual(len(observer.calls), 4)
        assert observation is not None
        self.assertEqual(observation.round_no, 1)
        self.assertEqual(
            hand.calls,
            [
                ("flush_grid", "grid_flush"),
                ("scroll_grid", "grid_top"),
                ("scroll_grid", "grid_middle"),
                ("scroll_grid", "grid_bottom"),
                ("scroll_grid", "grid_top"),
            ],
        )
        # 完成后短时间内 sample_page 可直接复用（同一回合；无新输入）。
        third = eye.sample_page()
        self.assertEqual(third.round_no, 1)
        self.assertEqual(len(observer.calls), 4)
        # 超过 TTL 必须重新抓屏。
        clock.now += 10.0
        eye.sample_page()
        self.assertEqual(len(observer.calls), 5)

    def test_own_scroll_and_amount_read_invalidate_page_cache(self) -> None:
        clock = _ManualClock()
        eye, _hand, observer = self._eye(
            [
                self.observations["round_top"],
                self.observations["round_top"],
                self.observations["round_middle"],
                self.observations["round_bottom"],
                self.observations["bid_123456"],
            ],
            clock=clock,
        )
        assert observer is not None
        eye.sample_page()
        self.assertIsNotNone(eye.read_round())
        self.assertEqual(len(observer.calls), 4)
        # 金额回读前主动失效缓存；即使刚读完网格也必须重新观察出价面板。
        amount = eye.read_bid_amount()
        self.assertIsNotNone(amount)
        self.assertEqual(len(observer.calls), 5)

    def test_read_bid_amount_reads_exact_fixture_amount(self) -> None:
        eye, hand, _obs = self._eye([self.observations["bid_123456"]])
        amount = eye.read_bid_amount()
        self.assertIsNotNone(amount)
        if amount is not None:
            self.assertEqual(amount.amount, 123456)
            self.assertIs(amount.page, PageKind.AUCTION_ROUND)
            self.assertTrue(amount.is_trustworthy)
        self.assertEqual(hand.calls, [])

    def test_read_bid_amount_returns_none_on_non_bid_page(self) -> None:
        eye, _hand, _obs = self._eye([self.observations["home_general"]])
        self.assertIsNone(eye.read_bid_amount())

    def test_read_settlement_before_any_round_is_rejected(self) -> None:
        eye, hand, _obs = self._eye([self.observations["settle_top"]])
        self.assertIsNone(eye.read_settlement())
        self.assertIn("缺少上一回合", eye.last_error or "")
        self.assertEqual(hand.calls, [])

    def test_read_settlement_full_flow_with_overlay_fix(self) -> None:
        eye, hand, _obs = self._eye(
            [
                self.observations["round_top"],
                self.observations["round_top"],
                self.observations["round_middle"],
                self.observations["round_bottom"],
                self.observations["settle_top"],
                self.observations["settle_top"],
                self.observations["settle_middle"],
                self.observations["settle_bottom"],
            ]
        )
        round_observation = eye.read_round()
        self.assertIsNotNone(round_observation)
        settlement = eye.read_settlement()
        self.assertIsNotNone(settlement)
        if settlement is not None:
            self.assertEqual(len(settlement.final_grid), 57)
            self.assertEqual(settlement.actual_value, 12_984_511)
            self.assertEqual(settlement.deal_price, 5_200_000)
            self.assertEqual(settlement.winner_name, "爱愿妖精")
            self.assertEqual(settlement.result.value, "self_won")
        self.assertEqual(
            [name for name, _ in hand.calls],
            ["flush_grid", "scroll_grid", "scroll_grid", "scroll_grid", "scroll_grid"]
            * 2,
        )
        self.assertIsNone(eye.last_error)

    def test_read_settlement_skips_animation_when_hud_is_incomplete(self) -> None:
        # 动画中的真实 HUD 缺 bonus；先点击“跳过动画”，随后必须重新读到完整 HUD。
        # skip 后重新观察到的 HUD 必须与随后采集的三页网格属于同一结算画面；
        # 这里用与三页同局的结算-网格-顶帧验证，不混用另一局的 HUD。
        eye, hand, _obs = self._eye(
            [
                self.observations["round_top"],
                self.observations["round_top"],
                self.observations["round_middle"],
                self.observations["round_bottom"],
                self.observations["settle_animating"],
                self.observations["settle_top"],
                self.observations["settle_top"],
                self.observations["settle_middle"],
                self.observations["settle_bottom"],
            ]
        )
        self.assertIsNotNone(eye.read_round())
        settlement = eye.read_settlement()
        self.assertIsNotNone(settlement)
        if settlement is not None:
            self.assertEqual(settlement.actual_value, 12_984_511)
            self.assertEqual(len(settlement.final_grid), 57)
        self.assertEqual(
            [name for name, _ in hand.calls],
            [
                "flush_grid",
                "scroll_grid",
                "scroll_grid",
                "scroll_grid",
                "scroll_grid",
                "skip_settle",
                "flush_grid",
                "scroll_grid",
                "scroll_grid",
                "scroll_grid",
                "scroll_grid",
            ],
        )
        # 成功的运行会保留最初“动画 HUD 不完整→跳过”的诊断；它不代表最终失败。
        self.assertIn("bonus", eye.last_error or "")

    def test_read_settlement_ignores_optional_assistant_issue(self) -> None:
        # P7 实机：结算卡显示的是胜者帮手，可能是仅图标/生僻字的角色（如「浔」）；
        # assistant 不是 SettlementObservation 字段，不得因此跳过或否定完整结算。
        top = self.observations["settle_top"]
        assert top.read.settlement_hud is not None
        hud = replace(
            top.read.settlement_hud,
            assistant=AssistantRole.UNKNOWN,
            issues=("assistant: 未读到",),
        )
        optional_issue_top = replace(
            top, read=replace(top.read, settlement_hud=hud)
        )
        eye, hand, _obs = self._eye(
            [
                self.observations["round_top"],
                self.observations["round_top"],
                self.observations["round_middle"],
                self.observations["round_bottom"],
                optional_issue_top,
                optional_issue_top,
                self.observations["settle_middle"],
                self.observations["settle_bottom"],
            ]
        )
        self.assertIsNotNone(eye.read_round())
        settlement = eye.read_settlement()
        self.assertIsNotNone(settlement)
        if settlement is not None:
            self.assertEqual(settlement.actual_value, 12_984_511)
            self.assertEqual(len(settlement.final_grid), 57)
        self.assertNotIn("skip_settle", [name for name, _ in hand.calls])
        self.assertEqual(
            [name for name, _ in hand.calls],
            ["flush_grid", "scroll_grid", "scroll_grid", "scroll_grid", "scroll_grid"]
            * 2,
        )

    def test_read_round_waits_for_estimate_without_scrolling(self) -> None:
        # P7 实机：回合刚出现时当前估价还在滚数/未读出，system_estimate=0。
        # 此时不得先滚动三页再对账失败，应短暂等待重读 HUD；两次都未就绪则返回 None。
        top = self.observations["round_top"]
        assert top.read.round_hud is not None
        no_estimate = replace(
            top,
            read=replace(
                top.read,
                round_hud=replace(top.read.round_hud, system_estimate=0),
                issues=("system_estimate: 未读到",),
            ),
        )
        eye, hand, observer = self._eye([no_estimate, no_estimate])
        self.assertIsNone(eye.read_round())
        self.assertEqual(hand.calls, [])
        self.assertIsNotNone(observer)
        self.assertEqual(len(observer.calls), 2)
        self.assertIn("system_estimate", eye.last_error or "")

    def test_read_round_rejects_screen_instrument_mismatch_before_scrolling(self) -> None:
        # 实机 game3：请求大型尺寸，但列表记住了上次滚动位置，点击命中大型鉴定；
        # 屏幕卡片是唯一可信的“实际用了什么”，不一致必须 fail-closed 且不扫网格。
        context = LiveRoundContext()
        context.note_instrument_sent(
            1, InstrumentId.LARGE_SIZE, "test-run-g1-r1-a1-use_instrument"
        )
        eye, hand, _obs = self._eye(
            [self.observations["round_used_identify"]], context=context
        )
        self.assertIsNone(eye.read_round())
        self.assertEqual(hand.calls, [])
        self.assertIn("仪器卡", eye.last_error or "")
        self.assertIn("大型鉴定仪器", eye.last_error or "")


class GridOutlineShimmerStabilityTests(unittest.TestCase):
    """真实轮廓微光帧不应被误判为“页面还在滚动”。"""

    @classmethod
    def setUpClass(cls) -> None:
        extra: Path = FIXTURES / "p7_extra"
        cls.top_before = Image.open(extra / "实测-轮廓微光-网格-顶-前.png").convert("RGB")
        cls.top_after = Image.open(extra / "实测-轮廓微光-网格-顶-后.png").convert("RGB")
        cls.middle_before = Image.open(
            extra / "实测-轮廓微光-网格-中-前.png"
        ).convert("RGB")
        cls.middle_after = Image.open(
            extra / "实测-轮廓微光-网格-中-后.png"
        ).convert("RGB")
        cls.cross_round_before = Image.open(
            extra / "实测-异回合相近-网格-中-前.png"
        ).convert("RGB")
        cls.cross_round_after = Image.open(
            extra / "实测-异回合相近-网格-中-后.png"
        ).convert("RGB")

    def test_real_outline_shimmer_is_accepted_without_displacement(self) -> None:
        for before, after in (
            (self.top_before, self.top_after),
            (self.middle_before, self.middle_after),
        ):
            with self.subTest(size=before.size):
                raw: float = _mean_abs_image_difference(before, after)
                result = _assess_grid_stability(before, after)
                self.assertGreater(raw, 0.75)
                self.assertTrue(result.stable)
                self.assertTrue(result.tolerated_shimmer)
                self.assertIsNotNone(result.best_shift)
                self.assertIsNotNone(result.best_shift_mean_abs_diff)
                assert result.best_shift_mean_abs_diff is not None
                self.assertGreater(result.best_shift_mean_abs_diff, raw / 0.75)
                self.assertIsNotNone(result.edge_energy_fraction)
                self.assertIsNotNone(result.outside_edge_mad)
                assert result.edge_energy_fraction is not None
                assert result.outside_edge_mad is not None
                self.assertGreaterEqual(result.edge_energy_fraction, 0.90)
                self.assertLessEqual(result.outside_edge_mad, 0.20)
                # A/B 对调后“原位最优”的判据必须一致。
                reversed_result = _assess_grid_stability(after, before)
                self.assertEqual(reversed_result.stable, result.stable)

    def test_cross_round_pair_is_not_accepted_as_outline_shimmer(self) -> None:
        # 这组异回合帧原差仅约 1.5：仅凭“原差≤6 + 零位移最优”会误收；
        # 结构局域性必须把它拒绝（差异扩散到图案内部，不只是边界亮度）。
        result = _assess_grid_stability(
            self.cross_round_before, self.cross_round_after
        )
        assert result.best_shift_mean_abs_diff is not None
        assert result.edge_energy_fraction is not None
        assert result.outside_edge_mad is not None
        self.assertLessEqual(result.mean_abs_diff, 4.0)
        self.assertLessEqual(
            result.mean_abs_diff, result.best_shift_mean_abs_diff * 0.75
        )
        self.assertLess(result.edge_energy_fraction, 0.90)
        self.assertGreater(result.outside_edge_mad, 0.20)
        self.assertFalse(result.stable)
        self.assertFalse(result.tolerated_shimmer)

    def test_different_pages_are_not_accepted(self) -> None:
        result = _assess_grid_stability(self.top_before, self.middle_before)
        self.assertFalse(result.stable)
        self.assertFalse(result.tolerated_shimmer)
        self.assertGreater(result.mean_abs_diff, 8.0)


if __name__ == "__main__":
    unittest.main()
