"""P3 感知结果 → 领域观测/模型输入适配器的安全校验测试（不跑 OCR）。"""

from __future__ import annotations

import unittest
from dataclasses import replace

from nte_auction.adapter.perception import (
    PerceptionAssemblyError,
    bidding_input_from_read,
    estimation_input_from_read,
    page_observation_from_read,
    report_observation_from_read,
    round_observation_from_read,
    settlement_observation_from_read,
    setup_observation_from_read,
)
from nte_auction.domain.enums import (
    BoxType,
    GameResult,
    InstrumentGroup,
    PageKind,
    Venue,
)
from nte_auction.models.bidding import (
    AssistantRole,
    BudgetRule,
    Player,
)
from nte_auction.models.catalog import ItemType, Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.contracts import (
    GridItem,
    TotalCount,
)
from nte_auction.perception.frame import FrameQuality
from nte_auction.perception.grid import (
    GridCaptureResult,
    GridReconciliation,
    GridReconciliationStatus,
)
from nte_auction.perception.hud import (
    ReportHudObservation,
    ReportRowObservation,
    ScreenRead,
    SettlementHudObservation,
    SetupHudObservation,
)
from nte_auction.perception.observations import (
    RevealedBid,
    RevealedBidKind,
    RoundDisplayMode,
    RoundHudObservation,
)
from nte_auction.perception.page import HomeOverlay, PageMatch, RoundOverlay

from tests.automation_test_helpers import make_valuation_output


def _player(
    name: str,
    *,
    is_myself: bool,
    history: tuple[int, ...] = (),
    assistant: AssistantRole = AssistantRole.UNKNOWN,
    has_exited: bool = False,
) -> Player:
    padded: tuple[int, ...] = history + (0,) * (6 - len(history))
    return Player(
        name=name,
        assistant=assistant,
        is_myself=is_myself,
        has_exited=has_exited,
        bidding_history=padded,
        instrument_history=(0, 0, 0, 0, 0, 0),
    )


def _players(
    *,
    self_index: int = 0,
    histories: tuple[tuple[int, ...], ...] = ((), (), (), ()),
) -> tuple[Player, ...]:
    opponent_names: tuple[str, ...] = ("对手甲", "对手乙", "对手丙")
    result: list[Player] = []
    opponent_cursor: int = 0
    for index in range(4):
        if index == self_index:
            name: str = "自己"
            is_myself: bool = True
        else:
            name = opponent_names[opponent_cursor]
            opponent_cursor += 1
            is_myself = False
        result.append(
            _player(
                name,
                is_myself=is_myself,
                history=histories[index],
            )
        )
    return tuple(result)


def _round_hud(
    *,
    round_no: int = 2,
    buff: FieldBuff | None = FieldBuff.STANDARD,
    box: BoxType | None = BoxType.PEARL_COMPLETE,
    venue: Venue | None = Venue.PEARL,
    players: tuple[Player, ...] | None = None,
    display_mode: RoundDisplayMode = RoundDisplayMode.NORMAL,
    history_complete: bool = True,
    revealed_bids: tuple[RevealedBid | None, ...] = (None, None, None, None),
    overlay: RoundOverlay = RoundOverlay.NONE,
    issues: tuple[str, ...] = (),
) -> RoundHudObservation:
    effective_players: tuple[Player, ...] = players if players is not None else _players()
    return RoundHudObservation(
        round_no=round_no,
        buff=buff,
        box=box,
        venue=venue,
        assistant=AssistantRole.UNKNOWN,
        system_estimate=100_000,
        assets=1_000_000,
        countdown_seconds=20,
        players=effective_players,
        infos=(TotalCount(n=12, is_public=True),),
        display_mode=display_mode,
        history_complete=history_complete,
        revealed_bids=revealed_bids,
        overlay=overlay,
        issues=issues,
    )


def _read(
    page: PageKind = PageKind.AUCTION_ROUND,
    round_no: int = 2,
    *,
    round_hud: RoundHudObservation | None = None,
    setup_hud: SetupHudObservation | None = None,
    settlement_hud: SettlementHudObservation | None = None,
    report_hud: ReportHudObservation | None = None,
    issues: tuple[str, ...] = (),
) -> ScreenRead:
    return ScreenRead(
        page=PageMatch(
            page=page,
            round_no=round_no if page is PageKind.AUCTION_ROUND else 0,
            confidence=1.0,
            signals=("synthetic",),
        ),
        tokens=(),
        round_hud=round_hud,
        setup_hud=setup_hud,
        settlement_hud=settlement_hud,
        report_hud=report_hud,
        issues=issues,
    )


