#!/usr/bin/env python3
"""端到端演示：合成一局 → 会话逐轮运行（影子模式）→ 结算回填 → 复盘与重放校验。

环境（真值仓库/对手行为）用独立随机流；会话只看到"游戏会展示的东西"
（观测 / 公示 / 当前估价），两者分离 = 模型永远拿不到上帝视角。

用法：
    python3 tools/demo_session.py            # 常规运行
    python3 tools/demo_session.py --debug    # 额外打印模型内部调试轨迹（末尾 30 条）
"""

import random
import sys

from nte_auction.auction import config
from nte_auction.auction.catalog import Catalog
from nte_auction.auction.observations import ItemIdentity, OutlineItem, QualityCell, obs_from_dict
from nte_auction.auction.opponents import DEFAULT_TYPE_PRIOR, POLICIES, OppState
from nte_auction.auction.records import RecordStore
from nte_auction.auction.rules import resolve_round
from nte_auction.auction.schema import (
    BidsReveal, MatchSetup, PlayerSeat, RoundIntel, Settlement,
)
from nte_auction.auction.session import MatchSession, SessionConfig
from nte_auction.auction.spawn import SpawnModel
from nte_auction.auction.warehouse import Warehouse

ENV_SEED = 2038        # 换这个数 = 换一局合成对局
SESSION_SEED = 7
MY_SEAT = 1
MY_CHARACTER = "小吱"
N_PARTICLES = 1500
DEBUG = "--debug" in sys.argv   # 打开模型内部调试轨迹（session.trace.dump）


def synthesize_estimate(catalog: Catalog, known: list, pins: list, qualities: list) -> int:
    """模拟游戏「当前估价」：已知信息下的最小可能价值之和（下限口径）。"""
    s = 0
    for it in known:                        # 身份已揭示：按真值计
        s += it.value
    for (rows, cols, _y, _x, q) in pins:    # 轮廓已知、身份未知：按该形状的最小候选计
        cands = [i for i in catalog.placeable(q) if i.shape == (rows, cols)]
        if cands:
            s += min(i.value for i in cands)
    for q in qualities:                     # 只有品质彩格：按该品质最低价计
        vals = [i.value for i in catalog.by_quality.get(q, [])]
        if vals:
            s += min(vals)
    return s


def check_replay(setup: MatchSetup, spawn: SpawnModel, record_dict: dict) -> None:
    """确定性校验：同种子 + 同输入 → 同输出。"""
    sess = MatchSession(SessionConfig(n_particles=N_PARTICLES, seed=SESSION_SEED), setup, spawn)
    ok = True
    for rr in record_dict["rounds"]:
        sess.on_intel(RoundIntel(
            round=rr["round"],
            public=[obs_from_dict(d) for d in rr["intel_public"]],
            private=[obs_from_dict(d) for d in rr["intel_private"]],
            system_estimate=rr["system_estimate"],
        ))
        rec = sess.recommend()
        if rr["recommendation"] and rec.amount != rr["recommendation"]["amount"]:
            ok = False
        sess.on_my_bid(rr["my_bid"])
        rev = rr.get("reveal")
        if rev and rev.get("bids"):
            sess.on_reveal(BidsReveal(round=rr["round"],
                                      bids={int(k): v for k, v in rev["bids"].items()}))
    print(f"[重放] 同种子 + 同输入 → 同输出：{'一致 ✓' if ok else '不一致 ✗'}")


