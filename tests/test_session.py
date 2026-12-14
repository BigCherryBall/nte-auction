"""会话/信念/表达/记录层测试：规则、序列化、结构观测、确定性、摆烂价下限。"""

import random
import tempfile
import unittest
from pathlib import Path

from nte_auction.auction.belief import BeliefState
from nte_auction.auction.catalog import Catalog, Item
from nte_auction.auction.match import MatchContext
from nte_auction.auction.observations import (
    ItemIdentity, OutlineItem, QualityCell, TierAvgValue, TierCells, TierCount,
    obs_from_dict, obs_to_dict,
)
from nte_auction.auction.records import RecordStore, spawn_calibration
from nte_auction.auction.rules import resolve_round, winning_cost
from nte_auction.auction.schema import (
    BidsReveal, MatchSetup, PlayerSeat, RoundIntel, Settlement,
)
from nte_auction.auction.session import MatchSession, SessionConfig
from nte_auction.auction.spawn import SpawnModel


def mk(name: str, value: int, quality: str, shape: tuple[int, int]) -> Item:
    return Item(name, value, quality, "测试", shape, shape[0] * shape[1])


def tiny_catalog() -> Catalog:
    return Catalog([
        mk("白块", 100, "白色", (1, 1)),
        mk("绿块", 200, "绿色", (1, 2)),
        mk("红块", 5_000, "红色", (2, 2)),
        mk("金块", 30_000, "金色", (2, 1)),
        mk("大白", 150, "白色", (2, 2)),
    ])


def tiny_setup() -> MatchSetup:
    return MatchSetup(
        venue="真珠场",
        players=(PlayerSeat(1, "小吱"), PlayerSeat(2, "哈尼娅"),
                 PlayerSeat(3, "九原"), PlayerSeat(4, "阿德勒")),
        my_seat=1, my_character="小吱", my_assets=10_000_000)


class RulesTest(unittest.TestCase):
    def test_resolve_round(self):
        self.assertEqual(resolve_round({1: 300, 2: 100}, 1), 1)   # 300 > 2×100
        self.assertIsNone(resolve_round({1: 199, 2: 100}, 1))     # 199 < 200
        self.assertEqual(resolve_round({1: 161, 2: 100}, 2), 1)   # 161 > 1.6×100
        self.assertIsNone(resolve_round({1: 160, 2: 100}, 2))     # 160 不 > 1.6×100
        self.assertEqual(resolve_round({1: 130, 2: 100}, 5), 1)   # 第五轮价高者得
        self.assertIsNone(resolve_round({1: 130, 2: 130}, 5))     # 并列 → 无胜者

    def test_winning_cost(self):
        self.assertEqual(winning_cost({1: 10, 2: 100, 3: 50}, 1, exclude_seat=1), 201)


class ObservationSerdeTest(unittest.TestCase):
    def test_round_trip(self):
        for o in (TierCount("红色", 3), TierCells("金色", 23), TierAvgValue("金色", 8_000),
                  OutlineItem(1, 2, 2, 2, None),
                  QualityCell(0, 0, "金色"), ItemIdentity("红块", 1, 2, 2, 2)):
            self.assertEqual(obs_from_dict(obs_to_dict(o)), o)


class BeliefTest(unittest.TestCase):
    def test_structural_reconditioning(self):
        spawn = SpawnModel(tiny_catalog(), n_range=(8, 8))
        belief = BeliefState(spawn, MatchContext(), 150, random.Random(1))
        belief.apply([OutlineItem(0, 0, 1, 1, None)])
        self.assertGreater(belief.size, 0)
        belief.apply([ItemIdentity("红块")])
        self.assertFalse(belief.degraded)
        for p in belief.particles:
            self.assertIn("红块", p.names())

    def test_filter_all_survivors_satisfy(self):
        spawn = SpawnModel(tiny_catalog(), n_range=(6, 6))
        belief = BeliefState(spawn, MatchContext(), 150, random.Random(2))
        belief.apply([TierCount("红色", 0)])
        self.assertTrue(all(p.count_of("红色") == 0 for p in belief.particles))


class SessionTest(unittest.TestCase):
    def _feed_two_rounds(self, session: MatchSession) -> list[int]:
        amounts = []
        for r in (1, 2):
            private = [QualityCell(0, 0, "白色")] if r == 2 else []
            session.on_intel(RoundIntel(round=r, private=private,
                                        system_estimate=30_000 * r))
            rec = session.recommend()
            amounts.append(rec.amount)
            self.assertGreaterEqual(rec.amount, session.cfg.decision.floor_bid)
            self.assertLessEqual(rec.amount, session.setup.my_assets)
            session.on_my_bid(rec.amount)
            session.on_reveal(BidsReveal(round=r, bids={1: rec.amount, 2: 60_000,
                                                        3: 55_000, 4: 70_000}))
        return amounts

    def test_determinism_and_pipeline(self):
        spawn = SpawnModel(tiny_catalog(), n_range=(8, 8))
        setup = tiny_setup()
        cfg = SessionConfig(n_particles=120, seed=5)
        cfg.decision.n_rollouts = 60
        s1 = MatchSession(cfg, setup, spawn)
        a1 = self._feed_two_rounds(s1)
        s2 = MatchSession(cfg, setup, spawn)
        a2 = self._feed_two_rounds(s2)
        self.assertEqual(a1, a2)  # 同种子 + 同输入 → 同输出

        with tempfile.TemporaryDirectory() as tmp:
            settle = Settlement(true_items=list(tiny_catalog().items), true_value=40_000,
                                final_price=80_000, winner_seat=2)
            regret = s1.on_settle(settle)
            self.assertTrue(regret["ok"])
            self.assertEqual(s1.record.pnl, int(0.10 * (80_000 - 40_000)))  # 补偿金
            store = RecordStore(Path(tmp))
            path = s1.export(store)
            self.assertTrue(path.exists())
            loaded = store.load_all()
            self.assertEqual(len(loaded), 1)
            cal = spawn_calibration(loaded)
            self.assertEqual(cal["matches"], 1)

    def test_floor_bid_never_zero(self):
        """用户规则：建议价永不为 0，极悲观时也给摆烂价。"""
        spawn = SpawnModel(tiny_catalog(), n_range=(8, 8))
        cfg = SessionConfig(n_particles=80, seed=11)
        cfg.decision.n_rollouts = 40
        s = MatchSession(cfg, tiny_setup(), spawn)
        s.on_intel(RoundIntel(round=1, system_estimate=1_000))
        rec = s.recommend()
        self.assertGreater(rec.amount, 0)
        self.assertGreaterEqual(rec.amount, cfg.decision.floor_bid)


class TraceTest(unittest.TestCase):
    def test_global_switch_and_say(self):
        from nte_auction.auction import debug as dbg
        dbg.enable(True)
        try:
            t = dbg.Trace(echo=False)
            self.assertTrue(t.enabled)
            t.say("测试", "一句思路")
            t.emit("event", x=1)
            self.assertEqual(t.events[-2].data["say"], "一句思路")
        finally:
            dbg.enable(None)   # 恢复跟随环境变量
            self.assertFalse(dbg.Trace(echo=False).enabled or bool(__import__("os").environ.get("NTE_AUCTION_DEBUG")))


if __name__ == "__main__":
    unittest.main()
