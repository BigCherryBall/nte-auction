"""P2 纯策略测试：条件、道具选择、退出、出价安全门、玩家退出合并、状态机。"""

from __future__ import annotations

import unittest
from dataclasses import replace

from nte_auction.automation.policies.bid_gate import plan_final_bid
from nte_auction.automation.policies.conditions import evaluate_conditions
from nte_auction.automation.policies.exit import decide_exit
from nte_auction.automation.policies.instruments import decide_instrument
from nte_auction.automation.policies.players import (
    effective_players,
    newly_exited_player_indices,
)
from nte_auction.automation.state_machine import (
    RoundStateMachine,
    SessionStateMachine,
    StateTransitionError,
)
from nte_auction.automation.time_budget import TimeBudget
from nte_auction.domain.config import (
    ConditionRule,
    TimingConfig,
    conditional_instrument,
    direct_instrument,
    no_instrument,
)
from nte_auction.domain.decisions import FinalBidPlan
from nte_auction.domain.enums import (
    BidGateRejection,
    BoxType,
    ConditionCombinator,
    ConditionKind,
    EventKind,
    ExitDecisionReason,
    ExitStrategy,
    InstrumentBranch,
    InstrumentGroup,
    InstrumentId,
    InstrumentSkipReason,
    RoundState,
    RunEndReason,
    RunStatus,
    SessionState,
    Venue,
)
from nte_auction.domain.observations import (
    PageObservation,
    PlayerLevelObservation,
    ReportObservation,
)
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.contracts import GridItem, TotalCells

from tests.automation_test_helpers import (
    ManualClock,
    make_config,
    make_grid,
    make_players,
    make_round_observation,
)


def _shape_rule(
    shapes: tuple[GridShape, ...], *, enabled: bool = True
) -> ConditionRule:
    return ConditionRule(
        kind=ConditionKind.SHAPE_EXISTS, shapes=shapes, enabled=enabled
    )


def _total_rule(
    threshold: int, *, enabled: bool = True
) -> ConditionRule:
    return ConditionRule(
        kind=ConditionKind.TOTAL_CELLS_ABOVE,
        threshold=threshold,
        enabled=enabled,
    )


