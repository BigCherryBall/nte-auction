"""运行期安全动作账本测试：持久化、状态转换、未决阻断数据与原子文件内容。"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from nte_auction.automation.action_ledger import ActionLedgerError, JsonActionLedger
from nte_auction.domain.actions import ActiveGameMarker
from nte_auction.domain.enums import ActionKind, ActionLedgerStatus

from tests.automation_test_helpers import ManualClock, make_pending_bid_entry


class JsonActionLedgerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "ledger.json"
        self.ledger = JsonActionLedger(self.path)

    def test_empty_ledger_has_no_pending_or_active_marker(self) -> None:
        self.assertEqual(self.ledger.pending_actions(), ())
        self.assertIsNone(self.ledger.active_game())
        self.assertEqual(self.ledger.entries_for_game("g"), ())
        self.assertFalse(self.ledger.has_action("g", 1, ActionKind.SUBMIT_BID))

    def test_planned_to_sent_to_confirmed_survives_reload(self) -> None:
        entry = make_pending_bid_entry()
        self.ledger.plan(entry)
        self.assertEqual(len(self.ledger.pending_actions()), 1)
        reloaded = JsonActionLedger(self.path)
        self.assertEqual(reloaded.pending_actions()[0].status, ActionLedgerStatus.PLANNED)

        sent = self.ledger.mark_sent(entry.attempt_id, 111.5)
        self.assertIs(sent.status, ActionLedgerStatus.SENT)
        self.assertEqual(sent.sent_at, 111.5)
        self.assertTrue(reloaded.has_action("old-run-g01", 1, ActionKind.SUBMIT_BID))

        uncertain = self.ledger.mark_status(
            entry.attempt_id, ActionLedgerStatus.UNCERTAIN, "未确认"
        )
        self.assertIs(uncertain.status, ActionLedgerStatus.UNCERTAIN)
        self.assertEqual(len(self.ledger.pending_actions()), 1)
        confirmed = self.ledger.mark_status(
            entry.attempt_id, ActionLedgerStatus.CONFIRMED
        )
        self.assertIs(confirmed.status, ActionLedgerStatus.CONFIRMED)
        self.assertEqual(self.ledger.pending_actions(), ())
        self.assertEqual(
            reloaded.entries_for_game("old-run-g01")[0].status,
            ActionLedgerStatus.CONFIRMED,
        )

    def test_duplicate_attempt_or_same_round_action_is_rejected(self) -> None:
        first = make_pending_bid_entry()
        self.ledger.plan(first)
        duplicate_attempt = replace(first, original_amount=600_000)
        with self.assertRaises(ActionLedgerError):
            self.ledger.plan(duplicate_attempt)
        same_action_other_attempt = replace(first, attempt_id="another-attempt")
        with self.assertRaises(ActionLedgerError):
            self.ledger.plan(same_action_other_attempt)
        different_round = replace(
            first,
            attempt_id="round-2-bid",
            round_no=2,
            amount=600_000,
            original_amount=600_000,
        )
        self.ledger.plan(different_round)
        self.assertEqual(len(self.ledger.pending_actions()), 2)

    def test_invalid_status_transitions_are_rejected(self) -> None:
        entry = make_pending_bid_entry()
        self.ledger.plan(entry)
        with self.assertRaises(ActionLedgerError):
            self.ledger.mark_status(entry.attempt_id, ActionLedgerStatus.SENT)
        self.ledger.mark_sent(entry.attempt_id, 101.0)
        with self.assertRaises(ActionLedgerError):
            self.ledger.mark_sent(entry.attempt_id, 102.0)
        self.ledger.mark_status(entry.attempt_id, ActionLedgerStatus.CONFIRMED)
        with self.assertRaises(ActionLedgerError):
            self.ledger.mark_status(entry.attempt_id, ActionLedgerStatus.FAILED)
        with self.assertRaises(ActionLedgerError):
            self.ledger.mark_sent("no-such-attempt", 1.0)
        with self.assertRaises(ActionLedgerError):
            self.ledger.mark_status("no-such-attempt", ActionLedgerStatus.FAILED)

    def test_resolve_pending_by_user_only_affects_pending(self) -> None:
        planned = make_pending_bid_entry()
        other = replace(
            planned,
            attempt_id="confirmed-one",
            round_no=2,
            status=ActionLedgerStatus.CONFIRMED,
        )
        self.ledger.plan(planned)
        self.ledger.plan(other)
        self.assertEqual(self.ledger.resolve_pending_by_user(), 1)
        self.assertEqual(self.ledger.pending_actions(), ())
        entries = self.ledger.entries_for_game("old-run-g01")
        by_id = {entry.attempt_id: entry for entry in entries}
        self.assertIs(
            by_id["old-submit"].status,
            ActionLedgerStatus.RESOLVED_BY_USER,
        )
        self.assertIs(
            by_id["confirmed-one"].status, ActionLedgerStatus.CONFIRMED
        )
        self.assertEqual(self.ledger.resolve_pending_by_user(), 0)

    def test_active_marker_roundtrip_clear_and_no_overwrite(self) -> None:
        marker = ActiveGameMarker(
            run_id="run",
            game_id="run-g01",
            game_index=1,
            round_no=2,
            started_at=ManualClock().utc_now(),
        )
        self.ledger.set_active_game(marker)
        self.assertEqual(JsonActionLedger(self.path).active_game(), marker)
        with self.assertRaises(ActionLedgerError):
            self.ledger.set_active_game(
                replace(marker, game_id="run-g02", game_index=2)
            )
        self.ledger.clear_active_game()
        self.assertIsNone(self.ledger.active_game())

    def test_clear_game_removes_its_actions_and_matching_marker(self) -> None:
        entry = make_pending_bid_entry()
        self.ledger.plan(entry)
        marker = ActiveGameMarker(
            run_id="old-run",
            game_id="old-run-g01",
            game_index=1,
            round_no=1,
            started_at=ManualClock().utc_now(),
        )
        self.ledger.set_active_game(marker)
        self.assertEqual(self.ledger.clear_game("old-run-g01"), 1)
        self.assertEqual(self.ledger.pending_actions(), ())
        self.assertIsNone(self.ledger.active_game())
        self.assertEqual(self.ledger.clear_game("old-run-g01"), 0)

    def test_corrupt_or_wrong_schema_file_raises_ledger_error(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ActionLedgerError):
            self.ledger.pending_actions()
        self.path.write_text(
            json.dumps({"schema_version": 99, "entries": [], "active_game": None}),
            encoding="utf-8",
        )
        with self.assertRaises(ActionLedgerError):
            self.ledger.active_game()

    def test_file_is_utf8_json_without_temporary_leftover(self) -> None:
        self.ledger.plan(
            make_pending_bid_entry(
                attempt_id="中文-attempt", game_id="中文-game"
            )
        )
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema_version"], 1)
        self.assertEqual(raw["entries"][0]["attempt_id"], "中文-attempt")
        self.assertFalse(
            (self.path.parent / (self.path.name + ".tmp")).exists()
        )


if __name__ == "__main__":
    unittest.main()