def main() -> None:
    env = random.Random(ENV_SEED)
    catalog = Catalog.load()
    spawn = SpawnModel(catalog)
    truth = Warehouse.generate(spawn, env)
    true_value = truth.value()
    big = [p.item.name for p in truth.placed if p.item.value >= 5_000_000]

    my_items = env.sample(truth.placed, 8)   # 小吱 R1 看到的 8 件轮廓
    types = env.choices(list(DEFAULT_TYPE_PRIOR), weights=list(DEFAULT_TYPE_PRIOR.values()), k=3)
    opp_types = {2: types[0], 3: types[1], 4: types[2]}

    setup = MatchSetup(
        venue="真珠场",
        players=(PlayerSeat(1, "小吱"), PlayerSeat(2, "哈尼娅"),
                 PlayerSeat(3, "九原"), PlayerSeat(4, "阿德勒")),
        my_seat=MY_SEAT, my_character=MY_CHARACTER, my_assets=10_000_000)
    # debug=None 时跟随全局开关 debug.enable() / 环境变量 NTE_AUCTION_DEBUG=1
    session = MatchSession(SessionConfig(n_particles=N_PARTICLES, seed=SESSION_SEED,
                                         debug=(True if DEBUG else None)), setup, spawn)

    print(f"[环境] 真值 V={true_value:,}  大红: {big or '无'}")
    print(f"       对手行为真型: {opp_types}（环境随机流与会话随机流分离）\n")

    known_items: list = []
    pins: list = []
    qualities: list = []
    prev_max = None
    winner = None
    final_price = None

    for r in range(1, 7):
        public: list = []
        private: list = []
        if r == 1:      # 小吱：开局 8 件轮廓
            private = [OutlineItem(p.y, p.x, p.rows, p.cols, None) for p in my_items]
            pins = [(p.rows, p.cols, p.y, p.x, None) for p in my_items]
        elif r == 2:    # 拍卖师公开情报：一件品质彩格
            p = env.choice(truth.placed)
            public = [QualityCell(env.randrange(p.y, p.y + p.rows),
                                  env.randrange(p.x, p.x + p.cols), p.item.quality)]
            qualities.append(p.item.quality)
        elif r == 3:    # 小吱：8 件全信息揭盲
            private = [ItemIdentity(p.item.name, p.y, p.x, p.rows, p.cols) for p in my_items]
            known_items = [p.item for p in my_items]
        elif r in (4, 5):  # 拍卖师情报
            p = env.choice(truth.placed)
            public = [QualityCell(env.randrange(p.y, p.y + p.rows),
                                  env.randrange(p.x, p.x + p.cols), p.item.quality)]
            qualities.append(p.item.quality)

        est_pins = pins if r < 3 else []   # 身份已知后不再按"最小候选"重复计价
        est = synthesize_estimate(catalog, known_items, est_pins, qualities)
        session.on_intel(RoundIntel(round=r, public=public, private=private,
                                    system_estimate=est))
        rec = session.recommend()
        session.on_my_bid(rec.amount)

        opp_bids = {}
        for seat, t in opp_types.items():
            st = OppState(round=r, public_anchor=est, prev_max_bid=prev_max)
            opp_bids[seat] = POLICIES[t].sample(st, env)
        bids = {MY_SEAT: rec.amount, **opp_bids}
        session.on_reveal(BidsReveal(round=r, bids=bids))
        w = resolve_round(bids, r)

        s = rec.value
        shown = " | ".join(f"{'我' if k == MY_SEAT else f'敌{k}'}:{v:,}"
                           for k, v in sorted(bids.items(), key=lambda kv: -kv[1]))
        flag = " ⚠粒子退化" if session.belief.degraded else ""
        print(f"R{r} 估价 {est:>9,} | 建议 {rec.amount:>9,} [{rec.intent}] | "
              f"E[V]={s.mean:>11,.0f} P90={s.p90:>10,} P(富)={s.p_rich:>4.0%} "
              f"粒子{s.n_particles}{flag}")
        print(f"    {shown}")
        if w is not None:
            winner, final_price = w, bids[w]
            print(f"    → 第 {r} 轮由 {'我方' if w == MY_SEAT else f'敌{w}'} 拿下，成交 {final_price:,}")
            break
        prev_max = max(bids.values())

    settle = Settlement(true_items=[p.item for p in truth.placed], true_value=true_value,
                        final_price=final_price, winner_seat=winner)
    regret = session.on_settle(settle)
    store = RecordStore(config.REPO_ROOT / "data" / "records")
    path = session.export(store)

    print(f"\n[结算] 胜者={winner} 成交={final_price} 我方盈亏={session.record.pnl:,}")
    if regret.get("ok"):
        br = regret.get("best_round")
        if br:
            print(f"[复盘] 事后最优：R{br['round']} 以 {br['cost']:,} 拿下"
                  f"（利润 {br['profit_if_taken']:,}）；实际 {regret['actual_pnl']:,}；"
                  f"遗憾 {regret['regret']:,}")
        else:
            print(f"[复盘] 事后无「直接拿下」有利机会（各轮成本都高于真值）；"
                  f"实际盈亏 {regret['actual_pnl']:,}（含补偿金）")
    print("[读心] " + "  ".join(
        f"座{seat}: {session.tom.top_type(seat)}"
        f"({max(session.tom.type_posterior(seat).values()):.0%}，真型 {opp_types[seat]})"
        for seat in (2, 3, 4)))
    print(f"[记录] {path}")
    check_replay(setup, spawn, session.record.to_dict())

    if DEBUG:
        print("\n[调试轨迹 · 末尾 30 条]（SessionConfig(debug=True) 开启；stage 沿数据管线）")
        session.trace.dump(30)


if __name__ == "__main__":
    main()
