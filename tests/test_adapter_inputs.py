"""P2 纯装配器测试：同回合观测 → 估价/出价公共输入、总格数优先级。"""

from __future__ import annotations

import unittest
from dataclasses import replace

from nte_auction.adapter.inputs import (
    InputAssemblyError,
    build_bidding_input,
    build_estimation_input,
    resolve_total_cells,
)
from nte_auction.models.bidding import BudgetRule
from nte_auction.models.contracts import ROUND_FACTORS, FieldBuff
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.contracts import (
    GridItem,
    TotalCells,
)
from nte_auction.models.catalog import Quality

from tests.automation_test_helpers import (
    make_grid,
    make_players,
    make_round_observation,
    make_valuation_output,
)
from nte_auction.automation.policies.players import effective_players
from nte_auction.domain.observations import (
    PlayerLevelObservation,
    ReportObservation,
    RoundObservation,
)


class TotalCellsResolutionTest(unittest.TestCase):
    def test_exact_total_cells_beats_estimated_last_item(self) -> None:
        grid = make_grid(GridShape(2, 2), quality=Quality.WHITE, pos=(3, 0))
        self.assertEqual(resolve_total_cells(grid, ()), 40)
        self.assertEqual(
            resolve_total_cells(
                grid, (TotalCells(n=77, is_public=True),)
            ),
            77,
        )

    def test_conflicting_exact_total_cells_is_rejected(self) -> None:
        grid = make_grid(GridShape(1, 1), quality=Quality.WHITE)
        with self.assertRaises(InputAssemblyError):
            resolve_total_cells(
                grid,
                (
                    TotalCells(n=20, is_public=True),
                    TotalCells(n=21, is_public=True),
                ),
            )

    def test_duplicate_equal_total_cells_is_accepted(self) -> None:
        grid = make_grid(GridShape(1, 1), quality=Quality.WHITE)
        self.assertEqual(
            resolve_total_cells(
                grid,
                (
                    TotalCells(n=20, is_public=True),
                    TotalCells(n=20, is_public=True),
                ),
            ),
            20,
        )


