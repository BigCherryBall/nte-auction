#!/usr/bin/env python3
"""schema.py 使用示例 —— 《即刻落槌》一局的完整信息流（数据为编造，可直接运行）。

运行：python3 examples/schema_walkthrough.py

═══ 输入速查表 ═══════════════════════════════════════════════════════════

【一、开局：MatchSetup】构造一次，整局不变
    venue          会场（"真珠场"）
    conditions     场地条件（"加倍！！！" 等；价值倍率自动生效）
    players        四个座位与各自角色（角色是公开信息，模型借此推断对手信息集）
    my_seat        我方座位号
    my_character   我方角色（决定我方技能观测的类型）
    my_instruments 我方携带的仪器组（备注用；仪器结果以观测形式输入）
    my_assets      资产（出价上限）

【二、每轮：RoundIntel】每回合调用一次 session.on_intel()
    round           回合数 1..6
    system_estimate 屏幕上的「当前估价」——直接照抄，模型只当参考信号
    public          公开情报（拍卖师）→ 观测对象列表
    private         我的私有信息（角色技能 / 仪器结果）→ 观测对象列表

【三、观测对象 = 网格信息与一切情报的"输入语言"】
  网格不输入 25×10 数组，而是输入"揭示事件"（坐标：y=行 0..24，x=列 0..9）：

    灰色轮廓（品质未知）    OutlineItem(y, x, rows, cols)
    带色轮廓（品质已知）    OutlineItem(y, x, rows, cols, quality="红色")
    品质彩格（未知轮廓上）  QualityCell(y, x, quality="红色")   # 未知轮廓内部冒出的 1×1 彩格
    身份揭示（全信息）      ItemIdentity("曜目权柄", y, x, rows, cols)  # 小吱R3 / 鉴定类仪器
    只知身份不知位置        ItemIdentity("曜目权柄")

  情报窗口 / 仪器读数：

    总件数                  TotalCount(37)
    某品质件数              TierCount("紫色", 6)          # 紫品计数 / 金品计数仪器
    一组品质合计件数        TierSetCount(("紫色", "金色", "红色"), 14)   # 达芙蒂尔
    总占格数                TotalCells(142)               # 拍卖师「仓内总格数」
    某品质总格数            TierCells("金色", 23)         # 金品占格仪器
    某品质价值总额          ValueSum("金色", 214_388)     # 金色总额仪器
    某格数平均价值          CellsAvgValue(2, 61_000)      # 2格均价 / 9格均价仪器

  网格"快照式"输入（冷启动：比如第 3 回合才开始用模型）：
    把"当前屏幕上能看到的一切"整理成观测，一次性放进该轮的 RoundIntel 即可。

【四、出价与公示】
    我实际出价        session.on_my_bid(金额)   # 人肉模式填你实际出的数；影子模式填建议价
    公示出价          BidsReveal(round=r, bids={1: 800_000, 2: 640_000, 3: 90_000, 4: 71_000})
    天黑了（仅名次）  BidsReveal(round=r, ranks={1: 2, 2: 4, 3: 1, 4: 3})

【五、结算】
    Settlement(true_items=[...], true_value=…, final_price=…, winner_seat=…)
    session.on_settle(settle) → 自动算盈亏 + 复盘（遗憾分析）；session.export(store) 落盘
"""

from nte_auction.auction import config
from nte_auction.auction.catalog import Catalog
from nte_auction.auction.observations import ItemIdentity, OutlineItem, TierCount
from nte_auction.auction.records import RecordStore
from nte_auction.auction.schema import BidsReveal, MatchSetup, PlayerSeat, RoundIntel, Settlement
from nte_auction.auction.session import MatchSession, SessionConfig
from nte_auction.auction.spawn import SpawnModel


def show(rec) -> None:
    """把一轮的 Recommendation 完整打印出来（模型输出的形状）。"""
    s = rec.value
    alts = "  ".join(f"{c:,}({eu:.4f})" for c, eu in rec.alternatives[:3])
    print(f"── 第 {rec.round} 回合建议 ──────────────────────────────────")
    print(f"  建议出价 : {rec.amount:,}   [{rec.intent}]")
    print(f"  估值后验 : E[V]={s.mean:,.0f}   P25={s.p25:,}  P50={s.p50:,}  P75={s.p75:,}  P90={s.p90:,}")
    print(f"             P(富仓≥200w)={s.p_rich:.0%}   信息量={s.info_score:.2f}   粒子={s.n_particles}")
    print(f"  本口胜率 : {rec.win_prob:.0%}    期望收益 {rec.expected_profit:,.0f}")
    print(f"  备选价   : {alts}")
    for line in rec.contingency:
        print(f"  预案     : {line}")
    print(f"  理由     : {rec.rationale}\n")


