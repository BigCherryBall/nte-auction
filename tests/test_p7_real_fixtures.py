"""P7 实机新发现的回归夹具：R2 历史 K/M 缩写、结算胜者帮手不可读。"""

from __future__ import annotations

import unittest
from pathlib import Path

from PIL import Image

from nte_auction.domain.enums import PageKind
from nte_auction.domain.enums import InstrumentId
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.contracts import CellsAvg
from nte_auction.perception.hud import ReadOnlyInterpreter, _history_value_region
from nte_auction.perception.observations import round_instrument_cards

FIXTURES: Path = Path(__file__).resolve().parent / "fixtures" / "p7_extra"


def _load(name: str) -> Image.Image:
    with Image.open(FIXTURES / name) as raw:
        return raw.convert("RGB")


class P7RealFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.interpreter = ReadOnlyInterpreter()

    def test_round_two_history_abbreviations_are_complete(self) -> None:
        read = self.interpreter.interpret(_load("局内-第2回合-历史缩写.png"))
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 2)
        self.assertIsNotNone(read.round_hud)
        hud = read.round_hud
        assert hud is not None
        self.assertTrue(hud.history_complete)
        self.assertIsNotNone(hud.buff)
        self.assertEqual(
            [player.bidding_history[0] for player in hud.players],
            [1_010_000, 888_890, 777_780, 888_890],
        )
        self.assertTrue(
            all(issue.startswith("assistant:") for issue in read.issues)
        )
        self.assertFalse(any("history[" in issue for issue in read.issues))

    def test_settlement_winner_assistant_can_be_unreadable(self) -> None:
        read = self.interpreter.interpret(_load("结算-胜者帮手浔.png"))
        self.assertIs(read.page.page, PageKind.AUCTION_SETTLEMENT)
        self.assertIsNotNone(read.settlement_hud)
        hud = read.settlement_hud
        assert hud is not None
        # 结算卡上显示的是胜者帮手；「浔」被 OCR 读成单字时只允许 assistant 告警，
        # 其他结算字段必须完整（P7 read_settlement 不应因此拒绝整局）。
        self.assertIs(hud.assistant, AssistantRole.UNKNOWN)
        self.assertEqual(hud.issues, ("assistant: 未读到",))
        self.assertEqual(hud.actual_value, 1_225_123)
        self.assertEqual(hud.deal_price, 3_888_888)
        self.assertEqual(hud.bonus, 266_376)

    def test_round_two_history_with_legal_small_bid_and_zero(self) -> None:
        read = self.interpreter.interpret(_load("局内-第2回合-含1出价.png"))
        self.assertIsNotNone(read.round_hud)
        hud = read.round_hud
        assert hud is not None
        # 实机：一名玩家 R1 出价 1（>=1，规则合法），另一名未出价显示 0。
        # 标准对局的历史槽必须把这两者都算作合法金额，不能把 1 当空槽噪声。
        self.assertTrue(hud.history_complete)
        self.assertEqual(
            [player.bidding_history[0] for player in hud.players],
            [1_250_000, 0, 1, 900_010],
        )
        self.assertEqual(
            [player.has_exited for player in hud.players],
            [False, True, False, False],
        )
        self.assertTrue(
            all(issue.startswith("assistant:") for issue in read.issues)
        )

    def test_round_two_zero_history_survives_local_ocr_misread(self) -> None:
        # 2026-12-21 22:44 实机：第 2 位玩家 R1 已退出，历史槽是黑底白字「0」；
        # 全图读到 0，局部 rec-only 四次都读成 1。旧逻辑因非 K/M 缩写直接判冲突，
        # history_complete=False，把 R2 卡到超时。黑底白字字形重建能读回 0，应作为
        # 全图/局部冲突的仲裁，而不是否掉合法历史。
        image = _load("局内-第2回合-历史零值.png")
        read = self.interpreter.interpret(image)
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 2)
        self.assertIsNotNone(read.round_hud)
        hud = read.round_hud
        assert hud is not None
        self.assertTrue(hud.history_complete)
        self.assertEqual(
            [player.bidding_history[0] for player in hud.players],
            [580690, 0, 790000, 444440],
        )
        self.assertEqual(
            [player.has_exited for player in hud.players],
            [False, True, False, False],
        )
        self.assertTrue(
            all(issue.startswith("assistant:") for issue in read.issues)
        )
        # 局部 rec-only 已收紧到黑色数值条内缩 1px（不再带整条历史带的图标/暗边；
        # 正好切在圆角/抗锯齿边缘会读成「0)」，内缩 1px 后读回「0」）。
        value_region = _history_value_region(1, 0)
        self.assertEqual(
            (value_region.x0, value_region.y0, value_region.x1, value_region.y1),
            (147, 457, 213, 475),
        )
        self.assertEqual(self.interpreter.read_region(image, value_region), "0")

    def test_round_two_dark_rank_pills_are_complete(self) -> None:
        # P7 实机 2026-12-20 21:51：天黑了 R2 正常槽位显示的是上一回合仪器图标 +
        # 彩色药丸白字名次（蓝3/橙2/红1/绿4），不是金额，也不是公示动画的「第N名」。
        # 旧读法全图漏掉 3/1、把红底 1 的 rec 读成 0、把绿底 4 的 rec 读成 6，
        # 导致 history_complete=False，R2 用仪器后无法继续读整仓。
        read = self.interpreter.interpret(
            _load("局内-第2回合-天黑了名次药丸.png")
        )
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 2)
        self.assertIsNotNone(read.round_hud)
        hud = read.round_hud
        assert hud is not None
        self.assertIs(hud.buff, FieldBuff.DARK)
        self.assertTrue(hud.history_complete)
        self.assertEqual(
            [player.bidding_history[:2] for player in hud.players],
            [(3, 0), (2, 0), (1, 0), (4, 0)],
        )
        self.assertEqual(
            [player.is_myself for player in hud.players],
            [False, True, False, False],
        )
        self.assertEqual(
            [player.has_exited for player in hud.players],
            [False, False, False, False],
        )
        self.assertEqual(
            read.issues,
            ("assistant: 局内画面未提供可映射的官方角色名（置 UNKNOWN）",),
        )

    def test_round_instrument_card_names_detected_from_real_frame(self) -> None:
        # P7 实机：登记的是“大型尺寸仪器”，但屏幕中央卡片实际是“大型鉴定仪器”。
        # 卡片标题必须被识别出来，才能让真实眼睛在记账前发现“选错行”。
        read = self.interpreter.interpret(_load("局内-实际卡片大型鉴定.png"))
        self.assertEqual(
            round_instrument_cards(read.tokens),
            (InstrumentId.LARGE_IDENTIFY,),
        )

    def test_round_three_nine_cell_average_info_is_parsed(self) -> None:
        # 2026-12-21 R3 实机失败帧：UI 原文用中文数字“九格藏品”，旧解析只认
        # 阿拉伯数字，导致 HUD 永远缺 info、在网格采样前反复重试；同时该帧
        # 也证明 R3 实际被用的是“九格均价仪器”而不是目标“超级尺寸仪器”。
        read = self.interpreter.interpret(_load("局内-第3回合-九格均价情报.png"))
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 3)
        self.assertIsNotNone(read.round_hud)
        hud = read.round_hud
        assert hud is not None
        self.assertIn(
            CellsAvg(cells=9, value=51372, is_public=False),
            hud.infos,
        )
        self.assertFalse(any("平均价值情报缺少" in issue for issue in read.issues))
        self.assertIn(
            InstrumentId.NINE_CELL_AVERAGE,
            round_instrument_cards(read.tokens),
        )


if __name__ == "__main__":
    unittest.main()
