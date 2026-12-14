"""信念层：维护"仓库假设"粒子集，输出价值后验摘要。

两级更新策略（避免粒子被强观测筛灭绝）：
- 结构类观测（轮廓 OutlineItem / 身份 ItemIdentity）→ 条件再生成
  （pins：按形状+位置钉住并逐级升级；includes：必须包含的藏品），
  并把全部历史观测当过滤器回放；
- 总格数（TotalCells）→ 直接做进生成（DP 精确条件采样，见 spawn）；
- 其余过滤类观测（彩格/件数/均价等）→ 硬筛，存活过低时用"条件再生成 +
  历史回放"兜底；仍救不回时标记 degraded=True（保留旧粒子，统计不纯——
  消费方（会话/UI）应先检查该标志，或用 trace 轨迹定位）。
  （M1 完整版将按每类观测做精确条件提议；当前是"结构性条件生成"近似。）

调试：构造时传入 Trace（见 debug.py），关键节点会记录结构化轨迹，
便于定位"是哪条观测、哪个条件把粒子吃掉的"。
"""

from __future__ import annotations

import random
import statistics
from typing import Iterable

from .debug import Trace
from .match import MatchContext
from .observations import ItemIdentity, Observation, OutlineItem, TierCells, TotalCells
from .schema import ValueSummary
from .spawn import SpawnModel
from .warehouse import Warehouse


