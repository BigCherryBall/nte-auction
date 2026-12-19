"""P3 离线回放：真实截图 → OCR/HUD + 三页网格 → 领域观测/模型输入。

默认套件只读一组代表性真实截图（含新旧三页与举报/结算）以控制耗时；设置
``NTE_PERCEPTION_FULL_REPLAY=1`` 时另跑全部 28+7 张夹具的页面分类回归。
"""

from __future__ import annotations

import os
import unittest
from dataclasses import replace

from nte_auction.adapter.inputs import (
    build_bidding_input,
    build_estimation_input,
)
from nte_auction.adapter.perception import (
    report_observation_from_read,
    round_observation_from_read,
)
from nte_auction.domain.enums import BoxType, PageKind, Venue
from nte_auction.domain.observations import RoundObservation
from nte_auction.models.bidding import BudgetRule
from nte_auction.models.bidding.simple_linear import SimpleLinearBiddingModel
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.single_cell_average import SingleCellAverageModel
from nte_auction.perception.frame import Frame
from nte_auction.perception.grid import GridCaptureResult, GridReconciliationStatus
from nte_auction.perception.hud import ReadOnlyInterpreter
from nte_auction.perception.observations import RoundDisplayMode
from nte_auction.perception.observe import FrameObservation

from tests.perception_fixture_support import (
    list_new_shots,
    list_old_shots,
    load_new_shot,
    load_new_shot_frame,
    load_old_shot,
    load_old_shot_frame,
)
from nte_auction.perception.observe import observe_frame, merge_observed_grid


