#!/usr/bin/env python3
"""信息组合示例：多维信息联合推理（总格数 + 蓝格数 + 揭盲清单 + 件数 + 均价）。

场景 A：烂仓识别 —— 拍卖师的"总占格数 + 蓝色占格"（二维精确条件采样）+
        开局道具揭盲的 6 件（都是便宜货）联合收缩后验。
场景 B：金价推断 —— "金色件数 + 金色均价"两个独立维度，自动合成金色总额窗口
        （均价是去尾整数 ⇒ 总额被夹逼；件数少时靠硬筛可行，件数多需 M1 的
        数值类 DP 条件采样——这正是本示例演示的边界）。

运行：python3 examples/combine_info.py
"""

import random

from nte_auction.auction.belief import BeliefState
from nte_auction.auction.catalog import Catalog
from nte_auction.auction.match import MatchContext
from nte_auction.auction.observations import ItemIdentity, TierAvgValue, TierCells, TierCount, TotalCells
from nte_auction.auction.spawn import SpawnModel
from nte_auction.auction.warehouse import Warehouse

ENV_SEED = 29          # 精选种子：真值是一局"烂仓"（总格数 91、蓝色占 57 格、无大红）
BELIEF_SEEDS = (1, 2)
N_PARTICLES = 1200


def main() -> None:
    catalog = Catalog.load()
    spawn = SpawnModel(catalog)
    ctx = MatchContext(venue="真珠场")
    env = random.Random(ENV_SEED)

    # ═══ 场景 A：烂仓识别 ═══════════════════════════════════════════
    truth = Warehouse.generate(spawn, env)
    junk6 = sorted(truth.placed, key=lambda p: p.item.value)[:6]  # 道具揭盲到的恰好都是便宜货
    blue_cells = sum(p.item.cells for p in truth.placed if p.item.quality == "蓝色")
    obsA = ([ItemIdentity(p.item.name) for p in junk6]            # 揭盲：身份已知（无位置）
            + [TotalCells(truth.total_cells),                     # 拍卖师：总占格数
               TierCells("蓝色", blue_cells)])                    # 拍卖师：蓝色占格
    beliefA = BeliefState(spawn, ctx, N_PARTICLES, random.Random(BELIEF_SEEDS[0]),
                          min_particles=80)
    before = beliefA.summary()
    beliefA.apply(obsA)
    after = beliefA.summary()
    print(f"══ 场景 A：烂仓识别（真值 V={truth.value():,}，粒子 {beliefA.size}，"
          f"退化={beliefA.degraded}）")
    print(f"   观测组合：揭盲 6 件 {[p.item.name for p in junk6]}")
    print(f"             总占格数={truth.total_cells}   蓝色占格={blue_cells}")
    print(f"   先验：E[V]={before.mean:,.0f}   P(富仓≥200w)={before.p_rich:.0%}")
    print(f"   后验：E[V]={after.mean:,.0f}   P(富仓≥200w)={after.p_rich:.0%}   P50={after.p50:,}")
    lf = beliefA.local_forecast(0, 0)
    print(f"   局部预测 (0,0)：覆盖概率 {lf['covered_rate']:.0%}，"
          f"期望价值 {lf['exp_value']:,.0f}，品质分布 {lf['quality_dist']}\n")

    # ═══ 场景 B：金价推断 ═══════════════════════════════════════════
    gold_n = 0
    while gold_n not in (1, 2):              # 件数少时硬筛可行；多件数的数值约束需 M1
        truthB = Warehouse.generate(spawn, env)
        gold_n = truthB.count_of("金色")
    golds = [p.item.value for p in truthB.placed if p.item.quality == "金色"]
    gold_avg = sum(golds) // len(golds)
    obsB = [TierCount("金色", gold_n), TierAvgValue("金色", gold_avg)]
    beliefB = BeliefState(spawn, ctx, N_PARTICLES, random.Random(BELIEF_SEEDS[1]),
                          min_particles=10)
    beliefB.apply(obsB)
    totals = sorted(sum(p.item.value for p in wh.placed if p.item.quality == "金色")
                    for wh in beliefB.particles)
    print(f"══ 场景 B：金价推断（真值金色 {gold_n} 件，均价 {gold_avg:,}）")
    print(f"   观测：金色件数={gold_n}   金色均价={gold_avg:,}（去尾整数）")
    print(f"   均价×数量 ⇒ 理论窗口：金色总额 ∈ "
          f"[{gold_avg * gold_n:,}, {(gold_avg + 1) * gold_n - 1:,}]")
    if totals:
        print(f"   模型后验：金色总额 中位 {totals[len(totals) // 2]:,}，"
              f"范围 [{totals[0]:,}, {totals[-1]:,}]（有效粒子 {len(totals)}，"
              f"退化={beliefB.degraded}）")
    print(f"   真值金色总额：{sum(golds):,}   后验 E[V]={beliefB.summary().mean:,.0f}")


if __name__ == "__main__":
    main()