class BeliefState:
    def __init__(
        self,
        spawn: SpawnModel,
        ctx: MatchContext,
        n_particles: int,
        rng: random.Random,
        *,
        n: int | None = None,
        tier_counts: dict[str, int] | None = None,
        group_counts: dict[tuple[str, ...], int] | None = None,
        min_particles: int | None = None,
        rich_threshold: int = 2_000_000,
        trace: Trace | None = None,
    ):
        self.spawn = spawn
        self.ctx = ctx
        self.rng = rng
        self.trace = trace or Trace()  # 默认关闭：emit 是空操作
        self.n_target = n_particles
        self._gen: dict = dict(n=n, tier_counts=tier_counts, group_counts=group_counts)
        self.min_particles = (min_particles if min_particles is not None
                              else max(20, n_particles // 4))
        self.rich_threshold = rich_threshold
        self.obs_history: list[Observation] = []
        self._pins: list[tuple[int, int, int, int, str | None, str | None]] = []
        self._includes: list[str] = []
        self.degraded = False
        self.particles: list[Warehouse] = self._regenerate(n_particles)
        if not self.particles:
            self.particles = self._sample_unconditioned()
        self._prior_std = self._std()
        vals = self._values()
        mean = sum(vals) / len(vals) if vals else 0.0
        rich = (sum(1 for v in vals if v >= rich_threshold) / len(vals)) if vals else 0.0
        self.trace.say("信念", f"先验就绪：{self.size} 个仓库假设；E[V]={mean:,.0f}，"
                              f"P(富仓≥{rich_threshold / 10000:.0f}w)={rich:.0%}")
        self.trace.emit("belief.init", n_particles=n_particles, actual=self.size,
                        prior_std=int(self._prior_std))

    # ---- 生成与更新 ----

    def _sample_unconditioned(self) -> list[Warehouse]:
        out: list[Warehouse] = []
        tries = 0
        while len(out) < self.min_particles and tries < self.min_particles * 20:
            tries += 1
            wh = Warehouse.generate(self.spawn, self.rng, **self._gen)
            if wh.skipped == 0:
                out.append(wh)
        return out

    def _regenerate(self, count: int) -> list[Warehouse]:
        out: list[Warehouse] = []
        tries, limit = 0, count * 20
        while len(out) < count and tries < limit:
            tries += 1
            wh = Warehouse.generate(
                self.spawn, self.rng,
                pins=self._pins or None, includes=self._includes or None,
                **self._gen,
            )
            if wh.skipped:
                continue
            if all(o.weight(wh) > 0 for o in self.obs_history):
                out.append(wh)
        self.trace.emit("belief.regen", requested=count, tries=tries, accepted=len(out),
                        pins=len(self._pins), includes=len(self._includes),
                        total_cells=self._gen.get("total_cells"))
        return out

    def _add_pin(self, rows: int, cols: int, y: int, x: int,
                 quality: str | None = None, name: str | None = None) -> None:
        """登记/升级一根引脚：同一矩形重复揭示时合并（轮廓→品质→身份逐级补全）。"""
        for i, (r, c, yy, xx, q, n) in enumerate(self._pins):
            if (r, c, yy, xx) == (rows, cols, y, x):
                self._pins[i] = (r, c, yy, xx, q or quality, n or name)
                return
        self._pins.append((rows, cols, y, x, quality, name))

    def apply(self, obs_list: Iterable[Observation]) -> float:
        """应用一批观测；返回粒子健康度（当前粒子数 / 目标粒子数）。"""
        obs_list = list(obs_list)
        if not obs_list:
            return self.size / max(self.n_target, 1)
        before = self.size
        structural = False
        pending_tier: dict[str, int] | None = None
        for o in obs_list:
            if isinstance(o, OutlineItem):
                self._add_pin(o.rows, o.cols, o.y, o.x, quality=o.quality)
                structural = True
            elif isinstance(o, ItemIdentity):
                if o.y is not None and o.rows is not None and o.cols is not None:
                    self._add_pin(o.rows, o.cols, o.y, o.x, name=o.name)
                else:
                    self._includes.append(o.name)
                structural = True
            elif isinstance(o, TotalCells):
                # 总格数：DP 精确条件采样（做进生成，不靠硬筛）
                self._gen["total_cells"] = o.n
                structural = True
            elif isinstance(o, TierCells):
                pending_tier = {o.quality: o.n}  # 先收集，和总格数组成二维约束
        if pending_tier is not None:
            if self._gen.get("total_cells"):
                self._gen["tier_cells"] = pending_tier
                structural = True
            else:
                # 没有总格数时无法二维条件化：退化为普通筛选（可能掉粒子，轨迹可见）
                self.trace.emit("belief.tier_cells_degraded",
                                detail="无 total_cells，TierCells 退化为普通筛选",
                                tier_cells=pending_tier)
        self.obs_history.extend(obs_list)

        if structural:
            fresh = self._regenerate(self.n_target)
            if len(fresh) >= self.min_particles:
                self.particles = fresh
                self.degraded = False
            else:
                self.degraded = True  # 条件生成失败：保留旧粒子并标记（记录事件）
        else:
            survivors = [p for p in self.particles if all(o.weight(p) > 0 for o in obs_list)]
            if len(survivors) >= self.min_particles:
                self.particles = survivors
            else:
                fresh = self._regenerate(self.n_target)
                if len(fresh) > len(survivors):
                    self.particles = fresh
                    self.degraded = False
                elif survivors:
                    self.particles = survivors
                else:
                    self.degraded = True  # 全灭：保留旧粒子（统计不纯，事件已记录）

        health = self.size / max(self.n_target, 1)
        # —— 思路输出：这批观测是怎么改变估值的 ——
        brief = "、".join(o.describe() for o in obs_list[:4])
        if len(obs_list) > 4:
            brief += "…"
        vals = self._values()
        mean = sum(vals) / len(vals) if vals else 0.0
        rich = (sum(1 for v in vals if v >= self.rich_threshold) / len(vals)) if vals else 0.0
        if structural:
            cond = []
            if self._pins:
                cond.append(f"{len(self._pins)} 根轮廓引脚")
            if self._includes:
                cond.append(f"{len(self._includes)} 件揭盲")
            if self._gen.get("total_cells") is not None:
                cond.append(f"总格数={self._gen['total_cells']}")
            if self._gen.get("tier_cells"):
                cond.append(f"品质格数={self._gen['tier_cells']}")
            cond_txt = "、".join(cond) if cond else "无"
            self.trace.say("信念", f"收到观测[{brief}] → 结构性条件（{cond_txt}）"
                                  f"重新生成仓库假设 {before}→{self.size} 个；"
                                  f"更新后 E[V]={mean:,.0f}，P(富仓)={rich:.0%}")
        else:
            self.trace.say("信念", f"收到观测[{brief}] → 按一致性过滤 "
                                  f"{before}→{self.size} 个仓库假设；"
                                  f"更新后 E[V]={mean:,.0f}，P(富仓)={rich:.0%}")
        if self.degraded:
            self.trace.say("信念", "⚠ 粒子不足，当前后验不可靠（详见 dump 中的 belief.regen 事件）")
        self.trace.emit(
            "belief.apply", n_obs=len(obs_list), structural=structural,
            before=before, after=self.size, health=round(health, 3),
            degraded=self.degraded,
            obs=[o.describe() for o in obs_list][:6],
        )
        return health

    # ---- 摘要输出 ----

    @property
    def size(self) -> int:
        return len(self.particles)

    def _values(self) -> list[int]:
        return [p.value(self.ctx) for p in self.particles]

    def _std(self) -> float:
        vals = self._values()
        return statistics.pstdev(vals) if len(vals) > 1 else 0.0

    def summary(self) -> ValueSummary:
        vals = sorted(self._values())
        n = len(vals)
        if n == 0:
            return ValueSummary(0, 0.0, 0, 0, 0, 0, 0, 0.0, 0.0, self.rich_threshold)

        def q(p: float) -> int:
            return vals[min(n - 1, int(round(p * (n - 1))))]

        rich = sum(1 for v in vals if v >= self.rich_threshold) / n
        info = 0.0 if self._prior_std <= 0 else max(0.0, 1 - self._std() / self._prior_std)
        return ValueSummary(
            n_particles=n, mean=sum(vals) / n,
            p10=q(0.10), p25=q(0.25), p50=q(0.50), p75=q(0.75), p90=q(0.90),
            p_rich=rich, info_score=info, rich_threshold=self.rich_threshold,
        )

    def presence_prob(self, item_name: str) -> float:
        if not self.particles:
            return 0.0
        hit = sum(1 for p in self.particles if item_name in p.names())
        return hit / len(self.particles)

    def prob_any_present(self, names: Iterable[str]) -> float:
        if not self.particles:
            return 0.0
        names = set(names)
        hit = sum(1 for p in self.particles if p.names() & names)
        return hit / len(self.particles)

    def local_forecast(self, y: int, x: int) -> dict:
        """局部预测：坐标为 (y,x) 的格子上"覆盖物"的后验。

        这就是内核版的"视觉想象力"：对任何局部区域，给出"这里是物品的概率、
        覆盖物的品质分布、覆盖物的期望价值"。空白区域不输入任何观测也能查询，
        得到的是"按先验+已有信息，这里期望有什么"。
        """
        vals: list[int] = []
        quals: dict[str, int] = {}
        for p in self.particles:
            for pl in p.placed:
                if pl.covers(y, x):
                    vals.append(self.ctx.item_value(pl.item))
                    quals[pl.item.quality] = quals.get(pl.item.quality, 0) + 1
                    break
        if not vals:
            return {"covered_rate": 0.0, "exp_value": 0.0, "quality_dist": {}}
        total_q = sum(quals.values())
        return {
            "covered_rate": len(vals) / len(self.particles),
            "exp_value": sum(vals) / len(vals),
            "quality_dist": {k: v / total_q
                             for k, v in sorted(quals.items(), key=lambda kv: -kv[1])},
        }