class CurrentGridRoundReplayTest(unittest.TestCase):
    """当前版本 R1 天黑了：同一回合三页 → 完整网格 → 真实模型输入。"""

    frames: list[Frame]
    observation: FrameObservation
    grid: GridCaptureResult
    round_observation: RoundObservation

    @classmethod
    def setUpClass(cls) -> None:
        names: tuple[str, ...] = ("网格-顶.png", "网格-中.png", "网格-底.png")
        cls.frames = [
            load_new_shot_frame(name, frame_id=index, batch_id=7)
            for index, name in enumerate(names)
        ]
        interpreter = ReadOnlyInterpreter()
        cls.observation = observe_frame(cls.frames[0], interpreter)
        read = cls.observation.read
        hud = read.round_hud
        if hud is None:
            raise AssertionError("网格-顶.png 未解析出回合 HUD")
        cls.grid = merge_observed_grid(
            cls.frames,
            system_estimate=hud.system_estimate,
            buff=hud.buff,
            round_no=hud.round_no,
        )
        cls.round_observation = round_observation_from_read(read, cls.grid)

    def test_round_page_fields_match_current_screenshot(self) -> None:
        read = self.observation.read
        hud = read.round_hud
        assert hud is not None
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 1)
        self.assertEqual(hud.round_no, 1)
        self.assertIs(hud.buff, FieldBuff.DARK)
        self.assertIs(hud.box, BoxType.PEARL_FINE)
        self.assertIs(hud.venue, Venue.PEARL)
        self.assertEqual(hud.system_estimate, 165_996)
        self.assertEqual(hud.assets, 226_832_910)
        self.assertEqual(hud.countdown_seconds, 31)
        self.assertIs(hud.display_mode, RoundDisplayMode.NORMAL)
        self.assertTrue(hud.history_complete)
        self.assertEqual(
            [player.name for player in hud.players],
            ["爱愿妖精", "614", "黑岩", "良子（研升专版"],
        )
        self.assertEqual([p.is_myself for p in hud.players], [True, False, False, False])

    def test_three_pages_align_cover_and_reconcile_exactly(self) -> None:
        result = self.grid
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.reconciliation.lower_bound, 165_996)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(len(result.items), 17)
        self.assertEqual(result.round_no, 1)
        self.assertEqual(result.system_estimate, 165_996)
        self.assertIs(result.buff, FieldBuff.DARK)
        offsets = [round(page.abs_offset_px, 1) for page in result.pages]
        self.assertEqual(offsets[:2], [0.0, 563.0])
        self.assertAlmostEqual(result.pages[2].abs_offset_px, 844.35, places=2)
        self.assertEqual(result.issues, ())

    def test_items_keep_geometry_identity_quality_and_value(self) -> None:
        by_position = {
            (item.pos.row, item.pos.col): item
            for item in self.grid.items
            if item.pos is not None
        }
        ball = by_position[(0, 8)]
        self.assertEqual(ball.item_id, 24)  # 崭新限量排球
        self.assertEqual(ball.value, 88_600)
        self.assertEqual((ball.shape.rows, ball.shape.cols), (2, 2))
        ring = by_position[(0, 3)]
        self.assertEqual(ring.item_id, 52)  # 灿金环
        self.assertEqual((ring.shape.rows, ring.shape.cols), (2, 1))
        fish = by_position[(6, 0)]
        self.assertEqual(fish.value, 9_952)
        self.assertEqual((fish.shape.rows, fish.shape.cols), (5, 5))
        # 灰轮廓 / 彩色未知身份仍需保留至少一条结构信息。
        self.assertTrue(all(item.shape is not None for item in self.grid.items))

    def test_round_observation_and_model_inputs_replay(self) -> None:
        observation = self.round_observation
        self.assertEqual(observation.round_no, 1)
        self.assertIs(observation.venue, Venue.PEARL)
        self.assertIs(observation.buff, FieldBuff.DARK)
        self.assertEqual(len(observation.grid), 17)
        self.assertEqual(len(observation.players), 4)
        self.assertEqual(observation.assets, 226_832_910)
        self.assertEqual(observation.system_estimate, 165_996)
        self.assertTrue(
            all(player.bidding_history == (0, 0, 0, 0, 0, 0) for player in observation.players)
        )

        estimation_input = build_estimation_input(observation)
        self.assertEqual(estimation_input.round, 1)
        self.assertEqual(len(estimation_input.grid), 17)
        self.assertIs(estimation_input.buff, FieldBuff.DARK)
        valuation = SingleCellAverageModel().forward(estimation_input)
        self.assertEqual(valuation.reliability.value, "ok")
        self.assertGreater(valuation.distribution.mean, 0)

        bidding_input = build_bidding_input(
            observation,
            valuation,
            BudgetRule(),
            observation.players,
        )
        self.assertEqual(bidding_input.round, 1)
        self.assertEqual(bidding_input.factor, 2.0)
        self.assertEqual(len(bidding_input.players), 4)
        bid = SimpleLinearBiddingModel().forward(bidding_input)
        self.assertGreater(bid.bid_decision, 0)
        self.assertEqual(bid.bid_decision, 716_374)

    def test_page_observation_quality_matches_frame(self) -> None:
        page = self.observation.page_observation()
        self.assertIs(page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(page.round_no, 1)
        self.assertTrue(page.is_trustworthy)

    def test_grid_frames_must_share_batch_and_be_trustworthy(self) -> None:
        with self.assertRaisesRegex(ValueError, "batch_id"):
            merge_observed_grid(
                (
                    self.frames[0],
                    replace(self.frames[1], batch_id=99),
                    self.frames[2],
                ),
                system_estimate=165_996,
                buff=FieldBuff.DARK,
                round_no=1,
            )
        untrusted = replace(
            self.frames[1],
            quality=replace(self.frames[1].quality, foreground=False),
        )
        with self.assertRaisesRegex(ValueError, "不可信"):
            merge_observed_grid(
                (self.frames[0], untrusted, self.frames[2]),
                system_estimate=165_996,
                buff=FieldBuff.DARK,
                round_no=1,
            )


class OldGridRoundReplayTest(unittest.TestCase):
    """旧 2560×1440 三页（画面旧 UI/旧命名）仍可对齐、对账并读 HUD。"""

    frames: list[Frame]
    observation: FrameObservation
    grid: GridCaptureResult

    @classmethod
    def setUpClass(cls) -> None:
        names: tuple[str, ...] = (
            "对局2-第二回合.png",
            "对局2-第二回合仓库拉到中.png",
            "对局2-第二回合仓库拉到底.png",
        )
        cls.frames = [
            load_old_shot_frame(name, frame_id=index, batch_id=8)
            for index, name in enumerate(names)
        ]
        cls.observation = observe_frame(cls.frames[0], ReadOnlyInterpreter())
        hud = cls.observation.read.round_hud
        if hud is None:
            raise AssertionError("旧三页顶页未解析出回合 HUD")
        cls.grid = merge_observed_grid(
            cls.frames,
            system_estimate=hud.system_estimate,
            buff=hud.buff,
            round_no=hud.round_no,
        )

    def test_old_screen_hud_and_old_names_are_supported(self) -> None:
        read = self.observation.read
        hud = read.round_hud
        assert hud is not None
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(hud.round_no, 2)
        self.assertIs(hud.buff, FieldBuff.GOLD_DOUBLE)
        self.assertIs(hud.box, BoxType.PEARL_RUSTED)
        self.assertEqual(hud.system_estimate, 108_307)
        self.assertEqual(hud.assets, 229_841_303)
        self.assertEqual(
            [player.bidding_history[:1] for player in hud.players],
            [(700_000,), (690_000,), (667_000,), (1_250_000,)],
        )
        self.assertEqual([p.is_myself for p in hud.players], [False, True, False, False])
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)

    def test_old_three_page_grid_still_reconciles_exact(self) -> None:
        result = self.grid
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.reconciliation.lower_bound, 108_307)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(len(result.items), 12)
        self.assertEqual(
            [round(page.abs_offset_px, 1) for page in result.pages[:2]],
            [0.0, 289.0],
        )
        self.assertAlmostEqual(result.pages[2].abs_offset_px, 844.35, places=2)
        by_position = {
            (item.pos.row, item.pos.col): item
            for item in result.items
            if item.pos is not None
        }
        self.assertEqual(by_position[(0, 9)].item_id, 167)  # 蓝釉瓶
        self.assertEqual(by_position[(5, 5)].item_id, 90)  # 寻星者望远镜
        observation = round_observation_from_read(self.observation.read, result)
        self.assertEqual(observation.round_no, 2)
        self.assertIs(observation.buff, FieldBuff.GOLD_DOUBLE)
        self.assertEqual(len(observation.grid), 12)


