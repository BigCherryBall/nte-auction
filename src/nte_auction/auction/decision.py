"""博弈层：候选出价生成、蒙特卡洛前瞻评估与（软）最优选择。

评估方式：公共随机数（CRN）rollout——
每个 rollout 采样：一个仓库粒子（真值假设）+ 每个对手的一种类型 + 其各轮出价；
所有候选价共享同一批采样，保证不同候选之间的可比性（降方差）。

我方后续轮次按简单加价策略行动（占位策略；M3 完整版会做递归规划）。
净收益口径：本口拿下 = V − 出价；他人拿下且亏损（成交价 > 真值）时，
我方按 10% 计入补偿金；流拍 = 0。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace

from .belief import BeliefState
from .opponents import POLICIES, OppState, ToMState
from .rules import MAX_ROUND, resolve_round


@dataclass
class DecisionConfig:
    floor_bid: int = 30_000          # 摆烂价下限：永不出 0（用户规则：极烂也出几万捡漏）
    max_bid_cap: int = 30_000_000
    n_rollouts: int = 300
    softmax_temp: float = 0.005      # 0 = argmax；>0 = 在"近最优带"内做混合随机化
    softmax_band: float = 0.0005     # 混合策略只在"最优效用 − band"以内的候选里随机
                                     # （不可预测性是被读价的保险，不该牺牲 >≈5k 期望利润）

    wealth: int = 10_000_000         # 对数效用参照财富
    future_raise: float = 1.18       # 我方后续轮次加价系数（占位策略）


@dataclass
class EvalResult:
    win_prob_now: float      # 本口直接拿下概率
    win_prob_any: float      # 最终拿下概率（含后续轮）
    exp_profit: float        # 期望净收益
    eu: float                # 期望效用（对数财富增量）


class DecisionEngine:
    def __init__(self, cfg: DecisionConfig, rng: random.Random):
        self.cfg = cfg
        self.rng = rng
        self.last_predicted_second: int | None = None

    # ---- 候选价 ----
    def candidates(self, round_no: int, belief: BeliefState, tom: ToMState,
                   seats, st_by_seat, m_r: float, assets: int) -> list[int]:
        s = belief.summary()
        cands = {self.cfg.floor_bid, 50_000, 80_000, 120_000, 180_000, 250_000, 350_000,
                 500_000, 660_000, 800_000, 1_000_000, 1_350_000, 1_800_000, 2_400_000,
                 3_200_000, 4_500_000, 6_000_000, 8_000_000}
        if s.n_particles:
            cands.update((s.p25, s.p50, s.p75, s.p90))
            psec = tom.predicted_second(seats, st_by_seat, self.rng)
            if psec:
                cands.update(int(m_r * psec * f) for f in (1.02, 1.15, 1.35))
        cap = min(assets, self.cfg.max_bid_cap)
        return sorted(c for c in cands if self.cfg.floor_bid <= c <= cap)

    # ---- 前瞻评估 ----
    def evaluate(self, round_no: int, cands: list[int], belief: BeliefState, tom: ToMState,
                 seats, st_by_seat, ctx, my_seat: int) -> tuple[dict[int, EvalResult], int | None]:
        cfg = self.cfg
        particles = belief.particles
        vals = [p.value(ctx) for p in particles]
        n = len(particles)
        if n == 0 or not cands:
            return {}, None
        my_cap = max(belief.summary().p50, cfg.floor_bid)
        acc = {c: [0, 0, 0.0, 0.0] for c in cands}  # 本口拿下 / 终局拿下 / 净利 / 效用
        psec_samples: list[int] = []
        log_wealth = math.log(cfg.wealth)

        for _ in range(cfg.n_rollouts):
            idx = self.rng.randrange(n)
            V = vals[idx]
            types = {seat: tom.sample_type(seat, self.rng) for seat in seats}
            # 对手各轮出价（公共随机数：同一 rollout 内所有候选共享）
            prev_max = next(iter(st_by_seat.values())).prev_max_bid if st_by_seat else None
            prev_by_seat = {s: st_by_seat[s].prev_own_bid for s in seats}
            anchor = next(iter(st_by_seat.values())).public_anchor if st_by_seat else 0
            opp_bids: dict[int, dict[int, int]] = {}
            for rr in range(round_no, MAX_ROUND + 1):
                rb = {}
                for seat in seats:
                    st = OppState(round=rr, public_anchor=anchor,
                                  prev_max_bid=prev_max, prev_own_bid=prev_by_seat.get(seat))
                    rb[seat] = POLICIES[types[seat]].sample(st, self.rng)
                opp_bids[rr] = rb
                prev_max = max(rb.values()) if rb else prev_max
                prev_by_seat = rb
            cur = sorted(opp_bids[round_no].values(), reverse=True)
            if len(cur) >= 2:
                psec_samples.append(cur[1])

            for c in cands:
                winner = None
                price = None
                won_round = None
                my_prev = c
                for rr in range(round_no, MAX_ROUND + 1):
                    if rr == round_no:
                        my_bid = c
                    else:
                        my_bid = max(int(my_prev * cfg.future_raise), cfg.floor_bid)
                        my_bid = min(my_bid, max(my_cap, cfg.floor_bid))
                    bids = {my_seat: my_bid, **opp_bids[rr]}
                    w = resolve_round(bids, rr)
                    if w is not None:
                        winner, price, won_round = w, bids[w], rr
                        break
                    my_prev = my_bid
                if winner == my_seat:
                    profit = V - price
                elif winner is None:
                    profit = 0.0
                else:
                    profit = 0.10 * (price - V) if price > V else 0.0
                u = math.log(max(cfg.wealth + profit, 1.0)) - log_wealth
                a = acc[c]
                a[2] += profit
                a[3] += u
                if winner == my_seat:
                    a[1] += 1
                    if won_round == round_no:
                        a[0] += 1

        if psec_samples:
            psec_samples.sort()
            self.last_predicted_second = psec_samples[len(psec_samples) // 2]
        results = {
            c: EvalResult(a[0] / cfg.n_rollouts, a[1] / cfg.n_rollouts,
                          a[2] / cfg.n_rollouts, a[3] / cfg.n_rollouts)
            for c, a in acc.items()
        }
        return results, self.last_predicted_second

    # ---- 选择（含混合策略随机化） ----
    def choose(self, results: dict[int, EvalResult]) -> tuple[int, list[tuple[int, float]]]:
        alts = sorted(((c, r.eu) for c, r in results.items()), key=lambda kv: -kv[1])
        if not alts:
            raise ValueError("没有可评估的候选价")
        temp = self.cfg.softmax_temp
        if temp and temp > 0 and len(alts) > 1:
            # 混合策略只在"近最优带"内随机：不可预测性是被读价的保险，
            # 不应在明显更差的候选上浪费时间（早期版本无边界，会挑中低 15k+ 期望的价）。
            best_eu = alts[0][1]
            pool = [a for a in alts if best_eu - a[1] <= self.cfg.softmax_band]
            if len(pool) > 1:
                mx = pool[0][1]
                ws = [math.exp((eu - mx) / temp) for _, eu in pool]
                z = sum(ws)
                r = self.rng.random()
                acc = 0.0
                for (c, _eu), w in zip(pool, ws):
                    acc += w / z
                    if r <= acc:
                        return c, alts
        return alts[0][0], alts
