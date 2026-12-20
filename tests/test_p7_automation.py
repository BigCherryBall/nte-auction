"""P7 自动化补齐测试：DARK 本人实际出价历史与选组防重复购买。"""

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
    ValuationPort,
)
from nte_auction.automation.round_flow import (
    _own_bidding_history_from_completed_rounds,
)
from nte_auction.automation.stop import StopToken
from nte_auction.domain.actions import (
    ActionKind,
    ActionRecord,
    DispatchStatus,
    InputReceipt,
)
from nte_auction.domain.config import RunConfig, RunRequest
from nte_auction.domain.enums import (
    ExitStrategy,
    GameEndKind,
    InstrumentGroup,
    InstrumentId,
    RunEndReason,
    RunStatus,
)
from nte_auction.domain.observations import RoundObservation, SetupObservation
from nte_auction.domain.records import RoundRecord
from nte_auction.models.contracts import FieldBuff

from tests.automation_test_helpers import (
    DEFAULT_TEST_TIMING,
    FakeAuctionWorld,
    make_bidding_output,
    make_config,
    make_engine,
    make_ledger,
    make_players,
    make_round_observation,
    make_setup_observation,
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


def _wrong_group_setup(config: RunConfig) -> SetupObservation:
    wrong_group: InstrumentGroup = (
        InstrumentGroup.APPRAISAL_ADVANCED
        if config.instrument_group is not InstrumentGroup.APPRAISAL_ADVANCED
        else InstrumentGroup.GENERAL_ADVANCED
    )
    return replace(
        make_setup_observation(config),
        instrument_group=wrong_group,
        available_instrument_ids=wrong_group.instruments,
    )


def _incomplete_setup(config: RunConfig) -> SetupObservation:
    instruments: tuple[InstrumentId, ...] = config.instrument_group.instruments
    return replace(
        make_setup_observation(config),
        available_instrument_ids=instruments[:-2],
    )


class _ScriptedGroupWorld(FakeAuctionWorld):
    """选组回执按脚本返回；``confirm_switch=False`` 时眼睛不确认已切组。"""

    _dispatch_sequence: tuple[DispatchStatus, ...]
    _confirm_switch: bool
    group_attempts: int

    def __init__(
        self,
        config: RunConfig,
        *,
        setup: SetupObservation,
        dispatch_sequence: tuple[DispatchStatus, ...],
        confirm_switch: bool,
    ) -> None:
        super().__init__(config, setup=setup)
        self._dispatch_sequence = dispatch_sequence
        self._confirm_switch = confirm_switch
        self.group_attempts = 0

    def select_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        self.group_attempts += 1
        self._hand_guard("select_instrument_group")
        dispatch: DispatchStatus = self._dispatch_sequence[
            min(self.group_attempts - 1, len(self._dispatch_sequence) - 1)
        ]
        receipt: InputReceipt = InputReceipt(
            attempt_id=attempt_id,
            action=ActionKind.SELECT_INSTRUMENT_GROUP,
            target=group.value,
            round_no=0,
            dispatch_status=dispatch,
            sent_at=(
                float(self.clock.monotonic())
                if dispatch is DispatchStatus.SENT
                else 0.0
            ),
            error=(
                "模拟选组回执不确定"
                if dispatch is DispatchStatus.UNCERTAIN
                else ("模拟选组明确未发送" if dispatch is DispatchStatus.NOT_SENT else None)
            ),
        )
        self.receipts.append(receipt)
        if self._confirm_switch and dispatch is not DispatchStatus.NOT_SENT:
            self.setup = replace(
                self.setup,
                instrument_group=group,
                available_instrument_ids=group.instruments,
            )
        self._after_side_effect("select_instrument_group")
        return receipt


class _ScriptedRefillWorld(FakeAuctionWorld):
    """补全回执按脚本返回；``confirm_refill=False`` 时眼睛不确认已补满。"""

    _dispatch_sequence: tuple[DispatchStatus, ...]
    _confirm_refill: bool
    refill_attempts: int

    def __init__(
        self,
        config: RunConfig,
        *,
        setup: SetupObservation,
        dispatch_sequence: tuple[DispatchStatus, ...],
        confirm_refill: bool,
    ) -> None:
        super().__init__(config, setup=setup)
        self._dispatch_sequence = dispatch_sequence
        self._confirm_refill = confirm_refill
        self.refill_attempts = 0

    def refill_instruments(
        self, attempt_id: str, instrument_ids: tuple[InstrumentId, ...]
    ) -> InputReceipt:
        self.refill_attempts += 1
        self._hand_guard("refill_instruments")
        dispatch: DispatchStatus = self._dispatch_sequence[
            min(self.refill_attempts - 1, len(self._dispatch_sequence) - 1)
        ]
        receipt: InputReceipt = InputReceipt(
            attempt_id=attempt_id,
            action=ActionKind.REFILL_INSTRUMENTS,
            target=",".join(item.value for item in instrument_ids),
            round_no=0,
            dispatch_status=dispatch,
            sent_at=(
                float(self.clock.monotonic())
                if dispatch is DispatchStatus.SENT
                else 0.0
            ),
            error=(
                "模拟补全回执不确定"
                if dispatch is DispatchStatus.UNCERTAIN
                else ("模拟补全明确未发送" if dispatch is DispatchStatus.NOT_SENT else None)
            ),
        )
        self.receipts.append(receipt)
        if self._confirm_refill and dispatch is not DispatchStatus.NOT_SENT:
            current: list[InstrumentId] = list(self.setup.available_instrument_ids)
            for item in instrument_ids:
                if item not in current:
                    current.append(item)
            self.setup = replace(
                self.setup,
                available_instrument_ids=tuple(current),
                needs_refill=False,
            )
        self._after_side_effect("refill_instruments")
        return receipt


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


class PrepareSetupRetrySafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _ledger(self, name: str) -> JsonActionLedger:
        directory: Path = Path(self._tmp.name) / name
        directory.mkdir(parents=True, exist_ok=True)
        return make_ledger(str(directory))

    def _assert_group_unconfirmed_aborts(
        self, dispatch: DispatchStatus
    ) -> None:
        ledger: JsonActionLedger = self._ledger(f"group-{dispatch.name}")
        config = make_config()
        wrong_setup: SetupObservation = _wrong_group_setup(config)
        world = _ScriptedGroupWorld(
            config,
            setup=wrong_setup,
            dispatch_sequence=(dispatch,),
            confirm_switch=False,
        )
        outcome = make_engine(world, ledger).run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.SETUP_FAILED)
        self.assertEqual(world.group_attempts, 1)
        self.assertEqual(world.hand_calls.count("select_instrument_group"), 1)
        self.assertNotIn("start_game", world.hand_calls)
        self.assertEqual(len(world.saved_records), 0)
        self.assertEqual(world.setup.instrument_group, wrong_setup.instrument_group)
        self.assertIn(dispatch.value, outcome.message)
        self.assertIn("不重复调用选组", outcome.message)
        self.assertIn("人工核对", outcome.message)
        self.assertIn("可能已选中、购买或消耗次数", outcome.message)

    def test_select_group_sent_unconfirmed_aborts_without_retry(self) -> None:
        self._assert_group_unconfirmed_aborts(DispatchStatus.SENT)

    def test_select_group_uncertain_unconfirmed_aborts_without_retry(self) -> None:
        self._assert_group_unconfirmed_aborts(DispatchStatus.UNCERTAIN)

    def test_select_group_not_sent_is_retried_until_confirmed(self) -> None:
        ledger: JsonActionLedger = self._ledger("group-not-sent")
        config = make_config()
        world = _ScriptedGroupWorld(
            config,
            setup=_wrong_group_setup(config),
            dispatch_sequence=(
                DispatchStatus.NOT_SENT,
                DispatchStatus.NOT_SENT,
                DispatchStatus.SENT,
            ),
            confirm_switch=True,
        )
        outcome = make_engine(world, ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.group_attempts, 3)
        self.assertEqual(world.hand_calls.count("select_instrument_group"), 3)
        self.assertEqual(world.setup.instrument_group, config.instrument_group)
        self.assertEqual(world.hand_calls.count("start_game"), 1)
        self.assertEqual(len(world.saved_records), 1)

    def test_select_group_not_sent_retry_is_bounded(self) -> None:
        ledger: JsonActionLedger = self._ledger("group-not-sent-bounded")
        timing = replace(DEFAULT_TEST_TIMING, setup_max_attempts=2)
        config = make_config(timing=timing)
        world = _ScriptedGroupWorld(
            config,
            setup=_wrong_group_setup(config),
            dispatch_sequence=(DispatchStatus.NOT_SENT,),
            confirm_switch=True,
        )
        outcome = make_engine(world, ledger).run()
        self.assertIs(outcome.status, RunStatus.FAILED)
        self.assertIs(outcome.reason, RunEndReason.SETUP_FAILED)
        self.assertEqual(world.group_attempts, 2)
        self.assertEqual(world.hand_calls.count("select_instrument_group"), 2)
        self.assertNotIn("start_game", world.hand_calls)
        self.assertIn("失败重试次数已耗尽", outcome.message)

    def test_refill_sent_or_uncertain_unconfirmed_does_not_repurchase(self) -> None:
        for dispatch in (DispatchStatus.SENT, DispatchStatus.UNCERTAIN):
            with self.subTest(dispatch=dispatch):
                ledger: JsonActionLedger = self._ledger(
                    f"refill-{dispatch.name}"
                )
                config = make_config()
                world = _ScriptedRefillWorld(
                    config,
                    setup=_incomplete_setup(config),
                    dispatch_sequence=(dispatch,),
                    confirm_refill=False,
                )
                outcome = make_engine(world, ledger).run()
                self.assertIs(outcome.status, RunStatus.FAILED)
                self.assertIs(outcome.reason, RunEndReason.SETUP_FAILED)
                self.assertEqual(world.refill_attempts, 1)
                self.assertEqual(world.hand_calls.count("refill_instruments"), 1)
                self.assertNotIn("start_game", world.hand_calls)
                self.assertEqual(len(world.saved_records), 0)
                self.assertIn(dispatch.value, outcome.message)
                self.assertIn("不重复购买", outcome.message)
                self.assertIn("人工核对", outcome.message)

    def test_refill_not_sent_is_retried_then_game_runs(self) -> None:
        ledger: JsonActionLedger = self._ledger("refill-not-sent")
        config = make_config()
        setup: SetupObservation = _incomplete_setup(config)
        world = _ScriptedRefillWorld(
            config,
            setup=setup,
            dispatch_sequence=(DispatchStatus.NOT_SENT, DispatchStatus.SENT),
            confirm_refill=True,
        )
        outcome = make_engine(world, ledger).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.refill_attempts, 2)
        self.assertEqual(world.hand_calls.count("refill_instruments"), 2)
        self.assertEqual(
            set(world.setup.available_instrument_ids),
            set(config.instrument_group.instruments),
        )
        self.assertEqual(world.hand_calls.count("start_game"), 1)
        self.assertEqual(len(world.saved_records), 1)


if __name__ == "__main__":
    unittest.main()
