"""P7 实机新发现的回归夹具：R2 历史 K/M 缩写、结算胜者帮手不可读。"""

from __future__ import annotations

import unittest
from pathlib import Path

from PIL import Image

from nte_auction.domain.enums import PageKind
from nte_auction.domain.enums import InstrumentId
from nte_auction.models.bidding import AssistantRole
from nte_auction.perception.hud import ReadOnlyInterpreter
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

    def test_round_instrument_card_names_detected_from_real_frame(self) -> None:
        # P7 实机：登记的是“大型尺寸仪器”，但屏幕中央卡片实际是“大型鉴定仪器”。
        # 卡片标题必须被识别出来，才能让真实眼睛在记账前发现“选错行”。
        read = self.interpreter.interpret(_load("局内-实际卡片大型鉴定.png"))
        self.assertEqual(
            round_instrument_cards(read.tokens),
            (InstrumentId.LARGE_IDENTIFY,),
        )


if __name__ == "__main__":
    unittest.main()
