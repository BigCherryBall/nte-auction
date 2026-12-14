"""读心层：对手类型空间、参数化行为族与在线类型推断。

类型（"群众演员表"；先用心理学先验参数化，有日志后用数据校准参数）：
  锚定型 / 黏人型（跟价）/ 防守型 / 赌徒型 / 做局型 / 脚本型
每个行为族满足 interfaces.OpponentPolicy 形状（center / logpdf / sample）。

"黏人型"来自用户实测：自己没有信息，看别人出高价就以为有货，跟着出
（视野之外的价格）。"脚本型"复刻 ok-nte"逐口追踪"的估价+底价表公式，
行为高度可预测——跑这类脚本的对手可被精确建模。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .schema import BidsReveal


@dataclass
class OppState:
    """对手决策时可感知的局面（全部为公开信息）。"""

    round: int
    public_anchor: int = 0            # 可读到的「估价」水平（公共信息代理）
    prev_max_bid: int | None = None   # 上一轮公示的最高价
    prev_own_bid: int | None = None   # 该对手自己上一轮的出价


def _noise(rng: random.Random, center: float, spread: float) -> int:
    return max(1000, int(center * (1 + rng.uniform(-spread, spread))))


def _logpdf(center: float, spread: float, bid: int) -> float:
    """对数正态形状的对数似然（忽略与类型无关的公共常数）。"""
    if bid <= 0 or center <= 0:
        return -1e9
    z = math.log(bid / center) / max(spread, 0.01)
    return -0.5 * z * z - math.log(max(spread, 0.01))


class AnchorPolicy:
    """锚定型：围绕 50~99w 基础带、每轮 +10~20w 缓涨（用户实测口径）。"""

    name = "锚定型"

    def __init__(self, lo=500_000, hi=990_000, growth=150_000, spread=0.33, cap=3_500_000):
        self.lo, self.hi, self.growth, self.spread, self.cap = lo, hi, growth, spread, cap

    def center(self, st: OppState) -> float:
        return min((self.lo + self.hi) / 2 + self.growth * (st.round - 1), self.cap)

    def logpdf(self, st: OppState, bid: int) -> float:
        return _logpdf(self.center(st), self.spread, bid)

    def sample(self, st: OppState, rng: random.Random) -> int:
        return _noise(rng, self.center(st), self.spread)


class StickyPolicy:
    """黏人型：没有信息、跟高价（上一轮最高价 × 跟随系数）。"""

    name = "黏人型"

    def __init__(self, follow=1.0, spread=0.18, cold_ratio=0.85):
        self.follow, self.spread, self.cold_ratio = follow, spread, cold_ratio

    def center(self, st: OppState) -> float:
        if st.prev_max_bid:
            return st.prev_max_bid * self.follow
        return 745_000 * self.cold_ratio + 150_000 * (st.round - 1)

    def logpdf(self, st: OppState, bid: int) -> float:
        return _logpdf(self.center(st), self.spread, bid)

    def sample(self, st: OppState, rng: random.Random) -> int:
        return _noise(rng, self.center(st), self.spread)


class DefenderPolicy:
    """防守型：出「防秒价」，把第二名的门槛抬高，逼想秒的人多付。"""

    name = "防守型"

    def center(self, st: OppState) -> float:
        base = 745_000 + 150_000 * (st.round - 1)
        if st.prev_max_bid:
            base = max(base, st.prev_max_bid * 1.15)
        return base

    def logpdf(self, st: OppState, bid: int) -> float:
        return _logpdf(self.center(st), 0.2, bid)

    def sample(self, st: OppState, rng: random.Random) -> int:
        return _noise(rng, self.center(st), 0.2)


class GamblerPolicy:
    """赌徒型：大部分时候正常，偶尔一把跳大（情绪化 / 追大红）。"""

    name = "赌徒型"

    def __init__(self, spike_prob=0.3, spike_lo=2.0, spike_hi=4.5, spread=0.25):
        self.spike_prob, self.spike_lo, self.spike_hi, self.spread = spike_prob, spike_lo, spike_hi, spread
        self._base = AnchorPolicy()

    def center(self, st: OppState) -> float:
        return self._base.center(st)

    def logpdf(self, st: OppState, bid: int) -> float:
        b = self.center(st)
        p1 = (1 - self.spike_prob) * math.exp(_logpdf(b, self.spread, bid))
        spike = b * (self.spike_lo + self.spike_hi) / 2
        p2 = self.spike_prob * math.exp(_logpdf(spike, 0.35, bid))
        return math.log(max(p1 + p2, 1e-300))

    def sample(self, st: OppState, rng: random.Random) -> int:
        if rng.random() < self.spike_prob:
            return _noise(rng, self.center(st) * rng.uniform(self.spike_lo, self.spike_hi), 0.2)
        return _noise(rng, self.center(st), self.spread)


class TrapperPolicy:
    """做局型：刻意抬价诱人高价拍下、吃亏损补偿金（输了不花钱）。"""

    name = "做局型"

    def center(self, st: OppState) -> float:
        return 745_000 * 1.6 + 200_000 * (st.round - 1)

    def logpdf(self, st: OppState, bid: int) -> float:
        return _logpdf(self.center(st), 0.3, bid)

    def sample(self, st: OppState, rng: random.Random) -> int:
        return _noise(rng, self.center(st), 0.3)


class ScriptPolicy:
    """脚本型：ok-nte"逐口追踪"式公式（估价 + 固定底价表），高度可预测。"""

    name = "脚本型"
    RESERVES = (340_000, 270_000, 180_000, 160_000, 150_000)

    def center(self, st: OppState) -> float:
        r = min(max(st.round, 1), 5)
        return st.public_anchor + self.RESERVES[r - 1]

    def logpdf(self, st: OppState, bid: int) -> float:
        return _logpdf(self.center(st), 0.06, bid)

    def sample(self, st: OppState, rng: random.Random) -> int:
        return _noise(rng, self.center(st), 0.06)


POLICIES: dict[str, object] = {
    p.name: p
    for p in (AnchorPolicy(), StickyPolicy(), DefenderPolicy(),
              GamblerPolicy(), TrapperPolicy(), ScriptPolicy())
}

DEFAULT_TYPE_PRIOR = {
    "锚定型": 0.30, "黏人型": 0.30, "防守型": 0.12,
    "赌徒型": 0.12, "做局型": 0.08, "脚本型": 0.08,
}


class ToMState:
    """对手类型后验（每个座位独立）+ 出价预测。"""

    def __init__(self, seats, my_seat: int, type_prior: dict[str, float] | None = None):
        self.my_seat = my_seat
        prior = dict(type_prior or DEFAULT_TYPE_PRIOR)
        self.posteriors: dict[int, dict[str, float]] = {
            s: dict(prior) for s in seats if s != my_seat
        }
        self.observations = 0

    def observe(self, reveal: BidsReveal, states: dict[int, OppState]) -> None:
        """用一轮公示的出价做贝叶斯类型更新（天黑了只有名次时暂不更新）。"""
        if not reveal.bids:
            return
        for seat, bid in reveal.bids.items():
            post = self.posteriors.get(seat)
            if post is None:
                continue
            st = states.get(seat) or OppState(round=reveal.round)
            loglik = {name: policy.logpdf(st, bid) for name, policy in POLICIES.items()}
            mx = max(loglik.values())
            w = {name: post[name] * math.exp(loglik[name] - mx) for name in post}
            z = sum(w.values())
            if z <= 0:
                continue
            self.posteriors[seat] = {name: w[name] / z for name in w}
            self.observations += 1

    def sample_type(self, seat: int, rng: random.Random) -> str:
        post = self.posteriors[seat]
        names = list(post)
        return rng.choices(names, weights=[post[n] for n in names], k=1)[0]

    def predict_bid(self, seat: int, st: OppState, rng: random.Random, n: int = 1) -> list[int]:
        return [POLICIES[self.sample_type(seat, rng)].sample(st, rng) for _ in range(n)]

    def predicted_second(self, seats, st_by_seat: dict[int, OppState],
                         rng: random.Random, n: int = 64) -> int | None:
        """预测「次高价」的中位数（用于候选价与预案）。"""
        if not seats:
            return None
        seconds = []
        for _ in range(n):
            bids = sorted(
                (POLICIES[self.sample_type(s, rng)].sample(st_by_seat[s], rng) for s in seats),
                reverse=True,
            )
            if len(bids) >= 2:
                seconds.append(bids[1])
            elif bids:
                seconds.append(bids[0])
        if not seconds:
            return None
        seconds.sort()
        return seconds[len(seconds) // 2]

    def type_posterior(self, seat: int) -> dict[str, float]:
        return dict(self.posteriors[seat])

    def top_type(self, seat: int) -> str:
        post = self.posteriors[seat]
        return max(post, key=post.get)

    def trap_flag(self, seat: int, bid: int, summary, factor: float = 1.1) -> bool:
        """出价显著超过"我方后验上限"：要么他看到了我们没看到的东西，要么在做局。"""
        return bid > summary.p90 * factor