def _grid(
    *,
    round_no: int = 2,
    system_estimate: int = 100_000,
    buff: FieldBuff | None = FieldBuff.STANDARD,
    complete: bool = True,
    verified: bool = True,
    status: GridReconciliationStatus = GridReconciliationStatus.EXACT,
    delta: int = 0,
    lower_bound: int = 100_000,
    issues: tuple[str, ...] = (),
    items: tuple[GridItem, ...] | None = None,
) -> GridCaptureResult:
    effective_items: tuple[GridItem, ...]
    if items is None:
        effective_items = (
            GridItem(
                pos=GridPos(0, 0),
                shape=GridShape(1, 1),
                item_id=1,
                value=1,
                quality=Quality.WHITE,
                item_type=ItemType.DAILY,
            ),
        )
    else:
        effective_items = items
    reconciliation: GridReconciliation = GridReconciliation(
        status=status,
        system_estimate=system_estimate,
        lower_bound=lower_bound,
        delta=delta,
        detail="synthetic reconciliation",
        buff=buff,
    )
    return GridCaptureResult(
        items=effective_items,
        pages=(),
        complete=complete,
        verified=verified,
        reconciliation=reconciliation,
        issues=issues,
        round_no=round_no,
        system_estimate=system_estimate,
        buff=buff,
    )


class PageObservationTest(unittest.TestCase):
    def test_quality_flags_propagate(self) -> None:
        read = _read(round_no=2, round_hud=_round_hud())
        observation = page_observation_from_read(
            read,
            FrameQuality(window_ok=False, foreground=False, stable=True),
        )
        self.assertEqual(observation.page, PageKind.AUCTION_ROUND)
        self.assertEqual(observation.round_no, 2)
        self.assertFalse(observation.window_ok)
        self.assertFalse(observation.foreground)
        self.assertTrue(observation.stable)