def main() -> None:
    catalog = Catalog.load()
    spawn = SpawnModel(catalog)

    # ═══ 1. 开局 ═══════════════════════════════════════════════════════
    setup = MatchSetup(
        venue="真珠场",
        conditions=("标准对局",),
        players=(
            PlayerSeat(seat=1, character="小吱", name="我"),
            PlayerSeat(seat=2, character="哈尼娅"),
            PlayerSeat(seat=3, character="九原"),
            PlayerSeat(seat=4, character="阿德勒"),
        ),
        my_seat=1,
        my_character="小吱",
        my_instruments=("超级品鉴仪器组",),
        my_assets=12_000_000,
    )
    session = MatchSession(SessionConfig(n_particles=800, seed=42), setup, spawn)
    print("会话已创建（4 人、25×10 网格的粒子集就绪）\n")

    # ═══ 2. 第 1 回合：小吱 8 件轮廓 + 拍卖师报「金色 3 件」 ═══════════
    r1 = RoundIntel(
        round=1,
        system_estimate=310_000,
        public=[TierCount("金色", 3)],
        private=[
            OutlineItem(0, 0, 5, 5),      # y=0,x=0 处有一件 5×5 轮廓
            OutlineItem(0, 5, 2, 3),
            OutlineItem(3, 5, 4, 4),
            OutlineItem(7, 5, 3, 3),
            OutlineItem(8, 0, 1, 1),
            OutlineItem(11, 0, 5, 2),
            OutlineItem(14, 2, 2, 2),
            OutlineItem(14, 4, 1, 5),
        ],
    )
    session.on_intel(r1)
    print(f"[R1] 信念更新完成（粒子 {session.belief.size}）")
    rec = session.recommend()
    show(rec)
    session.on_my_bid(rec.amount)   # 影子模式照模型出；人肉模式填你实际出的数
    session.on_reveal(BidsReveal(round=1, bids={
        1: rec.amount, 2: 700_000, 3: 540_000, 4: 662_000}))

    # ═══ 3. 第 2 回合：鉴定仪器点名一件 + 紫品计数；本局「天黑了」 ═════
    r2 = RoundIntel(
        round=2,
        system_estimate=520_000,
        public=[],
        private=[
            ItemIdentity("曜目权柄", 14, 4, 1, 5),   # 与 R1 的 (14,4) 轮廓自动合并升级
            TierCount("紫色", 6),
        ],
    )
    session.on_intel(r2)
    print(f"[R2] 信念更新完成（粒子 {session.belief.size}，退化={session.belief.degraded}）")
    rec2 = session.recommend()
    show(rec2)
    session.on_my_bid(rec2.amount)
    session.on_reveal(BidsReveal(round=2, ranks={1: 2, 2: 3, 3: 4, 4: 1}))  # 天黑了：只有名次

    # ═══ 4. 第 3 回合：小吱揭盲（8 件轮廓全部升级为身份） ═══════════════
    r3 = RoundIntel(
        round=3,
        system_estimate=1_450_000,
        public=[],
        private=[
            ItemIdentity("储钱小哼", 0, 0, 5, 5),
            ItemIdentity("古旧手提箱", 0, 5, 2, 3),
            ItemIdentity("鲸歌", 3, 5, 4, 4),
            ItemIdentity("吨吨锤", 7, 5, 3, 3),
            ItemIdentity("「几何」摆件", 8, 0, 1, 1),
            ItemIdentity("古旧摆钟", 11, 0, 5, 2),
            ItemIdentity("崭新限量排球", 14, 2, 2, 2),
            # 「曜目权柄」第 2 回合已揭示，无需重复
        ],
    )
    session.on_intel(r3)
    print(f"[R3] 信念更新完成（粒子 {session.belief.size}，退化={session.belief.degraded}）")
    for name in ("储钱小哼", "碧波天垂"):
        print(f"     P({name} 在场) = {session.belief.presence_prob(name):.0%}")
    rec3 = session.recommend()
    show(rec3)
    session.on_my_bid(rec3.amount)
    session.on_reveal(BidsReveal(round=3, bids={
        1: rec3.amount, 2: 1_050_000, 3: 880_000, 4: 760_000}))

    # ═══ 5. 结算（其余回合同构，示例直接收尾） ═════════════════════════
    # 编者按：假设第 3 轮由座位 3 以 162 万拿下；真值里没有大红 → 他亏损、我们吃补偿金
    by_name = {it.name: it for it in catalog.items}
    truth_items = [by_name[n] for n in (
        "储钱小哼", "古旧手提箱", "鲸歌", "吨吨锤", "「几何」摆件",
        "古旧摆钟", "崭新限量排球", "曜目权柄", "「泪滴」", "肥皂", "蓝釉瓶", "复古暖灯")]
    settle = Settlement(true_items=truth_items,
                        true_value=sum(it.value for it in truth_items),
                        final_price=1_620_000, winner_seat=3)
    regret = session.on_settle(settle)
    print(f"[结算] 真值 {settle.true_value:,}，成交 {settle.final_price:,}，"
          f"胜者=座{settle.winner_seat}；我方盈亏 {session.record.pnl:,}（亏损补偿金）")
    print("[复盘] 各轮「若当时直接拿下」的成本 vs 当时的利润空间：")
    for line in regret.get("rounds", []):
        print(f"     R{line['round']}: 成本 {line['cost']:,}   利润空间 {line['profit_if_taken']:,}")

    path = session.export(RecordStore(config.REPO_ROOT / "data" / "records"))
    print(f"[记录] 已落盘：{path}")


if __name__ == "__main__":
    main()
