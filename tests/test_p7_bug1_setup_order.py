"""bug1 仪器确认顺序：首次换组时若当前组是情况2，先补全当前组再换目标组。"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace

from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import (
    ActionKind,
    DispatchStatus,
    InstrumentGroup,
    RunStatus,
)
from nte_auction.domain.observations import SetupObservation
from tests.automation_test_helpers import (
    make_config,
    make_engine,
    make_ledger,
    make_setup_observation,
)
from tests.test_p7_automation import _ScriptedGroupWorld, _ScriptedRefillWorld


class _PartialCurrentSwitchWorld(_ScriptedRefillWorld):
    """当前组=旧组且部分使用（情况2）；补全后再切换到配置目标组。"""

    group_attempts: int

    def __init__(self, config, setup: SetupObservation) -> None:
        super().__init__(
            config,
            setup=setup,
            dispatch_sequence=(DispatchStatus.SENT,),
            confirm_refill=True,
        )
        self.group_attempts = 0

    def select_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        self.group_attempts += 1
        self._hand_guard("select_instrument_group")
        receipt = InputReceipt(
            attempt_id=attempt_id,
            action=ActionKind.SELECT_INSTRUMENT_GROUP,
            target=group.value,
            round_no=0,
            dispatch_status=DispatchStatus.SENT,
            sent_at=float(self.clock.monotonic()),
        )
        self.receipts.append(receipt)
        self.setup = replace(
            self.setup,
            instrument_group=group,
            available_instrument_ids=group.instruments,
        )
        self._after_side_effect("select_instrument_group")
        return receipt


class Bug1SetupOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def test_first_game_case2_refills_current_group_then_switches(self) -> None:
        config = make_config(max_games=1)
        wrong = InstrumentGroup.APPRAISAL_ADVANCED
        if config.instrument_group is wrong:
            wrong = InstrumentGroup.GENERAL_ADVANCED
        setup = replace(
            make_setup_observation(config),
            instrument_group=wrong,
            # 真实眼睛情况2 口径：只知“一键补全”存在，不判断哪件已用/可用。
            available_instrument_ids=(),
            needs_refill=True,
        )
        world = _PartialCurrentSwitchWorld(config, setup)
        outcome = make_engine(world, make_ledger(self._tmp.name)).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(world.refill_attempts, 1)
        self.assertEqual(world.group_attempts, 1)
        self.assertEqual(
            [call for call in world.hand_calls if call in (
                "refill_instruments", "select_instrument_group", "start_game"
            )],
            ["refill_instruments", "select_instrument_group", "start_game"],
        )
        refill_receipts = [
            r for r in world.receipts if r.action is ActionKind.REFILL_INSTRUMENTS
        ]
        self.assertEqual(len(refill_receipts), 1)
        self.assertEqual(
            refill_receipts[0].target,
            ",".join(item.value for item in wrong.instruments),
        )
        self.assertIs(world.setup.instrument_group, config.instrument_group)
        self.assertEqual(len(world.saved_records), 1)

    def test_first_game_case3_complete_wrong_group_switches_without_refill(self) -> None:
        config = make_config(max_games=1)
        wrong = InstrumentGroup.APPRAISAL_ADVANCED
        if config.instrument_group is wrong:
            wrong = InstrumentGroup.GENERAL_ADVANCED
        setup = replace(
            make_setup_observation(config),
            instrument_group=wrong,
            available_instrument_ids=wrong.instruments,
        )
        world = _ScriptedGroupWorld(
            config,
            setup=setup,
            dispatch_sequence=(DispatchStatus.SENT,),
            confirm_switch=True,
        )
        outcome = make_engine(world, make_ledger(self._tmp.name)).run()
        self.assertIs(outcome.status, RunStatus.COMPLETED)
        self.assertNotIn("refill_instruments", world.hand_calls)
        self.assertEqual(world.hand_calls.count("select_instrument_group"), 1)
        self.assertIs(world.setup.instrument_group, config.instrument_group)
        self.assertEqual(len(world.saved_records), 1)


if __name__ == "__main__":
    unittest.main()
