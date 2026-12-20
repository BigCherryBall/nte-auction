"""P2 神经中枢端到端脚本化测试：仅使用假眼睛/手/模型/时钟/存储。"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from nte_auction.automation.action_ledger import JsonActionLedger
from nte_auction.automation.stop import StopToken
from nte_auction.domain.actions import ActionLedgerEntry, ActiveGameMarker
from nte_auction.domain.config import (
    ConditionRule,
    conditional_instrument,
    direct_instrument,
    no_instrument,
)
from nte_auction.domain.enums import (
    ActionKind,
    ActionLedgerStatus,
    ConditionKind,
    ExitStrategy,
    GameEndKind,
    InstrumentId,
    PageKind,
    RoundOutcome,
    RunEndReason,
    RunStatus,
)
from nte_auction.domain.observations import (
    PageObservation,
    PlayerLevelObservation,
    ReportObservation,
    RoundObservation,
)
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridShape
from nte_auction.models.valuation.contracts import Reliability

from tests.automation_test_helpers import (
    DEFAULT_TEST_TIMING,
    FakeAuctionWorld,
    make_bidding_output,
    make_config,
    make_engine,
    make_grid,
    make_ledger,
    make_pending_bid_entry,
    make_players,
    make_round_observation,
    make_setup_observation,
    make_settlement,
    make_valuation_output,
    ManualClock,
    SimulatedCrash,
)


class _StopOnConfirmPlanLedger(JsonActionLedger):
    """在确认退出意图落盘后立刻请求停止，模拟“落盘瞬间用户按停止”的竞态。"""

    _token: StopToken

    def __init__(self, path: Path, token: StopToken) -> None:
        super().__init__(path)
        self._token = token

    def plan(self, entry: ActionLedgerEntry) -> None:
        super().plan(entry)
        if entry.kind is ActionKind.CONFIRM_EXIT:
            self._token.request()


class AutomationEngineBasicsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def test_normal_game_bids_once_and_saves_settled_game(self) -> None:
        config = make_config(max_games=1)
        world = FakeAuctionWorld(config)
        engine = make_engine(world, self.ledger)
        outcome = engine.run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual(len(world.saved_records), 1)
        self.assertEqual(len(world.bidding_inputs), 1)
        self.assertEqual(len(world.valuation_inputs), 1)
        self.assertEqual(
            [call for call in world.hand_calls if call == "submit_bid"],
            ["submit_bid"],
        )
        self.assertEqual(
            [call for call in world.hand_calls if call == "enter_bid_amount"],
            ["enter_bid_amount"],
        )
        record = world.saved_records[0]
        self.assertEqual(record.rounds[0].final_bid_plan.final_bid, 500_000)
        self.assertEqual(record.rounds[0].final_snapshot.round_no, 1)
        self.assertEqual(record.rounds[0].outcome.value, "bid_confirmed")
        self.assertEqual(record.settlement.result.value, "other_won")
        self.assertEqual(engine.snapshot().status, RunStatus.COMPLETED)
        self.assertFalse(
            any(call in {"open_report", "close_report"} for call in world.hand_calls)
        )

    def test_two_games_in_one_run_and_next_game_rechecks_setup(self) -> None:
        config = make_config(max_games=2)
        world = FakeAuctionWorld(
            config,
            settlements=[make_settlement(), make_settlement()],
        )
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 2)
        self.assertEqual(world.hand_calls.count("start_game"), 2)
        self.assertEqual(world.hand_calls.count("leave_settlement"), 2)
        self.assertEqual(
            [record.game_index for record in world.saved_records], [1, 2]
        )
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertIsNone(self.ledger.active_game())

    def test_dark_game_passes_shared_contract_to_bidding_model(self) -> None:
        config = make_config()
        obs = make_round_observation(1, buff=FieldBuff.DARK)
        world = FakeAuctionWorld(config, rounds={1: obs})
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.bidding_inputs), 1)
        self.assertIs(world.bidding_inputs[0].buff, FieldBuff.DARK)
        self.assertIs(world.valuation_inputs[0].buff, FieldBuff.DARK)


class SetupAndReportTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def test_role_mismatch_stops_without_switching_role(self) -> None:
        from nte_auction.models.bidding import AssistantRole

        config = make_config()
        setup = replace(
            make_setup_observation(config),
            assistant=AssistantRole.HANIYA,
        )
        world = FakeAuctionWorld(config, setup=setup)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.ROLE_MISMATCH)
        self.assertEqual(world.hand_calls, [])

    def test_venue_and_group_are_selected_when_wrong_then_game_runs(self) -> None:
        from nte_auction.domain.enums import InstrumentGroup, Venue

        config = make_config(
            venue=Venue.CORAL,
            instrument_group=InstrumentGroup.APPRAISAL_ADVANCED,
        )
        wrong_group = InstrumentGroup.GENERAL_ADVANCED
        setup = replace(
            make_setup_observation(config),
            venue=Venue.PEARL,
            instrument_group=wrong_group,
            available_instrument_ids=wrong_group.instruments,
        )
        world = FakeAuctionWorld(config, setup=setup)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("select_venue"), 1)
        self.assertEqual(world.hand_calls.count("select_instrument_group"), 1)
        self.assertEqual(world.setup.venue, Venue.CORAL)
        self.assertEqual(
            world.setup.instrument_group, InstrumentGroup.APPRAISAL_ADVANCED
        )
        self.assertEqual(world.saved_records[0].config.venue, Venue.CORAL)

    def test_missing_instruments_are_refilled_once_before_game(self) -> None:
        from nte_auction.domain.enums import InstrumentGroup

        config = make_config(
            instrument_group=InstrumentGroup.APPRAISAL_ADVANCED
        )
        all_instruments = config.instrument_group.instruments
        setup = replace(
            make_setup_observation(config),
            available_instrument_ids=all_instruments[:-2],
        )
        world = FakeAuctionWorld(config, setup=setup)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("refill_instruments"), 1)
        self.assertEqual(
            set(world.setup.available_instrument_ids), set(all_instruments)
        )

    def test_insufficient_assets_for_config_fails_before_game(self) -> None:
        config = make_config(required_min_assets=2_000_000)
        world = FakeAuctionWorld(config)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.PREFLIGHT_FAILED)
        self.assertNotIn("start_game", world.hand_calls)

    def test_report_check_marks_level_zero_opponent_exited_before_bidding(self) -> None:
        config = make_config(report_check_enabled=True)
        report = ReportObservation(
            levels=(
                PlayerLevelObservation(0, 12),
                PlayerLevelObservation(1, 0),
                PlayerLevelObservation(2, 8),
                PlayerLevelObservation(3, 9),
            )
        )
        world = FakeAuctionWorld(config, report=report)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("open_report"), 1)
        self.assertEqual(world.hand_calls.count("close_report"), 1)
        bidding_input = world.bidding_inputs[0]
        self.assertTrue(bidding_input.players[1].has_exited)
        self.assertFalse(bidding_input.players[2].has_exited)
        round_record = world.saved_records[0].rounds[0]
        self.assertIsNotNone(round_record.report_check)
        assert round_record.report_check is not None
        self.assertTrue(round_record.report_check.performed)
        self.assertEqual(
            round_record.report_check.newly_exited_player_indices, (1,)
        )

    def test_report_check_is_skipped_when_time_budget_too_tight(self) -> None:
        timing = replace(
            DEFAULT_TEST_TIMING,
            round_time_budget_seconds=3.0,
            bid_reserve_seconds=2.0,
            report_check_budget_seconds=1.0,
        )
        config = make_config(report_check_enabled=True, timing=timing)
        report = ReportObservation(
            levels=(
                PlayerLevelObservation(0, 1),
                PlayerLevelObservation(1, 0),
                PlayerLevelObservation(2, 1),
                PlayerLevelObservation(3, 1),
            )
        )
        world = FakeAuctionWorld(config, report=report)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertNotIn("open_report", world.hand_calls)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        round_record = world.saved_records[0].rounds[0]
        self.assertIsNotNone(round_record.report_check)
        assert round_record.report_check is not None
        self.assertFalse(round_record.report_check.performed)
        self.assertEqual(
            round_record.report_check.skip_reason.value, "insufficient_time"
        )
        # 举报检查被跳过，但本轮仍正常提交出价。
        self.assertFalse(world.bidding_inputs[0].players[1].has_exited)

    def test_report_read_failure_still_closes_and_bids(self) -> None:
        config = make_config(report_check_enabled=True)
        world = FakeAuctionWorld(config, report=None)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("open_report"), 1)
        self.assertEqual(world.hand_calls.count("close_report"), 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        round_record = world.saved_records[0].rounds[0]
        assert round_record.report_check is not None
        self.assertFalse(round_record.report_check.performed)
        self.assertEqual(round_record.report_check.skip_reason.value, "read_failed")

    def test_report_exit_evidence_persists_across_rounds(self) -> None:
        config = make_config(report_check_enabled=True)
        positive = ReportObservation(
            levels=(
                PlayerLevelObservation(0, 5),
                PlayerLevelObservation(1, 5),
                PlayerLevelObservation(2, 5),
                PlayerLevelObservation(3, 5),
            )
        )
        round2_report = ReportObservation(
            levels=(
                PlayerLevelObservation(0, 5),
                PlayerLevelObservation(1, 0),
                PlayerLevelObservation(2, 5),
                PlayerLevelObservation(3, 5),
            )
        )
        round2 = make_round_observation(
            2,
            players=make_players(
                own_history=(500_000,),
                opponent_histories=((100_000,), (200_000,), (300_000,)),
            ),
        )
        round3 = make_round_observation(
            3,
            players=make_players(
                own_history=(500_000, 500_000),
                opponent_histories=(
                    (100_000, 100_000),
                    (200_000, 200_000),
                    (300_000, 300_000),
                ),
            ),
        )
        world = FakeAuctionWorld(
            config,
            rounds={1: make_round_observation(1), 2: round2, 3: round3},
            report=positive,
            reports_by_round={2: round2_report, 3: positive},
        )
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 1)
        self.assertEqual(len(world.bidding_inputs), 3)
        self.assertFalse(world.bidding_inputs[0].players[1].has_exited)
        self.assertTrue(world.bidding_inputs[1].players[1].has_exited)
        # R3 的历史出价和当轮举报都不再显示该玩家等级 0；仍必须保持已退出。
        self.assertTrue(world.bidding_inputs[2].players[1].has_exited)
        record = world.saved_records[0]
        self.assertEqual(
            record.rounds[1].report_check.newly_exited_player_indices, (1,)
        )
        self.assertEqual(
            record.rounds[2].report_check.newly_exited_player_indices, ()
        )


class InstrumentPolicyIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def test_condition_uses_previous_round_and_r1_defaults_to_fallback(self) -> None:
        a = InstrumentId.LARGE_APPRAISAL
        b = InstrumentId.LARGE_SIZE
        c = InstrumentId.LARGE_IDENTIFY
        d = InstrumentId.GOLD_TOTAL
        round1_policy = conditional_instrument(
            conditions=(
                ConditionRule(
                    kind=ConditionKind.SHAPE_EXISTS,
                    shapes=(GridShape(2, 2),),
                ),
            ),
            primary_order=(a,),
            fallback_order=(b,),
        )
        round2_policy = conditional_instrument(
            conditions=(
                ConditionRule(
                    kind=ConditionKind.TOTAL_CELLS_ABOVE,
                    threshold=5,
                ),
            ),
            primary_order=(c,),
            fallback_order=(d,),
        )
        policies = (
            round1_policy,
            round2_policy,
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        config = make_config(policies=policies)
        obs1 = make_round_observation(
            1,
            grid=make_grid(GridShape(2, 2), Quality.WHITE),
        )
        players2 = make_players(
            own_history=(500_000,),
            opponent_histories=((100_000,), (200_000,), (300_000,)),
        )
        obs2 = make_round_observation(
            2,
            players=players2,
            grid=make_grid(GridShape(1, 1), Quality.WHITE),
        )
        world = FakeAuctionWorld(config, rounds={1: obs1, 2: obs2})
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        used_targets = [
            receipt.target
            for receipt in world.receipts
            if receipt.action is ActionKind.USE_INSTRUMENT
        ]
        self.assertEqual(used_targets, [b.value, c.value])
        record = world.saved_records[0]
        self.assertEqual(len(record.rounds), 2)
        self.assertFalse(record.rounds[0].condition_evaluation.satisfied)
        self.assertEqual(record.rounds[0].instrument_decision.branch.value, "fallback")
        self.assertTrue(record.rounds[1].condition_evaluation.satisfied)
        self.assertEqual(record.rounds[1].condition_evaluation.previous_round, 1)
        self.assertEqual(
            record.rounds[1].instrument_decision.branch.value, "primary"
        )
        self.assertEqual(record.rounds[1].instrument_decision.chosen, c)
        self.assertEqual(world.hand_calls.count("use_instrument"), 2)
        # 第 2 回合条件必须读上一回合快照：当前 R2 的 1×1 估算为 5，
        # 若误读当前会不大于阈值 5；只有读 R1 的 2×2 估算 10 才会走 primary。

    def test_instrument_is_skipped_when_optional_time_budget_does_not_fit(self) -> None:
        timing = replace(
            DEFAULT_TEST_TIMING,
            round_time_budget_seconds=3.0,
            bid_reserve_seconds=2.0,
            instrument_apply_budget_seconds=2.0,
        )
        policies = (
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        config = make_config(policies=policies, timing=timing)
        world = FakeAuctionWorld(config)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertNotIn("use_instrument", world.hand_calls)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        record = world.saved_records[0].rounds[0]
        self.assertEqual(record.instrument_decision.chosen, InstrumentId.LARGE_APPRAISAL)
        self.assertEqual(record.instrument_skip_reason.value, "insufficient_time")
        self.assertIsNone(record.instrument_action)

    def test_instrument_not_sent_is_not_retried_and_round_continues(self) -> None:
        policies = (
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        config = make_config(policies=policies)
        world = FakeAuctionWorld(config)
        world.not_sent_on_hand = {"use_instrument"}
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("use_instrument"), 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        record = world.saved_records[0].rounds[0]
        self.assertEqual(record.instrument_skip_reason.value, "not_sent")
        self.assertIsNotNone(record.instrument_action)
        assert record.instrument_action is not None
        self.assertEqual(
            record.instrument_action.receipt.dispatch_status.value, "not_sent"
        )
        self.assertEqual(len(self.ledger.pending_actions()), 0)

    def test_six_round_game_skips_instrument_in_round_six(self) -> None:
        first = InstrumentId.LARGE_APPRAISAL
        fifth = InstrumentId.LARGE_SIZE
        policies = (
            direct_instrument((first,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            direct_instrument((fifth,)),
            no_instrument(),
        )
        config = make_config(policies=policies)
        rounds: dict[int, RoundObservation] = {}
        for round_no in range(1, 7):
            completed: int = round_no - 1
            own_history: tuple[int, ...] = tuple(500_000 for _ in range(completed))
            opponent_histories: tuple[
                tuple[int, ...], tuple[int, ...], tuple[int, ...]
            ] = (
                tuple(100_000 for _ in range(completed)),
                tuple(200_000 for _ in range(completed)),
                tuple(300_000 for _ in range(completed)),
            )
            rounds[round_no] = make_round_observation(
                round_no,
                players=make_players(
                    own_history=own_history,
                    opponent_histories=opponent_histories,
                ),
            )
        world = FakeAuctionWorld(config, rounds=rounds)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 1)
        used_targets = [
            receipt.target
            for receipt in world.receipts
            if receipt.action is ActionKind.USE_INSTRUMENT
        ]
        self.assertEqual(used_targets, [first.value, fifth.value])
        record = world.saved_records[0]
        self.assertEqual(len(record.rounds), 6)
        self.assertEqual(record.rounds[4].instrument_decision.chosen, fifth)
        self.assertEqual(
            record.rounds[5].instrument_skip_reason.value,
            "round_six_forbidden",
        )
        self.assertIsNone(record.rounds[5].instrument_decision.chosen)

    def test_repeated_observations_while_waiting_do_not_duplicate_actions(self) -> None:
        policies = (
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        config = make_config(policies=policies)
        world = FakeAuctionWorld(config)
        world.result_delay_samples = 3
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("use_instrument"), 1)
        self.assertEqual(world.hand_calls.count("clear_bid_amount"), 1)
        self.assertEqual(world.hand_calls.count("enter_bid_amount"), 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(world.saved_records), 1)

    def test_no_full_grid_scan_before_instrument_decision(self) -> None:
        policies = (
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        config = make_config(policies=policies)
        world = FakeAuctionWorld(config)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        trace = world.event_trace
        self.assertIn("use_instrument", trace)
        self.assertIn("read_round", trace)
        self.assertLess(
            trace.index("use_instrument"),
            trace.index("read_round"),
        )

    def test_instrument_confirmation_waits_for_effect_settle(self) -> None:
        # 实机确认帧滞后约 1.7~2.9s：SENT 后先等效果动画（默认 3.5s；
        # 测试 action_timeout=1s 时按 1/4 上限缩放为 0.25s），再读确认帧，
        # 避免初始 HUD 还是旧估价、三页却已是新状态。
        policies = (
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        config = make_config(policies=policies)
        world = FakeAuctionWorld(config)
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertIn(0.25, world.clock.sleeps)


class ExitAndBidGateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def test_model_suggestion_exit_never_touches_bid_branch(self) -> None:
        config = make_config(exit_strategy=ExitStrategy.MODEL_SUGGESTION)
        world = FakeAuctionWorld(config)
        world.bidding_outputs = [make_bidding_output(suggest_exit=True)]
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 1)
        record = world.saved_records[0]
        self.assertIs(record.end_kind, GameEndKind.EXITED)
        self.assertIsNone(record.result)
        self.assertIsNone(record.settlement)
        self.assertEqual(record.rounds[0].outcome, RoundOutcome.EXITED)
        self.assertIn("open_exit_confirm", world.hand_calls)
        self.assertIn("confirm_exit", world.hand_calls)
        self.assertNotIn("clear_bid_amount", world.hand_calls)
        self.assertNotIn("enter_bid_amount", world.hand_calls)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertIsNone(self.ledger.active_game())

    def test_never_strategy_ignores_model_suggest_exit_and_bids_once(self) -> None:
        config = make_config(exit_strategy=ExitStrategy.NEVER)
        world = FakeAuctionWorld(config)
        world.bidding_outputs = [make_bidding_output(suggest_exit=True)]
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertNotIn("confirm_exit", world.hand_calls)
        record = world.saved_records[0]
        self.assertIs(record.end_kind, GameEndKind.SETTLED)

    def test_fallback_bidding_output_is_allowed_and_marked(self) -> None:
        from nte_auction.models.bidding import BiddingIntent

        config = make_config()
        world = FakeAuctionWorld(config)
        world.bidding_outputs = [
            make_bidding_output(intent=BiddingIntent.FALLBACK)
        ]
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        record = world.saved_records[0].rounds[0]
        assert record.bidding is not None
        self.assertIs(record.bidding.intent, BiddingIntent.FALLBACK)

    def test_threshold_strategy_exits_when_system_estimate_strictly_below(self) -> None:
        config = make_config(
            exit_strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            thresholds=(100_000, 0, 0, 0, 0, 0),
        )
        obs = make_round_observation(1, system_estimate=99_999)
        world = FakeAuctionWorld(config, rounds={1: obs})
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertIn("confirm_exit", world.hand_calls)
        record = world.saved_records[0]
        self.assertIs(record.end_kind, GameEndKind.EXITED)
        self.assertTrue(record.rounds[0].exit_decision.requested)

    def test_bid_is_clamped_explicitly_to_assets(self) -> None:
        config = make_config()
        obs = make_round_observation(1, assets=1_500_000)
        world = FakeAuctionWorld(config, rounds={1: obs})
        world.bidding_outputs = [make_bidding_output(bid=2_000_000)]
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        plan = world.saved_records[0].rounds[0].final_bid_plan
        assert plan is not None
        self.assertEqual(plan.original_bid, 2_000_000)
        self.assertEqual(plan.final_bid, 1_500_000)
        self.assertTrue(plan.clamped_by_assets)
        self.assertTrue(plan.allowed)
        enter_targets = [
            receipt.target
            for receipt in world.receipts
            if receipt.action is ActionKind.ENTER_BID_AMOUNT
        ]
        self.assertEqual(enter_targets, ["1500000"])
        submit_targets = [
            receipt.target
            for receipt in world.receipts
            if receipt.action is ActionKind.SUBMIT_BID
        ]
        self.assertEqual(submit_targets, ["1500000"])

    def test_zero_assets_rejects_before_amount_entry_or_submit(self) -> None:
        config = make_config()
        obs = make_round_observation(1, assets=0)
        world = FakeAuctionWorld(config, rounds={1: obs})
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.BID_GATE_REJECTED)
        self.assertNotIn("clear_bid_amount", world.hand_calls)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(len(world.saved_records), 0)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertIsNotNone(self.ledger.active_game())

    def test_bid_not_sent_is_not_retried_and_leaves_no_pending_intent(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.not_sent_on_hand = {"submit_bid"}
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.BID_NOT_SENT)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(world.hand_calls.count("clear_bid_amount"), 1)
        self.assertEqual(world.hand_calls.count("enter_bid_amount"), 1)
        self.assertEqual(len(world.saved_records), 0)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        entries = self.ledger.entries_for_game("run-test-g01")
        bid_entries = [
            entry for entry in entries if entry.kind is ActionKind.SUBMIT_BID
        ]
        self.assertEqual(len(bid_entries), 1)
        self.assertIs(bid_entries[0].status, ActionLedgerStatus.FAILED)
        self.assertIsNotNone(self.ledger.active_game())

    def test_amount_readback_mismatch_clears_and_reenters_before_single_submit(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.readback_offsets = [1, 0]
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.hand_calls.count("clear_bid_amount"), 2)
        self.assertEqual(world.hand_calls.count("enter_bid_amount"), 2)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        plan = world.saved_records[0].rounds[0].final_bid_plan
        assert plan is not None
        self.assertEqual(plan.final_bid, 500_000)

    def test_amount_readback_exhaustion_does_not_submit(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.readback_offsets = [1, 1]
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.AMOUNT_VERIFY_FAILED)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        entries = self.ledger.entries_for_game("run-test-g01")
        submit_entries = [
            entry for entry in entries if entry.kind is ActionKind.SUBMIT_BID
        ]
        self.assertEqual(len(submit_entries), 1)
        self.assertIs(submit_entries[0].status, ActionLedgerStatus.FAILED)


class StopAndRecoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def test_stop_after_valuation_leaves_active_marker_and_restart_is_blocked(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.stop_after_valuation = True
        engine = make_engine(world, self.ledger, run_id="stop-run")
        outcome = engine.run()
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED_ACTIVE_ROUND)
        self.assertEqual(len(world.saved_records), 0)
        self.assertEqual(len(world.bidding_inputs), 0)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertLessEqual(world.hand_calls.count("start_game"), 1)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        marker = self.ledger.active_game()
        self.assertIsNotNone(marker)
        assert marker is not None
        self.assertEqual(marker.round_no, 1)
        self.assertIsNone(engine.run_record().unsaved_game)

        # 进程重启但页面仍停在活跃回合：即使没有未决动作也必须阻断。
        blocked_engine = make_engine(world, self.ledger, run_id="restart-blocked")
        blocked = blocked_engine.run()
        self.assertEqual(blocked.status, RunStatus.BLOCKED)
        self.assertEqual(blocked.reason, RunEndReason.ACTIVE_ROUND_BLOCKED)
        self.assertEqual(world.hand_calls.count("start_game"), 1)

        # 用户手动回到安全页面后，允许新运行；旧标记自动清理，旧局不伪造保存。
        world.reset_for_new_game_flow()
        world.stop_after_valuation = False
        fresh_engine = make_engine(world, self.ledger, run_id="restart-ok")
        fresh = fresh_engine.run()
        self.assertEqual(fresh.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 1)
        self.assertIsNone(self.ledger.active_game())
        self.assertEqual(world.saved_records[0].game_id, "restart-ok-g01")

    def test_stop_after_instrument_confirms_action_then_stops_before_valuation(self) -> None:
        policies = (
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        config = make_config(policies=policies)
        world = FakeAuctionWorld(config)
        world.stop_after_hand = {"use_instrument"}
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED_ACTIVE_ROUND)
        self.assertEqual(world.hand_calls.count("use_instrument"), 1)
        self.assertEqual(len(world.valuation_inputs), 0)
        self.assertNotIn("submit_bid", world.hand_calls)
        entries = self.ledger.entries_for_game("run-test-g01")
        instrument_entries = [
            entry for entry in entries if entry.kind is ActionKind.USE_INSTRUMENT
        ]
        self.assertEqual(len(instrument_entries), 1)
        self.assertIs(instrument_entries[0].status, ActionLedgerStatus.CONFIRMED)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertIsNotNone(self.ledger.active_game())

    def test_stop_after_readback_cancels_planned_bid_without_submitting(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.stop_after_readback = True
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED_ACTIVE_ROUND)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(len(world.saved_records), 0)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        entries = self.ledger.entries_for_game("run-test-g01")
        intent_entries = [
            entry for entry in entries if entry.kind is ActionKind.SUBMIT_BID
        ]
        self.assertEqual(len(intent_entries), 1)
        self.assertIs(intent_entries[0].status, ActionLedgerStatus.FAILED)
        self.assertIsNotNone(self.ledger.active_game())

    def test_stop_after_submit_waits_for_next_round_confirmation_then_stops(self) -> None:
        config = make_config(max_games=2)
        obs2 = make_round_observation(
            2,
            players=make_players(
                own_history=(500_000,),
                opponent_histories=((100_000,), (200_000,), (300_000,)),
            ),
        )
        world = FakeAuctionWorld(
            config,
            rounds={1: make_round_observation(1), 2: obs2},
        )
        world.stop_after_hand = {"submit_bid"}
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED_ACTIVE_ROUND)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(world.valuation_inputs), 1)
        self.assertEqual(len(world.bidding_inputs), 1)
        self.assertEqual(len(world.saved_records), 0)
        entries = self.ledger.entries_for_game("run-test-g01")
        bid_entries = [
            entry for entry in entries if entry.kind is ActionKind.SUBMIT_BID
        ]
        self.assertEqual(len(bid_entries), 1)
        self.assertIs(bid_entries[0].status, ActionLedgerStatus.CONFIRMED)
        marker = self.ledger.active_game()
        assert marker is not None
        self.assertEqual(marker.round_no, 2)

    def test_stop_after_opening_exit_dialog_does_not_auto_confirm_exit(self) -> None:
        config = make_config(exit_strategy=ExitStrategy.MODEL_SUGGESTION)
        world = FakeAuctionWorld(config)
        world.bidding_outputs = [make_bidding_output(suggest_exit=True)]
        world.stop_after_hand = {"open_exit_confirm"}
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED_ACTIVE_ROUND)
        self.assertIn("open_exit_confirm", world.hand_calls)
        self.assertNotIn("confirm_exit", world.hand_calls)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(world.page.page, PageKind.EXIT_CONFIRM)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertEqual(len(world.saved_records), 0)

    def test_stop_after_submit_with_settlement_saves_before_stopping(self) -> None:
        config = make_config(max_games=1)
        world = FakeAuctionWorld(config)
        world.stop_after_hand = {"submit_bid"}
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(world.saved_records), 1)
        self.assertIsNotNone(world.saved_records[0].settlement)
        self.assertIsNone(self.ledger.active_game())

    def test_exit_confirm_exception_is_uncertain_and_never_falls_back_to_bid(self) -> None:
        config = make_config(exit_strategy=ExitStrategy.MODEL_SUGGESTION)
        world = FakeAuctionWorld(config)
        world.bidding_outputs = [make_bidding_output(suggest_exit=True)]
        world.exception_on_hand = "confirm_exit"
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.EXIT_NOT_CONFIRMED)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertNotIn("clear_bid_amount", world.hand_calls)
        pending = self.ledger.pending_actions()
        self.assertEqual(len(pending), 1)
        self.assertIs(pending[0].kind, ActionKind.CONFIRM_EXIT)
        self.assertIs(pending[0].status, ActionLedgerStatus.UNCERTAIN)
        self.assertIsNotNone(self.ledger.active_game())

    def test_stop_during_exit_intent_plan_does_not_confirm_exit(self) -> None:
        config = make_config(exit_strategy=ExitStrategy.MODEL_SUGGESTION)
        world = FakeAuctionWorld(config)
        world.bidding_outputs = [make_bidding_output(suggest_exit=True)]
        token = StopToken()
        token_ledger = _StopOnConfirmPlanLedger(
            Path(self._tmp.name) / "exit_confirm_stop_ledger.json",
            token,
        )
        outcome = make_engine(
            world,
            token_ledger,
            stop_token=token,
        ).run()
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED_ACTIVE_ROUND)
        self.assertIn("open_exit_confirm", world.hand_calls)
        self.assertNotIn("confirm_exit", world.hand_calls)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(len(token_ledger.pending_actions()), 0)
        entries = token_ledger.entries_for_game("run-test-g01")
        confirm_entries = [
            entry for entry in entries if entry.kind is ActionKind.CONFIRM_EXIT
        ]
        self.assertEqual(len(confirm_entries), 1)
        self.assertIs(confirm_entries[0].status, ActionLedgerStatus.FAILED)
        self.assertEqual(len(world.saved_records), 0)


class CrashAndPendingLedgerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def _seed_pending(self) -> None:
        self.ledger.plan(make_pending_bid_entry(status=ActionLedgerStatus.SENT))
        self.ledger.set_active_game(
            ActiveGameMarker(
                run_id="old-run",
                game_id="old-run-g01",
                game_index=1,
                round_no=1,
                started_at=ManualClock().utc_now(),
            )
        )

    def test_pending_sent_action_blocks_even_when_page_is_safe(self) -> None:
        self._seed_pending()
        config = make_config()
        world = FakeAuctionWorld(config)
        outcome = make_engine(world, self.ledger, run_id="new-run").run()
        self.assertEqual(outcome.status, RunStatus.BLOCKED)
        self.assertEqual(outcome.reason, RunEndReason.PENDING_ACTIONS_BLOCKED)
        self.assertEqual(world.hand_calls, [])
        self.assertEqual(len(self.ledger.pending_actions()), 1)
        self.assertIsNotNone(self.ledger.active_game())

    def test_pending_cannot_be_cleared_while_page_still_active(self) -> None:
        self._seed_pending()
        config = make_config()
        world = FakeAuctionWorld(
            config,
            page=PageObservation(page=PageKind.AUCTION_ROUND, round_no=2),
        )
        outcome = make_engine(
            world,
            self.ledger,
            run_id="new-run",
            confirm_pending_clear=True,
        ).run()
        self.assertEqual(outcome.status, RunStatus.BLOCKED)
        self.assertEqual(outcome.reason, RunEndReason.ACTIVE_ROUND_BLOCKED)
        self.assertEqual(world.hand_calls, [])
        self.assertEqual(len(self.ledger.pending_actions()), 1)

    def test_confirmed_user_clear_on_safe_page_resolves_without_replaying_old_action(self) -> None:
        self._seed_pending()
        config = make_config()
        world = FakeAuctionWorld(config)
        outcome = make_engine(
            world,
            self.ledger,
            run_id="resolved-run",
            confirm_pending_clear=True,
        ).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 1)
        self.assertEqual(world.saved_records[0].game_id, "resolved-run-g01")
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertIsNone(self.ledger.active_game())
        old_entries = self.ledger.entries_for_game("old-run-g01")
        self.assertEqual(len(old_entries), 1)
        self.assertIs(old_entries[0].status, ActionLedgerStatus.RESOLVED_BY_USER)

    def test_crash_after_submit_leaves_planned_pending_and_new_run_blocks(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.crash_on_hand = "submit_bid"
        with self.assertRaises(SimulatedCrash):
            make_engine(world, self.ledger, run_id="crash-run").run()
        pending = self.ledger.pending_actions()
        self.assertEqual(len(pending), 1)
        self.assertIs(pending[0].kind, ActionKind.SUBMIT_BID)
        self.assertIs(pending[0].status, ActionLedgerStatus.PLANNED)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertIsNotNone(self.ledger.active_game())

        safe_world = FakeAuctionWorld(config)
        blocked = make_engine(
            safe_world, self.ledger, run_id="after-crash-blocked"
        ).run()
        self.assertEqual(blocked.status, RunStatus.BLOCKED)
        self.assertEqual(blocked.reason, RunEndReason.PENDING_ACTIONS_BLOCKED)
        self.assertEqual(safe_world.hand_calls, [])

        resolved = make_engine(
            safe_world,
            self.ledger,
            run_id="after-crash-resolved",
            confirm_pending_clear=True,
        ).run()
        self.assertEqual(resolved.status, RunStatus.COMPLETED)
        self.assertEqual(safe_world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertIsNone(self.ledger.active_game())

    def test_active_round_page_blocks_start_even_without_any_ledger_record(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(
            config,
            page=PageObservation(page=PageKind.AUCTION_ROUND, round_no=3),
        )
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.BLOCKED)
        self.assertEqual(outcome.reason, RunEndReason.ACTIVE_ROUND_BLOCKED)
        self.assertEqual(world.hand_calls, [])
        self.assertEqual(len(self.ledger.pending_actions()), 0)


class FaultAndEdgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def test_round_jump_after_submit_marks_bid_uncertain_and_fails(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.next_round_by_round = {1: 3}
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.ROUND_SEQUENCE_VIOLATION)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(world.saved_records), 0)
        pending = self.ledger.pending_actions()
        self.assertEqual(len(pending), 1)
        self.assertIs(pending[0].status, ActionLedgerStatus.UNCERTAIN)
        self.assertIsNotNone(self.ledger.active_game())

    def test_valuation_failure_and_unreliable_result_block_bidding(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.valuation_failure = True
        outcome = make_engine(world, self.ledger, run_id="valuation-error").run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.VALUATION_FAILED)
        self.assertEqual(len(world.bidding_inputs), 0)
        self.assertNotIn("clear_bid_amount", world.hand_calls)

        second_world = FakeAuctionWorld(config)
        second_world.valuation_outputs = [
            make_valuation_output(reliability=Reliability.CONTRADICTORY)
        ]
        outcome2 = make_engine(
            second_world, self.ledger, run_id="valuation-contradictory"
        ).run()
        self.assertEqual(outcome2.status, RunStatus.FAILED)
        self.assertEqual(outcome2.reason, RunEndReason.VALUATION_NOT_RELIABLE)
        self.assertEqual(len(second_world.bidding_inputs), 0)
        self.assertEqual(len(second_world.saved_records), 0)

    def test_bidding_model_failure_blocks_submission(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.bidding_failure = True
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.BIDDING_FAILED)
        self.assertEqual(len(world.bidding_inputs), 1)
        self.assertNotIn("clear_bid_amount", world.hand_calls)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(len(world.saved_records), 0)
        self.assertEqual(len(self.ledger.pending_actions()), 0)

    def test_submit_exception_is_uncertain_not_retried(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.exception_on_hand = "submit_bid"
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.BID_NOT_CONFIRMED)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        pending = self.ledger.pending_actions()
        self.assertEqual(len(pending), 1)
        self.assertIs(pending[0].status, ActionLedgerStatus.UNCERTAIN)
        self.assertNotIn("clear_bid_amount", world.hand_calls[2:])

    def test_readback_exception_before_submit_does_not_leave_planned_intent(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.readback_exception = True
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.INTERNAL_ERROR)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        entries = self.ledger.entries_for_game("run-test-g01")
        bid_entries = [
            entry for entry in entries if entry.kind is ActionKind.SUBMIT_BID
        ]
        self.assertEqual(len(bid_entries), 1)
        self.assertIs(bid_entries[0].status, ActionLedgerStatus.FAILED)

    def test_save_failure_retries_then_succeeds(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.save_failures_remaining = 1
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.save_attempts), 2)
        self.assertEqual(len(world.saved_records), 1)

    def test_persistent_save_failure_blocks_next_game_and_keeps_unsaved_record(self) -> None:
        config = make_config(max_games=2)
        world = FakeAuctionWorld(config)
        world.save_always_fail = True
        engine = make_engine(world, self.ledger)
        outcome = engine.run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.SAVE_FAILED)
        self.assertEqual(len(world.save_attempts), 2)
        self.assertEqual(len(world.saved_records), 0)
        self.assertEqual(world.hand_calls.count("start_game"), 1)
        run_record = engine.run_record()
        self.assertIsNotNone(run_record.unsaved_game)
        self.assertEqual(len(run_record.games), 0)
        self.assertIsNotNone(self.ledger.active_game())

    def test_page_jitter_retries_then_succeeds(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.unknown_samples_remaining = 3
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 1)
        self.assertGreaterEqual(world.sample_count, 4)
        self.assertEqual(world.hand_calls.count("start_game"), 1)

    def test_unknown_page_boot_blocks_without_input(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(
            config,
            page=PageObservation(page=PageKind.UNKNOWN, stable=False),
        )
        clock = ManualClock()
        world.clock = clock
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.BLOCKED)
        self.assertEqual(outcome.reason, RunEndReason.OBSERVATION_TIMEOUT)
        self.assertEqual(world.hand_calls, [])
        self.assertGreaterEqual(clock.monotonic(), 101.0)

    def test_window_not_foreground_never_sends_input(self) -> None:
        config = make_config()
        world = FakeAuctionWorld(config)
        world.foreground = False
        outcome = make_engine(world, self.ledger).run()
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.OBSERVATION_TIMEOUT)
        self.assertEqual(world.hand_calls, [])


if __name__ == "__main__":
    unittest.main()