class RoundObservationAssemblyTest(unittest.TestCase):
    def test_happy_path_builds_domain_observation(self) -> None:
        hud = _round_hud()
        read = _read(round_hud=hud)
        result = round_observation_from_read(read, _grid())
        self.assertEqual(result.round_no, 2)
        self.assertEqual(result.venue, Venue.PEARL)
        self.assertEqual(result.box, BoxType.PEARL_COMPLETE)
        self.assertEqual(result.buff, FieldBuff.STANDARD)
        self.assertEqual(len(result.players), 4)
        self.assertEqual(len(result.grid), 1)
        self.assertEqual(len(result.infos), 1)
        self.assertEqual(result.system_estimate, 100_000)

    def test_round_mismatch_is_rejected(self) -> None:
        read = _read(round_hud=_round_hud(round_no=2))
        with self.assertRaisesRegex(PerceptionAssemblyError, "回合"):
            round_observation_from_read(read, _grid(round_no=3))
        page_mismatch = _read(round_no=2, round_hud=_round_hud(round_no=3))
        with self.assertRaisesRegex(PerceptionAssemblyError, "页面回合"):
            round_observation_from_read(page_mismatch, _grid(round_no=3))

    def test_bid_entry_overlay_is_rejected_as_complete_round(self) -> None:
        read = _read(round_hud=_round_hud(overlay=RoundOverlay.BID_ENTRY))
        with self.assertRaisesRegex(PerceptionAssemblyError, "弹层"):
            round_observation_from_read(read, _grid())

    def test_non_benign_hud_issues_are_fail_closed(self) -> None:
        for issue in (
            "history[1][1]: 全图(9999)与局部(1234)不一致，采用全图",
            "is_myself: 2 行橙色占比超阈值，取占比最高行",
            "info: 无法解析情报句",
            "assets: 未读到",
            "buff: 读到了但无法判定紫色/金色加倍",
        ):
            with self.subTest(issue=issue):
                read = _read(round_hud=_round_hud(issues=(issue,)))
                with self.assertRaisesRegex(PerceptionAssemblyError, "质量问题"):
                    round_observation_from_read(read, _grid())

    def test_benign_assistant_unknown_issue_is_allowed(self) -> None:
        issue: str = "assistant: 局内画面未提供可映射的官方角色名（置 UNKNOWN）"
        read = _read(round_hud=_round_hud(issues=(issue,)), issues=(issue,))
        observation = round_observation_from_read(read, _grid())
        self.assertEqual(observation.assistant, AssistantRole.UNKNOWN)

    def test_unverified_grid_is_rejected_unless_explicitly_allowed(self) -> None:
        read = _read(round_hud=_round_hud())
        mismatch = _grid(
            verified=False,
            status=GridReconciliationStatus.MISMATCH,
            delta=500,
            lower_bound=99_500,
            issues=("对账不一致",),
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "未通过对账"):
            round_observation_from_read(read, mismatch)
        allowed = round_observation_from_read(read, mismatch, require_verified=False)
        self.assertEqual(allowed.round_no, 2)

    def test_forged_verified_mismatch_object_is_not_accepted(self) -> None:
        read = _read(round_hud=_round_hud())
        forged = _grid(
            verified=True,
            status=GridReconciliationStatus.MISMATCH,
            delta=500,
            lower_bound=99_500,
            issues=("对账不一致",),
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "未通过对账"):
            round_observation_from_read(read, forged)

    def test_incomplete_grid_is_rejected_even_when_not_requiring_verified(self) -> None:
        read = _read(round_hud=_round_hud())
        incomplete = _grid(
            complete=False,
            verified=False,
            status=GridReconciliationStatus.INCOMPLETE,
            issues=("覆盖不完整",),
        )
        with self.assertRaises(PerceptionAssemblyError):
            round_observation_from_read(read, incomplete, require_verified=False)

    def test_reveal_mode_or_incomplete_history_is_rejected(self) -> None:
        read = _read(
            round_hud=_round_hud(
                display_mode=RoundDisplayMode.BID_REVEAL_COMPLETE,
                history_complete=False,
                revealed_bids=(
                    RevealedBid(0, RevealedBidKind.AMOUNT, "100,000", amount=100_000),
                    RevealedBid(1, RevealedBidKind.AMOUNT, "200,000", amount=200_000),
                    RevealedBid(2, RevealedBidKind.AMOUNT, "300,000", amount=300_000),
                    RevealedBid(3, RevealedBidKind.AMOUNT, "0", amount=0),
                ),
            )
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "公示"):
            round_observation_from_read(read, _grid())
        read_incomplete = _read(round_hud=_round_hud(history_complete=False))
        with self.assertRaisesRegex(PerceptionAssemblyError, "历史"):
            round_observation_from_read(read_incomplete, _grid())

    def test_missing_buff_or_venue_is_rejected(self) -> None:
        read_no_buff = _read(round_hud=_round_hud(buff=None))
        with self.assertRaisesRegex(PerceptionAssemblyError, "buff"):
            round_observation_from_read(read_no_buff, _grid(buff=None))
        read_no_venue = _read(round_hud=_round_hud(venue=None))
        with self.assertRaisesRegex(PerceptionAssemblyError, "会场"):
            round_observation_from_read(read_no_venue, _grid())

    def test_system_estimate_and_buff_consistency_are_checked(self) -> None:
        read = _read(round_hud=_round_hud())
        with self.assertRaisesRegex(PerceptionAssemblyError, "当前估价"):
            round_observation_from_read(read, _grid(system_estimate=99_999))
        with self.assertRaisesRegex(PerceptionAssemblyError, "buff"):
            round_observation_from_read(read, _grid(buff=FieldBuff.DARK))

    def test_future_history_placeholder_violation_is_rejected(self) -> None:
        players = _players()
        bad_self = replace(
            players[0],
            bidding_history=(1000, 2000, 0, 0, 0, 0),
        )
        read = _read(round_hud=_round_hud(players=(bad_self, *players[1:])))
        with self.assertRaisesRegex(PerceptionAssemblyError, "占位"):
            round_observation_from_read(read, _grid())

    def test_context_assistant_fills_self_role_only(self) -> None:
        read = _read(round_hud=_round_hud())
        result = round_observation_from_read(
            read,
            _grid(),
            assistant=AssistantRole.XIAOZHI,
        )
        self.assertEqual(result.assistant, AssistantRole.XIAOZHI)
        self.assertEqual(result.players[0].assistant, AssistantRole.XIAOZHI)
        self.assertEqual(result.players[1].assistant, AssistantRole.UNKNOWN)

    def test_model_inputs_can_be_assembled_from_perception_results(self) -> None:
        read = _read(round_hud=_round_hud())
        grid = _grid()
        estimation = estimation_input_from_read(read, grid)
        self.assertEqual(estimation.round, 2)
        self.assertEqual(estimation.system_estimate, 100_000)
        self.assertEqual(len(estimation.grid), 1)
        valuation = make_valuation_output(100_000)
        bidding = bidding_input_from_read(
            read,
            grid,
            valuation,
            BudgetRule(),
        )
        self.assertEqual(bidding.round, 2)
        self.assertEqual(len(bidding.players), 4)
        self.assertEqual(bidding.players[0].bidding_history[0], 0)

    def test_dark_multi_round_bidding_needs_actual_own_bid_history(self) -> None:
        players: tuple[Player, ...] = (
            Player(
                name="自己",
                assistant=AssistantRole.UNKNOWN,
                is_myself=True,
                has_exited=False,
                bidding_history=(1, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
            Player(
                name="对手甲",
                assistant=AssistantRole.UNKNOWN,
                is_myself=False,
                has_exited=False,
                bidding_history=(4, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
            Player(
                name="对手乙",
                assistant=AssistantRole.UNKNOWN,
                is_myself=False,
                has_exited=False,
                bidding_history=(3, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
            Player(
                name="对手丙",
                assistant=AssistantRole.UNKNOWN,
                is_myself=False,
                has_exited=False,
                bidding_history=(2, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
        )
        read = _read(
            round_hud=_round_hud(round_no=2, buff=FieldBuff.DARK, players=players)
        )
        grid = _grid(buff=FieldBuff.DARK, round_no=2)
        valuation = make_valuation_output(100_000)
        with self.assertRaisesRegex(PerceptionAssemblyError, "own_bidding_history"):
            bidding_input_from_read(read, grid, valuation, BudgetRule())
        actual: tuple[int, ...] = (700_000, 0, 0, 0, 0, 0)
        model_input = bidding_input_from_read(
            read,
            grid,
            valuation,
            BudgetRule(),
            own_bidding_history=actual,
        )
        self.assertEqual(model_input.own_bidding_history, actual)
        self.assertEqual(model_input.players[0].bidding_history, (1, 0, 0, 0, 0, 0))


class ReportMappingTest(unittest.TestCase):
    def _report_read(
        self,
        rows: tuple[ReportRowObservation, ...],
        *,
        issues: tuple[str, ...] = (),
    ) -> ScreenRead:
        return _read(
            PageKind.REPORT,
            report_hud=ReportHudObservation(rows=rows, issues=issues),
        )

    def test_rows_map_to_non_self_indices_by_unique_name_when_self_not_first(self) -> None:
        round_read = _read(
            round_hud=_round_hud(
                players=_players(
                    self_index=2,
                    histories=((1000, 0), (0, 0), (0, 0), (0, 0)),
                )
            )
        )
        # 玩家顺序：0=对手甲，1=对手乙，2=自己，3=对手丙。
        # 举报行即使顺序不同，昵称唯一匹配也应映射到真实索引 3,0,1。
        rows: tuple[ReportRowObservation, ...] = (
            ReportRowObservation("101", "对手丙", 3, level_read_ok=True),
            ReportRowObservation("102", "对手甲", 1, level_read_ok=True),
            ReportRowObservation("103", "对手乙", 2, level_read_ok=True),
        )
        mapped = report_observation_from_read(self._report_read(rows), round_read)
        self.assertEqual(
            tuple((level.player_index, level.level) for level in mapped.levels),
            ((3, 3), (0, 1), (1, 2)),
        )

    def test_unmatched_rows_do_not_fall_back_to_position_guess(self) -> None:
        round_read = _read(
            round_hud=_round_hud(
                players=_players(
                    self_index=2,
                    histories=((1000, 0), (0, 0), (0, 0), (0, 0)),
                )
            )
        )
        rows: tuple[ReportRowObservation, ...] = (
            ReportRowObservation("101", "模糊A", 4, level_read_ok=True),
            ReportRowObservation("102", "模糊B", 5, level_read_ok=True),
            ReportRowObservation("103", "模糊C", 6, level_read_ok=True),
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "唯一匹配"):
            report_observation_from_read(self._report_read(rows), round_read)

    def test_name_mapping_handles_ocr_suffix_noise(self) -> None:
        round_read = _read(
            round_hud=_round_hud(
                players=_players(
                    self_index=0,
                    histories=((1000, 0), (0, 0), (0, 0), (0, 0)),
                )
            )
        )
        rows = (
            ReportRowObservation("1", "对手甲某某称号", 10, level_read_ok=True),
            ReportRowObservation("2", "对手乙", 11, level_read_ok=True),
            ReportRowObservation("3", "对手丙", 12, level_read_ok=True),
        )
        mapped = report_observation_from_read(self._report_read(rows), round_read)
        self.assertEqual(
            tuple((level.player_index, level.level) for level in mapped.levels),
            ((1, 10), (2, 11), (3, 12)),
        )

    def test_unread_level_is_never_treated_as_exited(self) -> None:
        round_read = _read(round_hud=_round_hud())
        rows = (
            ReportRowObservation("1", "对手甲", 10, level_read_ok=True),
            ReportRowObservation("2", "对手乙", 0, level_read_ok=False),
            ReportRowObservation("3", "对手丙", 12, level_read_ok=True),
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "未成功读取"):
            report_observation_from_read(self._report_read(rows), round_read)

    def test_unread_level_issue_is_rejected(self) -> None:
        round_read = _read(round_hud=_round_hud())
        rows = (
            ReportRowObservation("1", "对手甲", 10, level_read_ok=True),
            ReportRowObservation("2", "对手乙", 10, level_read_ok=True),
            ReportRowObservation("3", "对手丙", 10, level_read_ok=True),
        )
        read = self._report_read(rows, issues=("report[row@x]: 等级未读到",))
        with self.assertRaisesRegex(PerceptionAssemblyError, "未读到的等级"):
            report_observation_from_read(read, round_read)

    def test_row_count_mismatch_is_rejected(self) -> None:
        round_read = _read(round_hud=_round_hud())
        rows = (
            ReportRowObservation("1", "对手甲", 10, level_read_ok=True),
            ReportRowObservation("2", "对手乙", 10, level_read_ok=True),
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "对手"):
            report_observation_from_read(self._report_read(rows), round_read)


class SettlementAssemblyTest(unittest.TestCase):
    def _settlement_read(
        self,
        *,
        winner_name: str = "自己",
        deal_price: int = 500_000,
        actual_value: int = 100_000,
        profit_loss: int = -400_000,
        bonus: int = 0,
        system_estimate: int = 100_000,
        assets: int = 1_000_000,
        assistant: AssistantRole = AssistantRole.XIAOZHI,
        issues: tuple[str, ...] = (),
    ) -> ScreenRead:
        hud = SettlementHudObservation(
            winner_name=winner_name,
            deal_price=deal_price,
            actual_value=actual_value,
            profit_loss=profit_loss,
            bonus=bonus,
            system_estimate=system_estimate,
            assets=assets,
            assistant=assistant,
            issues=issues,
        )
        return _read(PageKind.AUCTION_SETTLEMENT, settlement_hud=hud)

    def test_self_won_and_other_won(self) -> None:
        read = self._settlement_read()
        result = settlement_observation_from_read(read, _grid(), self_name="自己")
        self.assertIs(result.result, GameResult.SELF_WON)
        self.assertEqual(result.winner_name, "自己")
        self.assertEqual(result.deal_price, 500_000)
        self.assertEqual(result.profit_loss, -400_000)

        other = self._settlement_read(winner_name="对手甲")
        result2 = settlement_observation_from_read(other, _grid(), self_name="自己")
        self.assertIs(result2.result, GameResult.OTHER_WON)

    def test_unverified_final_grid_is_rejected_by_default(self) -> None:
        read = self._settlement_read()
        mismatch = _grid(
            verified=False,
            status=GridReconciliationStatus.MISMATCH,
            delta=-200,
            lower_bound=100_200,
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "对账校验"):
            settlement_observation_from_read(read, mismatch, self_name="自己")
        allowed = settlement_observation_from_read(
            read,
            mismatch,
            self_name="自己",
            require_verified_grid=False,
        )
        self.assertEqual(len(allowed.final_grid), 1)

    def test_incomplete_final_grid_is_rejected_even_when_unverified_allowed(self) -> None:
        read = self._settlement_read()
        incomplete = _grid(
            complete=False,
            verified=False,
            status=GridReconciliationStatus.INCOMPLETE,
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "不完整"):
            settlement_observation_from_read(
                read,
                incomplete,
                self_name="自己",
                require_verified_grid=False,
            )

    def test_missing_self_name_and_blank_winner_are_rejected(self) -> None:
        read = self._settlement_read()
        with self.assertRaisesRegex(PerceptionAssemblyError, "self_name"):
            settlement_observation_from_read(read, _grid(), self_name="  ")
        blank = self._settlement_read(winner_name="")
        with self.assertRaisesRegex(PerceptionAssemblyError, "胜者"):
            settlement_observation_from_read(blank, _grid(), self_name="自己")

    def test_unread_required_settlement_field_is_rejected(self) -> None:
        read = self._settlement_read(issues=("deal_price: 未读到",))
        with self.assertRaisesRegex(PerceptionAssemblyError, "deal_price"):
            settlement_observation_from_read(read, _grid(), self_name="自己")

    def test_actual_value_estimate_contradiction_is_rejected(self) -> None:
        read = self._settlement_read(actual_value=100_000)
        with self.assertRaisesRegex(PerceptionAssemblyError, "实际价值"):
            settlement_observation_from_read(
                read,
                _grid(system_estimate=99_000),
                self_name="自己",
            )

    def test_profit_equation_contradiction_is_rejected(self) -> None:
        read = self._settlement_read(profit_loss=-123)
        with self.assertRaisesRegex(PerceptionAssemblyError, "利润"):
            settlement_observation_from_read(read, _grid(), self_name="自己")

    def test_normalized_self_name_still_maps_to_self_won(self) -> None:
        read = self._settlement_read(winner_name=" 自己 ")
        result = settlement_observation_from_read(read, _grid(), self_name=" 自己")
        self.assertIs(result.result, GameResult.SELF_WON)

    def test_symbol_only_names_do_not_collapse_to_self_won(self) -> None:
        read = self._settlement_read(winner_name="!!!")
        with self.assertRaisesRegex(PerceptionAssemblyError, "归一化后为空"):
            settlement_observation_from_read(read, _grid(), self_name="...")


class SetupAssemblyTest(unittest.TestCase):
    def _setup_read(self, *, overlay: HomeOverlay = HomeOverlay.NONE) -> ScreenRead:
        hud = SetupHudObservation(
            overlay=overlay,
            venue=Venue.PEARL,
            assistant=AssistantRole.XIAOZHI,
            instrument_group=InstrumentGroup.SUPREME,
            assets=1_000_000,
            issues=(),
        )
        return _read(PageKind.AUCTION_HOME, setup_hud=hud)

    def test_builds_setup_observation_with_explicit_available_instruments(self) -> None:
        instruments = InstrumentGroup.SUPREME.instruments
        result = setup_observation_from_read(
            self._setup_read(),
            available_instrument_ids=instruments,
        )
        self.assertEqual(result.venue, Venue.PEARL)
        self.assertEqual(result.assistant, AssistantRole.XIAOZHI)
        self.assertEqual(result.instrument_group, InstrumentGroup.SUPREME)
        self.assertEqual(result.available_instrument_ids, instruments)

    def test_setup_does_not_guess_availability(self) -> None:
        with self.assertRaisesRegex(PerceptionAssemblyError, "不能为空"):
            setup_observation_from_read(
                self._setup_read(),
                available_instrument_ids=(),
            )
        with self.assertRaisesRegex(PerceptionAssemblyError, "InstrumentId"):
            setup_observation_from_read(
                self._setup_read(),
                available_instrument_ids=("至尊鉴定仪器",),
            )


if __name__ == "__main__":
    unittest.main()
