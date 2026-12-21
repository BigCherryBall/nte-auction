"""P7 自动化补齐测试：DARK 本人实际出价历史与出价证据 fail-closed。"""

from __future__ import annotations

import tempfile
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from nte_auction.automation.action_ledger import JsonActionLedger
from nte_auction.automation.engine import AutomationEngine
from nte_auction.automation.flow_types import _RoundAccumulator
from nte_auction.automation.ports import (
    ActionLedgerPort,
    BiddingPort,
    ClockPort,
    EnvironmentPort,
    EyePort,
    GameStorePort,
    HandPort,
    SetupPreparationPort,
    ValuationPort,
)
from nte_auction.automation.round_flow import (
    _own_bidding_history_from_completed_rounds,
)
from nte_auction.automation.stop import StopToken
from nte_auction.domain.actions import ActionKind, ActionRecord
from nte_auction.domain.config import RunRequest
from nte_auction.domain.enums import (
    ExitStrategy,
    GameEndKind,
    RunEndReason,
    RunStatus,
)
from nte_auction.domain.observations import RoundObservation
from nte_auction.domain.records import RoundRecord
from nte_auction.models.contracts import FieldBuff

from tests.automation_test_helpers import (
    FakeAuctionWorld,
    StaticSetupPreparer,
    make_bidding_output,
    make_config,
    make_engine,
    make_ledger,
    make_players,
    make_round_observation,
    make_settlement,
)


class _HistoryTamperEngine(AutomationEngine):
    """在指定回合 ``_bid`` 之前篡改已完成回合记录，模拟缺失/异常证据。"""

    _tamper_round: int
    _tamper_records: Callable[[list[RoundRecord]], None]

    def __init__(
        self,
        request: RunRequest,
        *,
        eye: EyePort,
        hand: HandPort,
        environment: EnvironmentPort,
        valuation: ValuationPort,
        bidding: BiddingPort,
        store: GameStorePort,
        ledger: ActionLedgerPort,
        clock: ClockPort,
        stop_token: StopToken,
        setup_preparer: SetupPreparationPort,
        tamper_round: int,
        tamper_records: Callable[[list[RoundRecord]], None],
    ) -> None:
        super().__init__(
            request,
            eye=eye,
            hand=hand,
            environment=environment,
            valuation=valuation,
            bidding=bidding,
            store=store,
            ledger=ledger,
            clock=clock,
            stop_token=stop_token,
            setup_preparer=setup_preparer,
        )
        self._tamper_round = tamper_round
        self._tamper_records = tamper_records

    def _bid(self, accumulator: _RoundAccumulator) -> None:
        if accumulator.round_no == self._tamper_round:
            self._tamper_records(self._current_round_records)
        super()._bid(accumulator)


def _make_tampering_engine(
    world: FakeAuctionWorld,
    ledger: JsonActionLedger,
    *,
    tamper_round: int,
    tamper_records: Callable[[list[RoundRecord]], None],
) -> _HistoryTamperEngine:
    request = RunRequest(run_id="run-test", config=world.config)
    token = StopToken()
    world.stop_token = token
    return _HistoryTamperEngine(
        request,
        eye=world,
        hand=world,
        environment=world,
        valuation=world,
        bidding=world,
        store=world,
        ledger=ledger,
        clock=world.clock,
        stop_token=token,
        setup_preparer=StaticSetupPreparer(),
        tamper_round=tamper_round,
        tamper_records=tamper_records,
    )


def _retarget_submit(
    records: list[RoundRecord], round_index: int, target: str
) -> None:
    record: RoundRecord = records[round_index]
    actions: list[ActionRecord] = []
    changed: bool = False
    for action in record.bid_actions:
        if action.receipt.action is ActionKind.SUBMIT_BID:
            actions.append(
                replace(action, receipt=replace(action.receipt, target=target))
            )
            changed = True
        else:
            actions.append(action)
    if not changed:
        raise AssertionError("测试夹具错误：目标回合记录缺少 SUBMIT_BID")
    records[round_index] = replace(record, bid_actions=tuple(actions))


def _clear_submit_confirmation(records: list[RoundRecord], round_index: int) -> None:
    record: RoundRecord = records[round_index]
    actions: list[ActionRecord] = []
    for action in record.bid_actions:
        if action.receipt.action is ActionKind.SUBMIT_BID:
            actions.append(replace(action, effect_confirmed=False))
        else:
            actions.append(action)
    records[round_index] = replace(record, bid_actions=tuple(actions))


class DarkOwnBiddingHistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger: JsonActionLedger = make_ledger(self._tmp.name)

    def test_dark_round_two_receives_round_one_actual_bid(self) -> None:
        config = make_config()
        round1: RoundObservation = make_round_observation(
            1, buff=FieldBuff.DARK
        )
        round2: RoundObservation = make_round_observation(
            2,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(3,),
                opponent_histories=((1,), (2,), (4,)),
            ),
        )
        world = FakeAuctionWorld(config, rounds={1: round1, 2: round2})
        world.bidding_outputs = [
            make_bidding_output(480_000),
            make_bidding_output(260_000),
        ]
        outcome = make_engine(world, self.ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.bidding_inputs), 2)
        self.assertEqual(
            world.bidding_inputs[0].own_bidding_history, (0, 0, 0, 0, 0, 0)
        )
        self.assertIs(world.bidding_inputs[1].buff, FieldBuff.DARK)
        self.assertEqual(
            world.bidding_inputs[1].own_bidding_history,
            (480_000, 0, 0, 0, 0, 0),
        )
        # 天黑了 R2 的 Player.bidding_history 是名次（3），不得冒充金额。
        myself = world.bidding_inputs[1].players[0]
        self.assertTrue(myself.is_myself)
        self.assertEqual(myself.bidding_history, (3, 0, 0, 0, 0, 0))
        self.assertEqual(
            world.saved_records[0].rounds[0].final_bid_plan.final_bid, 480_000
        )

    def test_dark_round_three_receives_multiple_completed_round_bids(self) -> None:
        config = make_config()
        round1: RoundObservation = make_round_observation(
            1, buff=FieldBuff.DARK
        )
        round2: RoundObservation = make_round_observation(
            2,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(2,),
                opponent_histories=((1,), (3,), (4,)),
            ),
        )
        round3: RoundObservation = make_round_observation(
            3,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(1, 3),
                opponent_histories=((2, 1), (3, 2), (4, 4)),
            ),
        )
        world = FakeAuctionWorld(config, rounds={1: round1, 2: round2, 3: round3})
        world.bidding_outputs = [
            make_bidding_output(420_000),
            make_bidding_output(310_000),
            make_bidding_output(150_000),
        ]
        outcome = make_engine(world, self.ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.bidding_inputs), 3)
        self.assertEqual(
            [model_input.own_bidding_history for model_input in world.bidding_inputs],
            [
                (0, 0, 0, 0, 0, 0),
                (420_000, 0, 0, 0, 0, 0),
                (420_000, 310_000, 0, 0, 0, 0),
            ],
        )
        saved_rounds = world.saved_records[0].rounds
        self.assertEqual(len(saved_rounds), 3)
        self.assertEqual(
            [record.final_bid_plan.final_bid for record in saved_rounds],
            [420_000, 310_000, 150_000],
        )

    def test_dark_history_uses_asset_clamped_final_bid_not_original(self) -> None:
        config = make_config()
        round1: RoundObservation = make_round_observation(
            1, buff=FieldBuff.DARK, assets=1_000_000
        )
        round2: RoundObservation = make_round_observation(
            2,
            buff=FieldBuff.DARK,
            assets=600_000,
            players=make_players(
                own_history=(2,),
                opponent_histories=((1,), (3,), (4,)),
            ),
        )
        round3: RoundObservation = make_round_observation(
            3,
            buff=FieldBuff.DARK,
            assets=800_000,
            players=make_players(
                own_history=(1, 1),
                opponent_histories=((2, 2), (3, 3), (4, 4)),
            ),
        )
        world = FakeAuctionWorld(config, rounds={1: round1, 2: round2, 3: round3})
        world.bidding_outputs = [
            make_bidding_output(1_500_000),
            make_bidding_output(900_000),
            make_bidding_output(100_000),
        ]
        outcome = make_engine(world, self.ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(
            world.bidding_inputs[1].own_bidding_history,
            (1_000_000, 0, 0, 0, 0, 0),
        )
        self.assertEqual(
            world.bidding_inputs[2].own_bidding_history,
            (1_000_000, 600_000, 0, 0, 0, 0),
        )
        self.assertNotIn(1_500_000, world.bidding_inputs[2].own_bidding_history)
        self.assertNotIn(900_000, world.bidding_inputs[2].own_bidding_history)
        plans = [record.final_bid_plan for record in world.saved_records[0].rounds]
        self.assertEqual(
            [(plan.original_bid, plan.assets, plan.final_bid) for plan in plans],
            [
                (1_500_000, 1_000_000, 1_000_000),
                (900_000, 600_000, 600_000),
                (100_000, 800_000, 100_000),
            ],
        )
        self.assertEqual(
            [plan.clamped_by_assets for plan in plans], [True, True, False]
        )
        # 实际送入金额输入框的也是截断后的 final_bid。
        self.assertEqual(
            [
                receipt.target
                for receipt in world.receipts
                if receipt.action is ActionKind.ENTER_BID_AMOUNT
            ],
            ["1000000", "600000", "100000"],
        )

    def test_non_dark_history_comes_from_actual_plan_not_ocr_values(self) -> None:
        config = make_config()
        round1: RoundObservation = make_round_observation(1)
        round2: RoundObservation = make_round_observation(
            2,
            players=make_players(
                own_history=(999_999,),
                opponent_histories=((100_000,), (200_000,), (300_000,)),
            ),
        )
        world = FakeAuctionWorld(config, rounds={1: round1, 2: round2})
        world.bidding_outputs = [
            make_bidding_output(410_000),
            make_bidding_output(220_000),
        ]
        outcome = make_engine(world, self.ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(
            world.bidding_inputs[1].own_bidding_history,
            (410_000, 0, 0, 0, 0, 0),
        )
        # OCR 读到的本人历史虽留在 players 中，但不是模型采用的实际历史。
        self.assertEqual(
            world.bidding_inputs[1].players[0].bidding_history,
            (999_999, 0, 0, 0, 0, 0),
        )
        self.assertEqual(
            world.saved_records[0].rounds[0].final_bid_plan.final_bid, 410_000
        )

    def test_dark_history_is_scoped_to_current_game(self) -> None:
        config = make_config(max_games=2)
        game1: dict[int, RoundObservation] = {
            1: make_round_observation(1, buff=FieldBuff.DARK),
            2: make_round_observation(
                2,
                buff=FieldBuff.DARK,
                players=make_players(
                    own_history=(1,),
                    opponent_histories=((2,), (3,), (4,)),
                ),
            ),
        }
        game2: dict[int, RoundObservation] = {
            1: make_round_observation(1, buff=FieldBuff.DARK),
            2: make_round_observation(
                2,
                buff=FieldBuff.DARK,
                players=make_players(
                    own_history=(1,),
                    opponent_histories=((2,), (3,), (4,)),
                ),
            ),
        }
        world = FakeAuctionWorld(
            config,
            rounds_by_game=[game1, game2],
            settlements=[make_settlement(), make_settlement()],
        )
        world.bidding_outputs = [
            make_bidding_output(300_000),
            make_bidding_output(200_000),
            make_bidding_output(400_000),
            make_bidding_output(100_000),
        ]
        outcome = make_engine(world, self.ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(len(world.saved_records), 2)
        # 第二局 R2 只带第二局 R1 的实际金额，不串上一局的 300_000/200_000。
        self.assertEqual(
            [model_input.own_bidding_history for model_input in world.bidding_inputs],
            [
                (0, 0, 0, 0, 0, 0),
                (300_000, 0, 0, 0, 0, 0),
                (0, 0, 0, 0, 0, 0),
                (400_000, 0, 0, 0, 0, 0),
            ],
        )


class OwnHistoryFailClosedTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _ledger(self, name: str) -> JsonActionLedger:
        directory: Path = Path(self._tmp.name) / name
        directory.mkdir(parents=True, exist_ok=True)
        return make_ledger(str(directory))

    def test_missing_completed_round_record_fails_closed(self) -> None:
        for buff in (FieldBuff.DARK, FieldBuff.STANDARD):
            with self.subTest(buff=buff):
                ledger: JsonActionLedger = self._ledger(f"missing-{buff.name}")
                config = make_config()
                if buff is FieldBuff.DARK:
                    players = make_players(
                        own_history=(1,),
                        opponent_histories=((2,), (3,), (4,)),
                    )
                else:
                    players = make_players(
                        own_history=(900_000,),
                        opponent_histories=((100_000,), (200_000,), (300_000,)),
                    )
                round1: RoundObservation = make_round_observation(1, buff=buff)
                round2: RoundObservation = make_round_observation(
                    2, buff=buff, players=players
                )
                world = FakeAuctionWorld(config, rounds={1: round1, 2: round2})
                world.bidding_outputs = [
                    make_bidding_output(500_000),
                    make_bidding_output(250_000),
                ]
                engine = _make_tampering_engine(
                    world,
                    ledger,
                    tamper_round=2,
                    tamper_records=lambda records: records.clear(),
                )
                outcome = engine.run()
                self.assertIs(outcome.status, RunStatus.FAILED)
                self.assertIs(outcome.reason, RunEndReason.BIDDING_FAILED)
                self.assertIn("本人实际出价历史不可用", outcome.message)
                self.assertIn(
                    "第 2 回合前应恰有 1 条已完成回合记录，实际 0 条",
                    outcome.message,
                )
                # R2 的估价仍执行，但不会调用出价模型、输入金额或提交。
                self.assertEqual(len(world.valuation_inputs), 2)
                self.assertEqual(len(world.bidding_inputs), 1)
                self.assertEqual(world.hand_calls.count("submit_bid"), 1)
                self.assertEqual(world.hand_calls.count("enter_bid_amount"), 1)
                self.assertEqual(world.hand_calls.count("start_game"), 1)
                self.assertEqual(len(world.saved_records), 0)
                self.assertEqual(len(ledger.pending_actions()), 0)
                self.assertIsNotNone(ledger.active_game())

    def test_submit_action_amount_mismatch_fails_closed(self) -> None:
        ledger: JsonActionLedger = self._ledger("submit-mismatch")
        config = make_config()
        round1: RoundObservation = make_round_observation(1, buff=FieldBuff.DARK)
        round2: RoundObservation = make_round_observation(
            2,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(1,),
                opponent_histories=((2,), (3,), (4,)),
            ),
        )
        world = FakeAuctionWorld(config, rounds={1: round1, 2: round2})
        world.bidding_outputs = [
            make_bidding_output(450_000),
            make_bidding_output(200_000),
        ]
        engine = _make_tampering_engine(
            world,
            ledger,
            tamper_round=2,
            tamper_records=lambda records: _retarget_submit(records, 0, "1"),
        )
        outcome = engine.run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.BIDDING_FAILED)
        self.assertIn("提交动作金额", outcome.message)
        self.assertIn("不一致", outcome.message)
        self.assertEqual(len(world.bidding_inputs), 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(world.hand_calls.count("enter_bid_amount"), 1)
        self.assertEqual(len(world.saved_records), 0)

    def test_unconfirmed_submit_action_fails_closed(self) -> None:
        ledger: JsonActionLedger = self._ledger("submit-unconfirmed")
        config = make_config()
        round1: RoundObservation = make_round_observation(1, buff=FieldBuff.DARK)
        round2: RoundObservation = make_round_observation(
            2,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(1,),
                opponent_histories=((2,), (3,), (4,)),
            ),
        )
        world = FakeAuctionWorld(config, rounds={1: round1, 2: round2})
        world.bidding_outputs = [
            make_bidding_output(450_000),
            make_bidding_output(200_000),
        ]
        engine = _make_tampering_engine(
            world,
            ledger,
            tamper_round=2,
            tamper_records=lambda records: _clear_submit_confirmation(records, 0),
        )
        outcome = engine.run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.BIDDING_FAILED)
        self.assertIn("没有通过下一回合/结算确认", outcome.message)
        self.assertEqual(len(world.bidding_inputs), 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(world.saved_records), 0)

    def test_reordered_completed_round_records_fail_closed(self) -> None:
        ledger: JsonActionLedger = self._ledger("reordered")
        config = make_config()
        round1: RoundObservation = make_round_observation(1, buff=FieldBuff.DARK)
        round2: RoundObservation = make_round_observation(
            2,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(2,),
                opponent_histories=((1,), (3,), (4,)),
            ),
        )
        round3: RoundObservation = make_round_observation(
            3,
            buff=FieldBuff.DARK,
            players=make_players(
                own_history=(1, 2),
                opponent_histories=((2, 1), (3, 3), (4, 4)),
            ),
        )
        world = FakeAuctionWorld(config, rounds={1: round1, 2: round2, 3: round3})
        world.bidding_outputs = [
            make_bidding_output(400_000),
            make_bidding_output(300_000),
            make_bidding_output(200_000),
        ]
        engine = _make_tampering_engine(
            world,
            ledger,
            tamper_round=3,
            tamper_records=lambda records: records.reverse(),
        )
        outcome = engine.run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.BIDDING_FAILED)
        self.assertIn("顺序异常", outcome.message)
        self.assertEqual(len(world.bidding_inputs), 2)
        self.assertEqual(world.hand_calls.count("submit_bid"), 2)
        self.assertEqual(len(world.saved_records), 0)

    def test_exited_round_record_cannot_supply_actual_bid_history(self) -> None:
        ledger: JsonActionLedger = self._ledger("exited")
        config = make_config(exit_strategy=ExitStrategy.MODEL_SUGGESTION)
        world = FakeAuctionWorld(config)
        world.bidding_outputs = [
            make_bidding_output(300_000, suggest_exit=True),
        ]
        outcome = make_engine(world, ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        saved = world.saved_records[0]
        self.assertIs(saved.end_kind, GameEndKind.EXITED)
        self.assertEqual(len(saved.rounds), 1)
        self.assertIsNone(saved.rounds[0].final_bid_plan)
        with self.assertRaisesRegex(ValueError, "不是已确认出价回合"):
            _own_bidding_history_from_completed_rounds(saved.rounds, 2)


if __name__ == "__main__":
    unittest.main()