class ReportMappingActualTest(unittest.TestCase):
    """4 楼/举报界面来自同一局：举报 3 行不含自己，映射到 1,2,3。"""

    @classmethod
    def setUpClass(cls) -> None:
        observer = ReadOnlyInterpreter()
        cls.round_read = observe_frame(
            load_new_shot_frame("拍卖局内-4楼退出-出价为0.png", frame_id=10),
            observer,
        ).read
        cls.report_read = observe_frame(
            load_new_shot_frame("拍卖局内-举报界面-退出的路人等级为0.png", frame_id=11),
            observer,
        ).read

    def test_report_rows_map_to_opponent_indices(self) -> None:
        report_hud = self.report_read.report_hud
        assert report_hud is not None
        self.assertEqual(len(report_hud.rows), 3)
        self.assertEqual([row.uid for row in report_hud.rows], [
            "216003401031",
            "215029475034",
            "215087316011",
        ])
        self.assertEqual([row.level for row in report_hud.rows], [59, 59, 0])
        self.assertTrue(all(row.level_read_ok for row in report_hud.rows))
        report = report_observation_from_read(self.report_read, self.round_read)
        self.assertEqual(
            [(level.player_index, level.level) for level in report.levels],
            [(1, 59), (2, 59), (3, 0)],
        )


class SettlementActualTest(unittest.TestCase):
    """结算屏真实字段（含负收益与“奖励金获取：0”）。"""

    def test_self_won_and_other_won_values(self) -> None:
        interpreter = ReadOnlyInterpreter()
        self_won = observe_frame(
            load_new_shot_frame("拍卖结算-我拿下.png", frame_id=20),
            interpreter,
        ).read
        other_won = observe_frame(
            load_new_shot_frame("拍卖结算-别人拿下.png", frame_id=21),
            interpreter,
        ).read
        hud = self_won.settlement_hud
        assert hud is not None
        self.assertIs(self_won.page.page, PageKind.AUCTION_SETTLEMENT)
        self.assertEqual(hud.winner_name, "爱愿妖精")
        self.assertEqual(hud.deal_price, 1_170_000)
        self.assertEqual(hud.actual_value, 628_180)
        self.assertEqual(hud.profit_loss, -541_820)
        self.assertEqual(hud.bonus, 0)
        self.assertEqual(hud.issues, ())

        hud2 = other_won.settlement_hud
        assert hud2 is not None
        self.assertEqual(hud2.winner_name, "入")
        self.assertEqual(hud2.deal_price, 2_888_888)
        self.assertEqual(hud2.actual_value, 1_773_092)
        self.assertEqual(hud2.profit_loss, -1_115_796)
        self.assertEqual(hud2.bonus, 111_579)
        self.assertEqual(hud2.issues, ())
        # 结果枚举由 adapter 用 self_name 判定，感知层不猜。
        self.assertFalse(hasattr(hud, "result"))


