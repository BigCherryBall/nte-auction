# -*- coding: utf-8 -*-
"""用游戏的「当前估价」给识别结果对账 —— 整套眼睛最重要的一环。

游戏口径（玩家实测，已写入 README/游戏说明）：
    估价 = Σ 已确定藏品的真实价值
         + Σ 尺寸已知、品质未知的藏品：该形状下的**最低**价值
         + Σ 其他"出现过但没确定"的藏品：其可能性的**最低**价值

因为图鉴 227 件的品质/形状/价值全都有，这个数可以精确复算。于是：
- 复算值 == 屏幕上的「当前估价」 → 识别大概率正确（绿标）；
- 不相等 → 一定有一处读错了（红标），并给出两种解释里哪个更接近，
  让用户/后续校准能立刻定位（这也是阶段 B 调阈值的主指标）。

两种解释（画面本身有歧义，用估价反推）：
    A 矩形即已知形状：一块彩色矩形 = 一件"品质+尺寸已知"的藏品；
    B 彩色区域是碎彩格：一块彩色矩形 = rows×cols 个"只知品质"的彩格
      （同一件未知大件被随机展示了多格，或相邻两件恰好拼成矩形）。
两种解释算出来的数差别很大，游戏的估价会直接指认是哪一种。
"""

from __future__ import annotations

from dataclasses import dataclass

from .catalog_link import ItemLink
from .frame_grid import FrameGrid, RegionView


@dataclass
class Estimate:
    total: int                      # 解释 A（矩形=已知形状）
    alt_total: int                  # 解释 B（彩色区域=碎彩格）
    breakdown: list[tuple[str, int]]

    def describe(self, limit: int = 6) -> str:
        parts = [f"{k}={v:,}" for k, v in self.breakdown[:limit]]
        more = f" …(+{len(self.breakdown) - limit})" if len(self.breakdown) > limit else ""
        return f"A={self.total:,} B={self.alt_total:,} | " + " ".join(parts) + more


def _mult(quality: str | None, buffs: dict[str, float] | None) -> float:
    if not buffs or not quality:
        return 1.0
    return float(buffs.get(quality, 1.0))


def estimate_from_regions(regions: list[RegionView], link: ItemLink,
                          buffs: dict[str, float] | None = None) -> Estimate:
    """按游戏口径复算"当前估价"。buffs: {品质: 倍率}（场地条件 加倍！/加倍！！！）。"""
    total = 0
    alt = 0
    breakdown: list[tuple[str, int]] = []
    for r in regions:
        m = _mult(r.quality, buffs)
        if r.item:
            it = link.catalog.by_quality.get(r.quality or "", [])
            item = link.item(r.item) if r.item in link.by_dafu_name else _find_catalog_item(link, r.item)
            if item is None:
                continue
            v = int(round(item.value * m))
            total += v
            alt += v
            breakdown.append((f"{r.item}", v))
            continue
        if r.size_known:
            base = link.min_value(r.quality, r.rows, r.cols)
            v = int(round(base * m))
            total += v
            alt += int(round(link.min_value(r.quality, None, None) * m)) * r.rows * r.cols
            breakdown.append((f"{r.quality or '?'}{r.rows}×{r.cols}", v))
        else:
            v = int(round(link.min_value(r.quality, None, None) * m))
            total += v * r.rows * r.cols
            alt += v * r.rows * r.cols
            breakdown.append((f"{r.quality or '?'}彩格×{r.rows * r.cols}", v * r.rows * r.cols))
    return Estimate(total, alt, breakdown)


def _find_catalog_item(link: ItemLink, name: str):
    for it in link.catalog.items:
        if it.name == name:
            return it
    return None


@dataclass
class Verdict:
    ok: bool
    used: str                       # "A" / "B" / "?"
    game: int | None
    mine: int | None
    diff: int | None
    note: str = ""
    partial: bool = False           # True = 只看到可视区，对不上是正常的（不是读错）

    def __str__(self) -> str:
        if self.game is None:
            return "识别未对账（没读到当前估价）"
        if self.ok:
            return f"识别✓ 对账一致（{self.mine:,}，解释{self.used}）"
        if self.partial:
            return (f"识别~ 未整仓对账（我看 {self.mine:,} / 全仓 {self.game:,}，"
                    f"差 {self.diff:+,} 来自可视区之外）")
        return f"识别✗ 与游戏估价不符：我算 {self.mine:,} / 游戏 {self.game:,}（差 {self.diff:+,}）{self.note}"


def reconcile(regions: list[RegionView] | FrameGrid, game_estimate: int | None,
              link: ItemLink, buffs: dict[str, float] | None = None,
              tol: int = 0, partial_view: bool = False) -> Verdict:
    """把复算结果和屏幕读数对齐，并判定该用哪种解释。

    partial_view=True（只截了 10 行可视区）：游戏估价里还包含可视区之外的藏品，
    必然比我们算的大，所以"对不上"是预期的，只做提示、不算识别错误。
    """
    if isinstance(regions, FrameGrid):
        regions = regions.regions
    est = estimate_from_regions(regions, link, buffs)
    if game_estimate is None:
        return Verdict(False, "?", None, est.total, None, "（没读到「当前估价」）")
    cands = [("A", est.total), ("B", est.alt_total)]
    best = min(cands, key=lambda kv: abs(kv[1] - game_estimate))
    diff = best[1] - game_estimate
    ok = abs(diff) <= tol
    note = ""
    if not ok and est.total != est.alt_total:
        other = "B" if best[0] == "A" else "A"
        note = f"（另一种解释{other}={dict(cands)[other]:,}）"
    return Verdict(ok, best[0], game_estimate, best[1], diff, note,
                   partial=bool(partial_view and not ok))
