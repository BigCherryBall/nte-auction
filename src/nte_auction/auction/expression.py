"""表达层：把引擎的最优价加工成"像人"的最终输出。

- 尾数处理：避开整千整万（人类扎堆）与旧脚本指纹尾数（…520）；
  常用"抠 1 / 抠 6"式尾数在平局中占先（平局 → 第 6 轮 → 流拍，代价高）。
- 意图标注 + 预案（"若…则…"）+ 一句话理由：人肉辅助阶段你要看懂每一拍。
"""

from __future__ import annotations

import random

from .decision import EvalResult
from .rules import MULTIPLIERS
from .schema import Recommendation, ValueSummary

TAIL_POOL = (1, 6, 66, 666)


def polish_number(amount: int, rng: random.Random) -> int:
    """尾数处理：整数/重复数加尾；避开旧脚本指纹 520。"""
    if amount % 10000 == 0:
        amount += rng.choice(TAIL_POOL)
    elif amount % 1000 == 0:
        amount += rng.choice((1, 6, 66))
    if amount % 1000 == 520:   # (x//1000)*1000+520 是旧按键精灵脚本的出价指纹，避开
        amount += 1
    return amount


def classify_intent(amount: int, round_no: int, s: ValueSummary,
                    pred_second: int | None, m_r: float, floor: int) -> str:
    if amount <= floor + max(1, floor // 20):
        return "摆烂"
    if pred_second and amount >= m_r * pred_second * 0.98:
        return "秒杀" if round_no <= 4 else "压线拿下"
    if pred_second and amount > pred_second * 1.15:
        return "威慑(防秒)"
    if s.p50 and amount >= s.p50:
        return "冲刺"
    return "跟价"


def build_contingency(round_no: int, s: ValueSummary,
                      pred_second: int | None, m_next: float) -> list[str]:
    out = []
    if pred_second:
        out.append(f"若下轮公示最高价 > {int(pred_second * 1.3):,} 且我方无新增信息：转摆烂价观察")
    if s.p90:
        out.append(f"若下轮估价跳升 ≥1,340,000（疑似出现大件）：立即重估，考虑 {int(m_next * s.p75):,} 级别出价")
    else:
        out.append("无新增信息时维持低档跟随")
    return out


def make_recommendation(round_no: int, raw_best: int, results: dict[int, EvalResult],
                        s: ValueSummary, pred_second: int | None, m_r: float,
                        floor: int, rng: random.Random) -> Recommendation:
    amount = max(polish_number(raw_best, rng), floor)
    intent = classify_intent(amount, round_no, s, pred_second, m_r, floor)
    r = results[raw_best]
    psec = f"{pred_second:,}" if pred_second else "未知"
    rationale = (f"后验 E[V]={s.mean:,.0f}（P50={s.p50:,} P90={s.p90:,} P(富仓)={s.p_rich:.0%}）；"
                 f"预测次高≈{psec}；本口拿下 {r.win_prob_now:.0%}，期望收益 {r.exp_profit:,.0f}")
    alts = sorted(((c, r2.eu) for c, r2 in results.items()), key=lambda kv: -kv[1])[:4]
    return Recommendation(
        round=round_no, amount=amount, raw_amount=raw_best, intent=intent, value=s,
        win_prob=r.win_prob_now, expected_profit=r.exp_profit,
        alternatives=[(c, eu) for c, eu in alts],
        contingency=build_contingency(round_no, s, pred_second,
                                      MULTIPLIERS.get(round_no + 1, 1.0)),
        rationale=rationale,
    )