class InputAssemblyTest(unittest.TestCase):
    def _round2_observation(
        self,
        *,
        infos: tuple[TotalCells, ...] = (),
    ) -> RoundObservation:
        players = make_players(
            own_history=(500_000,),
            opponent_histories=((100_000,), (200_000,), (300_000,)),
        )
        grid = (
            GridItem(
                item_id=1,
                shape=GridShape(4, 4),
                pos=GridPos(0, 0),
                quality=Quality.RED,
            ),
            GridItem(
                item_id=1,
                shape=GridShape(4, 4),
                pos=GridPos(10, 0),
                quality=Quality.RED,
            ),
            GridItem(
                shape=GridShape(1, 1),
                pos=GridPos(24, 9),
                quality=Quality.WHITE,
            ),
        )
        return make_round_observation(
            2,
            players=players,
            grid=grid,
            infos=infos,
            system_estimate=123_456,
            assets=2_000_000,
        )

    def test_build_estimation_input_keeps_same_round_snapshot(self) -> None:
        observation = make_round_observation(
            1,
            grid=make_grid(GridShape(2, 2), quality=Quality.BLUE),
            system_estimate=77_777,
        )
        model_input = build_estimation_input(observation)
        self.assertEqual(model_input.round, 1)
        self.assertEqual(model_input.system_estimate, 77_777)
        self.assertEqual(model_input.grid, list(observation.grid))
        self.assertEqual(model_input.infos, list(observation.infos))
        self.assertIsNot(model_input.grid, observation.grid)

    def test_missing_buff_never_becomes_default_standard(self) -> None:
        observation = make_round_observation(1, buff=None)
        with self.assertRaises(InputAssemblyError):
            build_estimation_input(observation)

    def test_build_bidding_input_carries_shared_budget_and_known_ids(self) -> None:
        observation = self._round2_observation()
        valuation = make_valuation_output(
            mean=1_234_567, known_value=50_000
        )
        budget = BudgetRule(
            budget_ratio=0.1,
            budget_offset=500,
            special_item_budget_adjustments={1: 10_000},
        )
        report = ReportObservation(
            levels=(
                PlayerLevelObservation(0, 9),
                PlayerLevelObservation(1, 8),
                PlayerLevelObservation(2, 0),
                PlayerLevelObservation(3, 7),
            )
        )
        effective = effective_players(observation.players, 2, report)
        model_input = build_bidding_input(
            observation, valuation, budget, effective
        )
        self.assertEqual(model_input.round, 2)
        self.assertEqual(model_input.factor, ROUND_FACTORS[1])
        self.assertIs(model_input.budget_rule, budget)
        self.assertIs(model_input.value_distribution, valuation.distribution)
        self.assertEqual(model_input.known_value, 50_000)
        self.assertEqual(
            model_input.unknown_expected_value, valuation.unknown_expected_value
        )
        self.assertEqual(model_input.high_value_item_ids, (1, 1))
        self.assertEqual(model_input.grid_total_estimate, 245)
        self.assertEqual(model_input.own_bidding_history, (500_000, 0, 0, 0, 0, 0))
        self.assertEqual(model_input.system_estimate, 123_456)
        self.assertIs(model_input.reliability, valuation.reliability)
        self.assertTrue(model_input.players[2].has_exited)
        self.assertFalse(model_input.players[1].has_exited)
        self.assertEqual(model_input.players, effective)

    def test_exact_total_cells_beats_last_item_estimate_in_bidding_input(self) -> None:
        observation = self._round2_observation(
            infos=(TotalCells(n=33, is_public=True),)
        )
        model_input = build_bidding_input(
            observation,
            make_valuation_output(),
            BudgetRule(),
            observation.players,
        )
        self.assertEqual(model_input.grid_total_estimate, 33)

    def test_conflicting_total_cells_blocks_bidding_input(self) -> None:
        observation = self._round2_observation(
            infos=(
                TotalCells(n=33, is_public=True),
                TotalCells(n=34, is_public=True),
            )
        )
        with self.assertRaises(InputAssemblyError):
            build_bidding_input(
                observation,
                make_valuation_output(),
                BudgetRule(),
                observation.players,
            )

    def test_players_without_self_or_current_round_placeholders_are_rejected(self) -> None:
        observation = self._round2_observation()
        no_self = tuple(
            replace(player, is_myself=False) for player in observation.players
        )
        with self.assertRaises(InputAssemblyError):
            build_bidding_input(
                observation,
                make_valuation_output(),
                BudgetRule(),
                no_self,
            )
        bad_round1 = make_round_observation(
            1,
            players=make_players(own_history=(500_000,)),
        )
        with self.assertRaises(InputAssemblyError):
            build_bidding_input(
                bad_round1,
                make_valuation_output(),
                BudgetRule(),
                bad_round1.players,
            )

    def test_dark_multi_round_never_treats_rank_as_own_bid_amount(self) -> None:
        observation = make_round_observation(
            2,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(1,),
                opponent_histories=((4,), (3,), (2,)),
            ),
        )
        # 天黑了 R2：Player.bidding_history 是名次，不是金额。没有独立金额来源必须拒绝。
        with self.assertRaisesRegex(InputAssemblyError, "own_bidding_history"):
            build_bidding_input(
                observation,
                make_valuation_output(),
                BudgetRule(),
                observation.players,
            )
        # 调用方明确给出本人实际金额后，名次仍留在 players，金额只进 own_bidding_history。
        actual: tuple[int, ...] = (700_000, 0, 0, 0, 0, 0)
        model_input = build_bidding_input(
            observation,
            make_valuation_output(),
            BudgetRule(),
            observation.players,
            own_bidding_history=actual,
        )
        self.assertEqual(model_input.own_bidding_history, actual)
        self.assertEqual(model_input.players[0].bidding_history, (1, 0, 0, 0, 0, 0))
        self.assertIs(model_input.players[0].is_myself, True)


if __name__ == "__main__":
    unittest.main()
