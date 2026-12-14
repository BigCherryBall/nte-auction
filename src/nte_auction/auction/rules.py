"""竞拍规则引擎：单轮胜负判定（第 1~6 轮）。

规则（用户确认口径）：
- 第 1~4 轮：最高价 > 乘数 × 次高价 时，最高价者直接拿下全部拍品；
- 第 5/6 轮：价高者得；最高价并列 → 本轮不产生胜者（第 6 轮仍并列 → 流拍）。
"""

from __future__ import annotations

MULTIPLIERS = {1: 2.0, 2: 1.6, 3: 1.3, 4: 1.1, 5: 1.0, 6: 1.0}

MAX_ROUND = 6


def resolve_round(bids: dict[int, int], round_no: int) -> int | None:
    """返回本轮直接拿下拍品的座位号；无人达标返回 None。"""
    if not bids:
        return None
    ordered = sorted(bids.items(), key=lambda kv: -kv[1])
    top_seat, top = ordered[0]
    if round_no <= 4:
        second = ordered[1][1] if len(ordered) > 1 else 0
        return top_seat if top > MULTIPLIERS[round_no] * second else None
    # 第 5/6 轮：最高价并列则不产生胜者
    if len(ordered) > 1 and ordered[1][1] == top:
        return None
    return top_seat


def winning_cost(bids: dict[int, int], round_no: int, exclude_seat: int) -> int | None:
    """不考虑 exclude_seat 时，本轮直接拿下所需的最低出价（+1 的整数代价）。

    供复盘（遗憾分析）使用：若要本轮“从我方视角”直接拿下，需要出多少。
    前提：不改变其他玩家出价（事后视角的近似）。
    返回 None 表示本轮规则下拿不下来（例如需要超过无穷）。
    """
    others = [b for s, b in bids.items() if s != exclude_seat]
    if not others:
        return 0
    # 想本轮拿下，必须先成为最高价（X > 他人最高价），此时"第二名"= 他人最高价；
    # 第 1~4 轮还须满足 X > m × 第二名 → 最低成本 = m × 他人最高价 + 1。
    top_other = max(others)
    if round_no <= 4:
        return int(MULTIPLIERS[round_no] * top_other) + 1
    return top_other + 1