# 完整回放：全部 28 张当前版本 + 7 张旧截图逐张做真实 OCR 页面分类。
_NEW_PAGE_EXPECTATIONS: dict[str, tuple[PageKind, int]] = {
    "拍卖主界面.png": (PageKind.AUCTION_HOME, 0),
    "拍卖主界面-选择会场.png": (PageKind.AUCTION_HOME, 0),
    "拍卖主界面-开始匹配.png": (PageKind.AUCTION_HOME, 0),
    "拍卖主界面-仪器组未使用时点击仪器栏.png": (PageKind.AUCTION_HOME, 0),
    "拍卖主界面-仪器组内仪器被使用后-点击仪器栏后的界面.png": (PageKind.AUCTION_HOME, 0),
    "拍卖主界面-仪器界面-点击一键拍全后的界面.png": (PageKind.AUCTION_HOME, 0),
    "拍卖局内-小吱-第一回合-发动技能-使用道具.png": (PageKind.AUCTION_ROUND, 1),
    "拍卖局内-点击出价-出价界面.png": (PageKind.AUCTION_ROUND, 2),
    "拍卖局内-出价完全展示.png": (PageKind.AUCTION_ROUND, 2),
    "拍卖局内-出价展示中.png": (PageKind.AUCTION_ROUND, 3),
    "拍卖局内-点击左上角退出图标弹出界面.png": (PageKind.EXIT_CONFIRM, 0),
    "拍卖局内-4楼退出-出价为0.png": (PageKind.AUCTION_ROUND, 3),
    "拍卖局内-举报界面-退出的路人等级为0.png": (PageKind.REPORT, 0),
    "拍卖结算-我拿下.png": (PageKind.AUCTION_SETTLEMENT, 0),
    "拍卖结算-别人拿下.png": (PageKind.AUCTION_SETTLEMENT, 0),
    "网格-顶.png": (PageKind.AUCTION_ROUND, 1),
    "网格-中.png": (PageKind.AUCTION_ROUND, 1),
    "网格-底.png": (PageKind.AUCTION_ROUND, 1),
    "出现大红.png": (PageKind.AUCTION_ROUND, 1),
    "结算-网格-顶.png": (PageKind.AUCTION_SETTLEMENT, 0),
    "结算-网格-中.png": (PageKind.AUCTION_SETTLEMENT, 0),
    "结算-网格-底.png": (PageKind.AUCTION_SETTLEMENT, 0),
    "天黑了-名次完全展示.png": (PageKind.AUCTION_ROUND, 1),
    "天黑了-名次展示中.png": (PageKind.AUCTION_ROUND, 3),
    "大世界.png": (PageKind.GAME_MAIN, 0),
    "打开地图.png": (PageKind.GAME_MAIN, 0),
    "都市闲趣-顶.png": (PageKind.GAME_MAIN, 0),
    "都市闲趣-底.png": (PageKind.GAME_MAIN, 0),
}

_OLD_PAGE_EXPECTATIONS: dict[str, tuple[PageKind, int]] = {
    "对局1-第一回合开始.png": (PageKind.AUCTION_ROUND, 1),
    "对局2-第二回合.png": (PageKind.AUCTION_ROUND, 2),
    "对局2-第二回合仓库拉到中.png": (PageKind.AUCTION_ROUND, 2),
    "对局2-第二回合仓库拉到底.png": (PageKind.AUCTION_ROUND, 2),
    "对局2-路人拍下仓库结算.png": (PageKind.AUCTION_SETTLEMENT, 0),
    "对局3-出价面板.png": (PageKind.AUCTION_ROUND, 1),
    "对局3-我拍下仓库结算.png": (PageKind.AUCTION_SETTLEMENT, 0),
}


@unittest.skipUnless(
    os.environ.get("NTE_PERCEPTION_FULL_REPLAY") == "1",
    "设置 NTE_PERCEPTION_FULL_REPLAY=1 才运行全部 35 张真实 OCR 回放（约 1.5~2 分钟）",
)
class FullFixtureGalleryTest(unittest.TestCase):
    def test_every_fixture_is_classified_correctly(self) -> None:
        expected_new: dict[str, tuple[PageKind, int]] = _NEW_PAGE_EXPECTATIONS
        expected_old: dict[str, tuple[PageKind, int]] = _OLD_PAGE_EXPECTATIONS
        self.assertEqual(set(list_new_shots()), set(expected_new))
        self.assertEqual(set(list_old_shots()), set(expected_old))
        interpreter = ReadOnlyInterpreter()
        for name in list_new_shots():
            read = interpreter.interpret(load_new_shot(name))
            expected_page, expected_round = expected_new[name]
            self.assertIs(
                read.page.page,
                expected_page,
                msg=f"new/{name}: got {read.page.page.value} expected {expected_page.value}",
            )
            self.assertEqual(
                read.page.round_no,
                expected_round,
                msg=f"new/{name}: round",
            )
        for name in list_old_shots():
            read = interpreter.interpret(load_old_shot(name))
            expected_page, expected_round = expected_old[name]
            self.assertIs(
                read.page.page,
                expected_page,
                msg=f"old/{name}: got {read.page.page.value} expected {expected_page.value}",
            )
            self.assertEqual(
                read.page.round_no,
                expected_round,
                msg=f"old/{name}: round",
            )


if __name__ == "__main__":
    unittest.main()
