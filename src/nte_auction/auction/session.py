"""会话壳：MatchSession 编排五层认知架构（设计见 docs/model-design.md §6）。

生命周期：
    on_start（构造时）→ 每轮 [on_intel → recommend → on_my_bid → on_reveal]
    → on_settle（回填真值）→ export（落盘）。

纪律：
- 所有随机（粒子采样、对手采样、混合策略）走会话内单一 RNG
  → 同种子 + 同输入 = 同输出（可重放、可回测）；
- 纯函数核心之外的逻辑只做编排与记录；
- 调试：debug.enable() / NTE_AUCTION_DEBUG=1 / SessionConfig(debug=True) 任一开启后，
  各层把"思路"逐轮讲出来（本会话负责 [决策]/[输出]/[读心]/[结算] 段）。
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .belief import BeliefState
from .debug import Trace
from .decision import DecisionConfig, DecisionEngine
from .expression import make_recommendation
from .match import MatchContext
from .observations import obs_to_dict
from .opponents import OppState, ToMState
from .records import MatchRecord, RecordStore, RoundRecord, regret_analysis
from .rules import MULTIPLIERS
from .schema import (
    BidsReveal,
    MatchSetup,
    Recommendation,
    RoundIntel,
    Settlement,
)
from .spawn import SpawnModel


@dataclass
class SessionConfig:
    n_particles: int = 3000
    seed: int = 0
    model_version: str = "core-0.3"
    rich_threshold: int = 2_000_000
    debug: bool | None = None    # True/False 单场覆盖；None = 跟随 debug.enable()/环境变量
    decision: DecisionConfig = field(default_factory=DecisionConfig)


class MatchSession:
    def __init__(self, cfg: SessionConfig, setup: MatchSetup, spawn: SpawnModel):
        self.cfg = cfg
        self.setup = setup
        self.rng = random.Random(cfg.seed)
        self.trace = Trace(enabled=cfg.debug)
        self.ctx = MatchContext(venue=setup.venue, conditions=setup.conditions)
        self.belief = BeliefState(spawn, self.ctx, cfg.n_particles, self.rng,
                                  rich_threshold=cfg.rich_threshold, trace=self.trace)
        self.tom = ToMState([p.seat for p in setup.players], my_seat=setup.my_seat)
        self.decision = DecisionEngine(cfg.decision, self.rng)
        self.estimate: int | None = None
        self.current_round = 0
        self.last_reveal: BidsReveal | None = None
        self.record = MatchRecord(match_id=f"m{cfg.seed:08d}-{setup.my_character}",
                                  seed=cfg.seed, model_version=cfg.model_version,
                                  setup=asdict(setup))
        self._current: RoundRecord | None = None
        self.trace.say("会话", f"开局：{setup.venue}，我方 座{setup.my_seat}（{setup.my_character}），"
                              f"资产 {setup.my_assets:,}")
        self.trace.emit("session.start", venue=setup.venue, my_seat=setup.my_seat,
                        my_character=setup.my_character, debug=cfg.debug)

    # ---- 每轮编排 ----

    def on_intel(self, intel: RoundIntel) -> float:
        """输入本轮情报（公开 + 私有）与「当前估价」；返回粒子健康度。"""
        self.current_round = intel.round
        if intel.system_estimate:
            self.estimate = intel.system_estimate
        if intel.system_estimate:
            self.trace.say("会话", f"R{intel.round} 情报：公开 {len(intel.public)} 条、"
                                  f"私有 {len(intel.private)} 条；屏幕上「当前估价」="
                                  f"{intel.system_estimate:,}")
        health = self.belief.apply(intel.public + intel.private)
        self._current = RoundRecord(
            round=intel.round, system_estimate=self.estimate,
            intel_public=[obs_to_dict(o) for o in intel.public],
            intel_private=[obs_to_dict(o) for o in intel.private],
        )
        self.record.rounds.append(self._current)
        self.trace.emit("session.intel", round=intel.round, estimate=self.estimate,
                        public=len(intel.public), private=len(intel.private),
                        health=round(health, 3), degraded=self.belief.degraded)
        return health

    def _opp_states(self, round_no: int) -> dict[int, OppState]:
        prev_max = None
        if self.last_reveal and self.last_reveal.bids:
            prev_max = max(self.last_reveal.bids.values())
        states = {}
        for p in self.setup.players:
            if p.seat == self.setup.my_seat:
                continue
            prev_own = None
            if self.last_reveal and self.last_reveal.bids:
                prev_own = self.last_reveal.bids.get(p.seat)
            states[p.seat] = OppState(round=round_no, public_anchor=self.estimate or 0,
                                      prev_max_bid=prev_max, prev_own_bid=prev_own)
        return states

    def recommend(self) -> Recommendation:
        """本轮的估值摘要 + 建议出价（含意图与预案）。"""
        r = self.current_round
        if r <= 0:
            raise RuntimeError("请先 on_intel() 输入本轮情报")
        seats = [p.seat for p in self.setup.players if p.seat != self.setup.my_seat]
        states = self._opp_states(r)
        m_r = MULTIPLIERS.get(r, 1.0)
        cands = self.decision.candidates(r, self.belief, self.tom, seats, states,
                                         m_r, self.setup.my_assets)
        results, psec = self.decision.evaluate(r, cands, self.belief, self.tom, seats,
                                               states, self.ctx, self.setup.my_seat)
        best, alts = self.decision.choose(results)
        rec = make_recommendation(r, best, results, self.belief.summary(), psec, m_r,
                                  self.cfg.decision.floor_bid, self.rng)
        if self._current is not None:
            self._current.recommendation = asdict(rec)

        # —— 思路输出：定价与选择过程 ——
        psec_txt = f"{psec:,}" if psec else "未知"
        top = results[alts[0][0]]
        self.trace.say("决策", f"R{r} 定价：候选 {len(cands)} 个价（{min(cands):,}~{max(cands):,}）；"
                              f"预测对手次高≈{psec_txt}")
        self.trace.say("决策", f"  全库最优 {alts[0][0]:,}（本口拿下 {top.win_prob_now:.0%}，"
                              f"期望收益 {top.exp_profit:,.0f}）")
        if len(alts) > 1:
            self.trace.say("决策", f"  近最优带内随机 → 选定 {best:,}"
                                  f"（相对全库最优的效用差 {abs(alts[0][1] - results[best].eu):.4f}）")
        self.trace.say("输出", f"R{r}：{best:,} → 尾数处理后 {rec.amount:,} [{rec.intent}]；"
                              f"{rec.rationale}")
        for line in rec.contingency:
            self.trace.say("预案", f"  {line}")
        self.trace.emit(
            "decision.recommend", round=r, m_r=m_r, candidates=len(cands),
            predicted_second=psec, raw_best=best, amount=rec.amount, intent=rec.intent,
            win_prob=round(rec.win_prob, 3), exp_profit=int(rec.expected_profit),
            eu_best=round(results[best].eu, 5),
            alternatives=[(c, round(e, 5)) for c, e in alts[:3]],
            degraded=self.belief.degraded,
        )
        return rec

    def on_my_bid(self, amount: int) -> None:
        """记录我方实际出价（影子模式下 = 建议价；人肉模式下可能不同）。"""
        if self._current is None:
            return
        self._current.my_bid = amount
        saved = self._current.recommendation
        self._current.followed = None if saved is None else (saved["amount"] == amount)
        self.trace.emit("session.my_bid", round=self.current_round, amount=amount,
                        followed=self._current.followed)

    def on_reveal(self, reveal: BidsReveal) -> None:
        """输入本轮公示（天黑了给名次）→ 读心层做类型贝叶斯更新。"""
        self.tom.observe(reveal, self._opp_states(reveal.round))
        self.last_reveal = reveal
        if self._current is not None and self._current.round == reveal.round:
            self._current.reveal = {"bids": reveal.bids, "ranks": reveal.ranks}
        if reveal.bids is not None:
            parts = "  ".join(
                f"座{s}→{self.tom.top_type(s)}（{max(self.tom.type_posterior(s).values()):.0%}）"
                for s in self.tom.posteriors
            )
            self.trace.say("读心", f"R{reveal.round} 公示后：{parts}")
        else:
            self.trace.say("读心", f"R{reveal.round}「天黑了」，仅名次，本次不更新类型后验")
        self.trace.emit(
            "tom.update", round=reveal.round, blind=reveal.bids is None,
            posterior={s: (self.tom.top_type(s), round(max(self.tom.type_posterior(s).values()), 2))
                       for s in self.tom.posteriors},
        )

    # ---- 结算与导出 ----

    def on_settle(self, s: Settlement) -> dict:
        """结算回填：真值入档、算本局盈亏、返回复盘（遗憾分析）。"""
        self.record.settlement = {
            "true_items": [asdict(it) for it in (s.true_items or [])],
            "true_value": s.true_value,
            "final_price": s.final_price,
            "winner_seat": s.winner_seat,
        }
        self.record.winner_seat = s.winner_seat
        if (s.winner_seat == self.setup.my_seat and s.final_price is not None
                and s.true_value is not None):
            self.record.pnl = s.true_value - s.final_price
            self.record.my_price = s.final_price
        elif (s.winner_seat is not None and s.final_price is not None
              and s.true_value is not None and s.final_price > s.true_value):
            self.record.pnl = int(0.10 * (s.final_price - s.true_value))  # 亏损补偿金
        else:
            self.record.pnl = 0
        regret = regret_analysis(self.record.to_dict())
        br = regret.get("best_round")
        tail = (f"事后最优：R{br['round']} 以 {br['cost']:,} 拿下（利润 {br['profit_if_taken']:,}）"
                if br else "事后无「直接拿下」有利机会")
        self.trace.say("结算", f"真值 {s.true_value:,}，成交 {s.final_price}（胜者 座{s.winner_seat}）；"
                              f"我方盈亏 {self.record.pnl:,}；{tail}；遗憾 {regret.get('regret')}")
        self.trace.emit("session.settle", winner=s.winner_seat, price=s.final_price,
                        true_value=s.true_value, pnl=self.record.pnl,
                        regret=regret.get("regret"), degraded=self.belief.degraded)
        return regret

    def export(self, store: RecordStore) -> Path:
        return store.save(self.record)