class ConditionsTest(unittest.TestCase):
    def test_r1_conditional_always_not_satisfied_even_without_rules(self) -> None:
        policy = conditional_instrument(
            conditions=(),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
            fallback_order=(InstrumentId.LARGE_SIZE,),
        )
        evaluation = evaluate_conditions(policy, round_no=1, previous=None)
        self.assertFalse(evaluation.satisfied)
        self.assertEqual(evaluation.previous_round, 0)
        self.assertEqual(evaluation.outcomes, ())
        decision = decide_instrument(
            policy,
            round_no=1,
            previous=None,
            used_ids=frozenset(),
        )
        self.assertIs(decision.branch, InstrumentBranch.FALLBACK)
        self.assertEqual(decision.chosen, InstrumentId.LARGE_SIZE)

    def test_r2_with_no_enabled_rules_is_satisfied(self) -> None:
        policy = conditional_instrument(
            conditions=(),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
            fallback_order=(InstrumentId.LARGE_SIZE,),
        )
        previous = make_round_observation(1)
        evaluation = evaluate_conditions(policy, round_no=2, previous=previous)
        self.assertTrue(evaluation.satisfied)
        self.assertTrue(evaluation.previous_round == 1)
        self.assertEqual(evaluation.outcomes, ())
        decision = decide_instrument(
            policy,
            round_no=2,
            previous=previous,
            used_ids=frozenset(),
        )
        self.assertIs(decision.branch, InstrumentBranch.PRIMARY)
        self.assertEqual(decision.chosen, InstrumentId.LARGE_APPRAISAL)

    def test_any_all_and_disabled_rows(self) -> None:
        previous = make_round_observation(1, system_estimate=100)
        false_shape = _shape_rule((GridShape(5, 5),))
        true_estimate = ConditionRule(
            kind=ConditionKind.SYSTEM_ESTIMATE_ABOVE, threshold=50
        )
        disabled_false = _shape_rule((GridShape(5, 5),), enabled=False)
        all_policy = conditional_instrument(
            conditions=(false_shape, true_estimate),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
            fallback_order=(),
            combinator=ConditionCombinator.ALL,
        )
        all_eval = evaluate_conditions(all_policy, round_no=2, previous=previous)
        self.assertFalse(all_eval.satisfied)
        any_policy = replace(
            all_policy, combinator=ConditionCombinator.ANY
        )
        any_eval = evaluate_conditions(any_policy, round_no=2, previous=previous)
        self.assertTrue(any_eval.satisfied)
        disabled_only = conditional_instrument(
            conditions=(disabled_false,),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
            fallback_order=(),
        )
        self.assertTrue(
            evaluate_conditions(
                disabled_only, round_no=2, previous=previous
            ).satisfied
        )

    def test_shape_and_quality_conditions_ignore_unknown_fields(self) -> None:
        previous = make_round_observation(
            1,
            grid=(
                GridItem(
                    shape=GridShape(2, 3),
                    pos=GridPos(0, 0),
                    quality=Quality.BLUE,
                ),
                GridItem(
                    shape=GridShape(1, 1),
                    pos=GridPos(0, 4),
                    quality=Quality.UNKNOWN,
                ),
            ),
        )
        shape_hit = conditional_instrument(
            conditions=(_shape_rule((GridShape(2, 3),)),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertTrue(
            evaluate_conditions(shape_hit, round_no=2, previous=previous).satisfied
        )
        shape_miss = conditional_instrument(
            conditions=(_shape_rule((GridShape(4, 4),)),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertFalse(
            evaluate_conditions(shape_miss, round_no=2, previous=previous).satisfied
        )
        quality_hit = conditional_instrument(
            conditions=(
                ConditionRule(
                    kind=ConditionKind.QUALITY_EXISTS,
                    qualities=(Quality.BLUE,),
                ),
            ),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertTrue(
            evaluate_conditions(quality_hit, round_no=2, previous=previous).satisfied
        )
        quality_miss = conditional_instrument(
            conditions=(
                ConditionRule(
                    kind=ConditionKind.QUALITY_EXISTS,
                    qualities=(Quality.GREEN, Quality.RED),
                ),
            ),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertFalse(
            evaluate_conditions(quality_miss, round_no=2, previous=previous).satisfied
        )

    def test_shape_only_unknown_grid_does_not_match(self) -> None:
        previous = make_round_observation(
            1,
            grid=(GridItem(display=GridPos(0, 0), quality=Quality.WHITE),),
        )
        policy = conditional_instrument(
            conditions=(_shape_rule((GridShape(1, 1),)),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertFalse(
            evaluate_conditions(policy, round_no=2, previous=previous).satisfied
        )

    def test_box_and_buff_conditions_handle_missing_values(self) -> None:
        previous = make_round_observation(1, box=None, buff=None)
        box_rule = conditional_instrument(
            conditions=(
                ConditionRule(kind=ConditionKind.BOX_IS, box=BoxType.PEARL_COMPLETE),
            ),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertFalse(
            evaluate_conditions(box_rule, round_no=2, previous=previous).satisfied
        )
        box_wildcard = conditional_instrument(
            conditions=(ConditionRule(kind=ConditionKind.BOX_IS, box=None),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertTrue(
            evaluate_conditions(box_wildcard, round_no=2, previous=previous).satisfied
        )
        buff_rule = conditional_instrument(
            conditions=(
                ConditionRule(kind=ConditionKind.BUFF_IS, buff=FieldBuff.STANDARD),
            ),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertFalse(
            evaluate_conditions(buff_rule, round_no=2, previous=previous).satisfied
        )
        buff_wildcard = conditional_instrument(
            conditions=(ConditionRule(kind=ConditionKind.BUFF_IS, buff=None),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertTrue(
            evaluate_conditions(
                buff_wildcard, round_no=2, previous=previous
            ).satisfied
        )

    def test_system_estimate_threshold_is_strict_and_zero_is_unset_or_unknown(self) -> None:
        def outcome(estimate: int, threshold: int) -> bool:
            previous = make_round_observation(1, system_estimate=estimate)
            policy = conditional_instrument(
                conditions=(
                    ConditionRule(
                        kind=ConditionKind.SYSTEM_ESTIMATE_ABOVE,
                        threshold=threshold,
                    ),
                ),
                primary_order=(InstrumentId.LARGE_APPRAISAL,),
            )
            return evaluate_conditions(
                policy, round_no=2, previous=previous
            ).satisfied

        self.assertTrue(outcome(0, 0))
        self.assertTrue(outcome(100, 0))
        self.assertFalse(outcome(0, 100))
        self.assertFalse(outcome(100, 100))
        self.assertTrue(outcome(101, 100))

    def test_total_cells_prefers_exact_then_unified_estimate(self) -> None:
        grid = make_grid(GridShape(2, 2), quality=Quality.WHITE)
        estimated_previous = make_round_observation(1, grid=grid)
        estimated_policy = conditional_instrument(
            conditions=(_total_rule(9),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        estimated_eval = evaluate_conditions(
            estimated_policy, round_no=2, previous=estimated_previous
        )
        self.assertTrue(estimated_eval.satisfied)
        self.assertFalse(estimated_eval.total_cells_precise)
        self.assertEqual(estimated_eval.total_cells, 10)
        equal_policy = conditional_instrument(
            conditions=(_total_rule(10),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        self.assertFalse(
            evaluate_conditions(
                equal_policy, round_no=2, previous=estimated_previous
            ).satisfied
        )

        exact_previous = make_round_observation(
            1,
            grid=grid,
            infos=(TotalCells(n=20, is_public=True),),
        )
        exact_policy = conditional_instrument(
            conditions=(_total_rule(15),),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        exact_eval = evaluate_conditions(
            exact_policy, round_no=2, previous=exact_previous
        )
        self.assertTrue(exact_eval.satisfied)
        self.assertTrue(exact_eval.total_cells_precise)
        self.assertEqual(exact_eval.total_cells, 20)

        conflicting = make_round_observation(
            1,
            grid=grid,
            infos=(
                TotalCells(n=20, is_public=True),
                TotalCells(n=30, is_public=True),
            ),
        )
        conflict_eval = evaluate_conditions(
            conditional_instrument(
                conditions=(_total_rule(1),),
                primary_order=(InstrumentId.LARGE_APPRAISAL,),
            ),
            round_no=2,
            previous=conflicting,
        )
        self.assertFalse(conflict_eval.satisfied)
        self.assertEqual(conflict_eval.total_cells, 0)

    def test_previous_snapshot_must_be_prior_round(self) -> None:
        policy = conditional_instrument(
            conditions=(),
            primary_order=(InstrumentId.LARGE_APPRAISAL,),
        )
        with self.assertRaises(ValueError):
            evaluate_conditions(
                policy,
                round_no=3,
                previous=make_round_observation(1),
            )


class InstrumentDecisionTest(unittest.TestCase):
    def test_direct_uses_first_not_used_and_skips_when_exhausted(self) -> None:
        a = InstrumentId.LARGE_APPRAISAL
        b = InstrumentId.LARGE_SIZE
        policy = direct_instrument((a, b))
        first = decide_instrument(
            policy, round_no=1, previous=None, used_ids=frozenset()
        )
        self.assertEqual(first.chosen, a)
        second = decide_instrument(
            policy, round_no=2, previous=make_round_observation(1), used_ids={a}
        )
        self.assertEqual(second.chosen, b)
        exhausted = decide_instrument(
            policy,
            round_no=3,
            previous=make_round_observation(2),
            used_ids={a, b},
        )
        self.assertIsNone(exhausted.chosen)
        self.assertIs(exhausted.skip_reason, InstrumentSkipReason.PRIMARY_EXHAUSTED)

    def test_none_policy_is_disabled_and_r6_never_chooses(self) -> None:
        none_decision = decide_instrument(
            no_instrument(), round_no=1, previous=None, used_ids=frozenset()
        )
        self.assertIs(none_decision.skip_reason, InstrumentSkipReason.POLICY_DISABLED)
        self.assertEqual(none_decision.branch, InstrumentBranch.NONE)
        r6 = decide_instrument(
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
            round_no=6,
            previous=make_round_observation(5),
            used_ids=frozenset(),
        )
        self.assertIsNone(r6.chosen)
        self.assertIs(r6.skip_reason, InstrumentSkipReason.ROUND_SIX_FORBIDDEN)
        self.assertEqual(r6.branch, InstrumentBranch.NONE)
        conditional_r6 = decide_instrument(
            conditional_instrument(
                conditions=(),
                primary_order=(InstrumentId.LARGE_APPRAISAL,),
            ),
            round_no=6,
            previous=make_round_observation(5),
            used_ids=frozenset(),
        )
        self.assertIsNone(conditional_r6.chosen)
        self.assertIs(
            conditional_r6.skip_reason, InstrumentSkipReason.ROUND_SIX_FORBIDDEN
        )

    def test_fallback_branch_exhausted_is_reported(self) -> None:
        a = InstrumentId.LARGE_APPRAISAL
        b = InstrumentId.LARGE_SIZE
        policy = conditional_instrument(
            conditions=(_shape_rule((GridShape(5, 5),)),),
            primary_order=(a,),
            fallback_order=(b,),
        )
        decision = decide_instrument(
            policy,
            round_no=2,
            previous=make_round_observation(1),
            used_ids={b},
        )
        self.assertIs(decision.branch, InstrumentBranch.FALLBACK)
        self.assertIsNone(decision.chosen)
        self.assertIs(
            decision.skip_reason, InstrumentSkipReason.FALLBACK_EXHAUSTED
        )


class ExitAndBidGateTest(unittest.TestCase):
    def test_exit_strategies(self) -> None:
        never = decide_exit(
            strategy=ExitStrategy.NEVER,
            round_no=1,
            suggest_exit=True,
            system_estimate=1,
            thresholds=(10, 0, 0, 0, 0, 0),
        )
        self.assertFalse(never.requested)
        self.assertIs(never.reason, ExitDecisionReason.POLICY_NEVER)
        suggested = decide_exit(
            strategy=ExitStrategy.MODEL_SUGGESTION,
            round_no=1,
            suggest_exit=True,
            system_estimate=100,
            thresholds=(0, 0, 0, 0, 0, 0),
        )
        self.assertTrue(suggested.requested)
        self.assertIs(suggested.reason, ExitDecisionReason.MODEL_SUGGESTED)
        declined = decide_exit(
            strategy=ExitStrategy.MODEL_SUGGESTION,
            round_no=1,
            suggest_exit=False,
            system_estimate=100,
            thresholds=(0, 0, 0, 0, 0, 0),
        )
        self.assertFalse(declined.requested)
        self.assertIs(declined.reason, ExitDecisionReason.MODEL_DECLINED)

    def test_threshold_is_strict_below_and_zero_or_unknown_never_triggers(self) -> None:
        triggered = decide_exit(
            strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            round_no=1,
            suggest_exit=False,
            system_estimate=99_999,
            thresholds=(100_000, 0, 0, 0, 0, 0),
        )
        self.assertTrue(triggered.requested)
        self.assertIs(triggered.reason, ExitDecisionReason.THRESHOLD_TRIGGERED)
        equal = decide_exit(
            strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            round_no=1,
            suggest_exit=True,
            system_estimate=100_000,
            thresholds=(100_000, 0, 0, 0, 0, 0),
        )
        self.assertFalse(equal.requested)
        self.assertIs(equal.reason, ExitDecisionReason.THRESHOLD_NOT_MET)
        unknown = decide_exit(
            strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            round_no=1,
            suggest_exit=True,
            system_estimate=0,
            thresholds=(100_000, 0, 0, 0, 0, 0),
        )
        self.assertFalse(unknown.requested)
        self.assertIs(unknown.reason, ExitDecisionReason.ESTIMATE_UNKNOWN)
        disabled = decide_exit(
            strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            round_no=6,
            suggest_exit=True,
            system_estimate=1,
            thresholds=(100_000, 100_000, 100_000, 100_000, 100_000, 0),
        )
        self.assertFalse(disabled.requested)
        self.assertIs(disabled.reason, ExitDecisionReason.THRESHOLD_DISABLED)

    def test_per_round_threshold_uses_current_round_only(self) -> None:
        decision = decide_exit(
            strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            round_no=2,
            suggest_exit=False,
            system_estimate=150,
            thresholds=(1, 100, 1, 1, 1, 1),
        )
        self.assertFalse(decision.requested)
        self.assertEqual(decision.threshold, 100)

    def test_bid_gate_clamps_to_assets_and_rejects_safely(self) -> None:
        clamped = plan_final_bid(
            original_bid=2_000_000,
            assets=1_500_000,
            round_no=1,
            observed_round_no=1,
            already_attempted=False,
            has_time=True,
        )
        self.assertTrue(clamped.allowed)
        self.assertEqual(clamped.final_bid, 1_500_000)
        self.assertTrue(clamped.clamped_by_assets)

        exact = plan_final_bid(
            original_bid=1_000_000,
            assets=1_500_000,
            round_no=1,
            observed_round_no=1,
            already_attempted=False,
            has_time=True,
        )
        self.assertEqual(exact.final_bid, 1_000_000)
        self.assertFalse(exact.clamped_by_assets)

        # (original_bid, assets, observed_round_no, already_attempted, has_time)
        cases: tuple[tuple[tuple[int, int, int, bool, bool], BidGateRejection], ...] = (
            ((100, 100, 2, False, True), BidGateRejection.STALE_ROUND),
            ((100, 100, 1, True, True), BidGateRejection.ALREADY_ATTEMPTED),
            ((0, 100, 1, False, True), BidGateRejection.INVALID_ORIGINAL_BID),
            ((100, 0, 1, False, True), BidGateRejection.NO_ASSETS),
            ((100, 100, 1, False, False), BidGateRejection.INSUFFICIENT_TIME),
        )
        for values, expected in cases:
            original_bid, assets, observed_round_no, already_attempted, has_time = values
            plan: FinalBidPlan = plan_final_bid(
                original_bid=original_bid,
                assets=assets,
                round_no=1,
                observed_round_no=observed_round_no,
                already_attempted=already_attempted,
                has_time=has_time,
            )
            self.assertFalse(plan.allowed)
            self.assertEqual(plan.final_bid, 0)
            self.assertIs(plan.rejection, expected)


class PlayerExitAndStateMachinesTest(unittest.TestCase):
    def test_exit_states_or_history_zero_screen_flag_and_report_level_zero(self) -> None:
        players = make_players(
            own_history=(500_000,),
            opponent_histories=((0,), (200_000,), (300_000,)),
            exited=(False, True, False),
        )
        before_report = effective_players(players, 2)
        self.assertFalse(before_report[0].has_exited)
        self.assertTrue(before_report[1].has_exited)  # 历史出价 0
        self.assertTrue(before_report[2].has_exited)  # 屏幕已标退出
        self.assertFalse(before_report[3].has_exited)
        report = ReportObservation(
            levels=(
                PlayerLevelObservation(0, 0),
                PlayerLevelObservation(1, 5),
                PlayerLevelObservation(2, 5),
                PlayerLevelObservation(3, 0),
            )
        )
        after_report = effective_players(players, 2, report)
        self.assertFalse(after_report[0].has_exited)  # 自己的等级 0 不用于逃跑判定
        self.assertTrue(after_report[3].has_exited)
        self.assertEqual(
            newly_exited_player_indices(before_report, after_report), (3,)
        )

    def test_r1_no_completed_history_does_not_infer_exit(self) -> None:
        players = make_players()
        result = effective_players(players, 1)
        self.assertTrue(all(not player.has_exited for player in result))

    def test_known_exited_indices_stay_exited_in_later_rounds(self) -> None:
        players = make_players(
            own_history=(500_000,),
            opponent_histories=((100_000,), (200_000,), (300_000,)),
        )
        result = effective_players(
            players,
            2,
            report=None,
            known_exited_player_indices={2},
        )
        self.assertTrue(result[2].has_exited)
        self.assertFalse(result[1].has_exited)
        with self.assertRaises(ValueError):
            effective_players(players, 2, None, {9})

    def test_state_machines_reject_unknown_transitions(self) -> None:
        session = SessionStateMachine()
        with self.assertRaises(StateTransitionError):
            session.transition(SessionState.IN_GAME)
        session.transition(SessionState.PREFLIGHT)
        with self.assertRaises(StateTransitionError):
            session.transition(SessionState.SETTLEMENT)
        session.transition(SessionState.ENSURE_AUCTION_HOME)
        session.transition(SessionState.PREPARE_SETUP)
        session.transition(SessionState.START_GAME)
        session.transition(SessionState.IN_GAME)
        session.transition(SessionState.SETTLEMENT)
        session.transition(SessionState.PERSIST_GAME)
        session.transition(SessionState.RETURN_HOME)
        session.transition(SessionState.COMPLETED)
        with self.assertRaises(StateTransitionError):
            session.transition(SessionState.PREFLIGHT)

        rounds = RoundStateMachine()
        with self.assertRaises(StateTransitionError):
            rounds.transition(RoundState.BID_PLAN)
        rounds.transition(RoundState.INSTRUMENT_DECIDE)
        rounds.transition(RoundState.COLLECT_FINAL)
        with self.assertRaises(StateTransitionError):
            rounds.transition(RoundState.SUBMIT_BID)

    def test_time_budget_optional_step_affordability(self) -> None:
        clock = ManualClock(now=100.0)
        budget = TimeBudget(clock, 110.0)
        self.assertTrue(budget.can_afford(3.0, 5.0))
        self.assertFalse(budget.can_afford(5.0, 5.0))
        clock.advance(6.0)
        self.assertEqual(budget.remaining_seconds, 4.0)
        self.assertFalse(budget.can_afford(0.0, 5.0))


class ConfigAndContractsTest(unittest.TestCase):
    def test_r6_must_be_empty_even_if_config_tries_direct_instrument(self) -> None:
        policies = (
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
        )
        with self.assertRaises(ValueError):
            make_config(policies=policies)

    def test_policy_cannot_use_instrument_outside_selected_group(self) -> None:
        policies = (
            direct_instrument((InstrumentId.SPECIAL_APPRAISAL,)),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
            no_instrument(),
        )
        with self.assertRaises(ValueError):
            make_config(policies=policies, instrument_group=InstrumentGroup.GENERAL_ADVANCED)

    def test_wrong_lengths_or_conditional_limits_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            make_config(thresholds=(0, 0, 0, 0, 0))
        with self.assertRaises(ValueError):
            make_config(
                policies=(
                    no_instrument(),
                    no_instrument(),
                    no_instrument(),
                    no_instrument(),
                    no_instrument(),
                )
            )
        with self.assertRaises(ValueError):
            conditional_instrument(
                conditions=(
                    ConditionRule(kind=ConditionKind.BOX_IS, box=None),
                )
                * 4,
                primary_order=(InstrumentId.LARGE_APPRAISAL,),
            )
        with self.assertRaises(ValueError):
            ConditionRule(
                kind=ConditionKind.SHAPE_EXISTS,
                shapes=(GridShape(1, 1),),
                threshold=5,
            )
        with self.assertRaises(ValueError):
            direct_instrument(())
        with self.assertRaises(ValueError):
            conditional_instrument(
                conditions=(),
                primary_order=(),
                fallback_order=(),
            )

    def test_timing_reserve_must_leave_room_for_bid(self) -> None:
        with self.assertRaises(ValueError):
            TimingConfig(
                round_time_budget_seconds=5.0,
                bid_reserve_seconds=5.0,
            )


if __name__ == "__main__":
    unittest.main()
