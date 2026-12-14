# -*- coding: utf-8 -*-
"""事实（FrameGrid 的签名）→ auction.observations 里的观测对象。

单独一个模块，因为它是"眼睛 ↔ 模型"唯一的口径转换处，必须能脱离画面做单元测试。
"""

from __future__ import annotations

from nte_auction.auction.observations import (
    CellsAvgValue,
    ItemIdentity,
    Observation,
    OutlineItem,
    QualityCell,
    TierAvgValue,
    TierCells,
    TierCount,
    TierSetCount,
    TotalCells,
    TotalCount,
    ValueSum,
)

from .frame_grid import FrameGrid


def facts_to_observations(facts: list[tuple]) -> list[Observation]:
    out: list[Observation] = []
    for f in facts:
        kind = f[0]
        if kind == "id":                        # ("id", name, y, x, rows, cols)
            out.append(ItemIdentity(f[1], f[2], f[3], f[4], f[5]))
        elif kind == "ol":                      # ("ol", y, x, rows, cols, quality|None)
            out.append(OutlineItem(f[1], f[2], f[3], f[4], f[5]))
        elif kind == "qc":                      # ("qc", y, x, quality)
            out.append(QualityCell(f[1], f[2], f[3]))
        else:                                   # pragma: no cover - 事实类型由本模块定义
            raise ValueError(f"未知事实类型 {kind}")
    return out


def grid_observations(grid: FrameGrid, consume: bool = True) -> list[Observation]:
    """把 FrameGrid 里"还没喂过模型"的事实转成观测。"""
    facts = grid.new_facts() if consume else grid.peek_new_facts()
    return facts_to_observations(facts)


# ---------------------------------------------------------------------------
# 情报窗口的读数 → 观测
# ---------------------------------------------------------------------------

# 信念层对观测的处理方式不一样（见 auction/belief.py）：
# - 结构性（能进生成器的）→ 条件采样，不会掉粒子：TotalCells / TierCells
# - 其余都是"硬筛"：粒子数瞬间掉到 1/N → 触发退化重生成 → 又慢又不可靠
#   模型 README 里也写了"数值等式在件数多时仍靠硬筛，正式使用前不要接入强依赖"。
# 所以默认只喂结构性观测，其它读数只显示、不喂（M1 补齐 DP 条件采样后再打开）。
STRUCTURAL_KEYS = ("total_cells",)
STRUCTURAL_PREFIXES = ("tier_cells:",)


def is_structural_key(key: str) -> bool:
    return key in STRUCTURAL_KEYS or key.startswith(STRUCTURAL_PREFIXES)


# 情报 key 的约定（与 hud.parse_intel 对齐）：
#   total            总件数
#   set_count:紫,金,红  某组品质合计件数
#   tier_count:<q>   某品质件数
#   total_cells      总占格数
#   tier_cells:<q>   某品质占格数
#   tier_avg:<q>     某品质均价
#   cells_avg:<n>    n 格藏品均价
#   tier_sum:<q>     某品质价值总额
def intel_to_observations(intel: dict[str, int], safe_only: bool = True) -> list[Observation]:
    """把情报读数转成观测。safe_only=True 时只输出"结构性"观测（不会让粒子灭绝）。"""
    out: list[Observation] = []
    for key, value in intel.items():
        if not isinstance(value, int) or value < 0:
            continue
        if safe_only and not is_structural_key(key):
            continue
        if key == "total":
            out.append(TotalCount(value))
        elif key == "total_cells":
            out.append(TotalCells(value))
        elif key.startswith("set_count:"):
            quals = tuple(key.split(":", 1)[1].split(","))
            out.append(TierSetCount(quals, value))
        elif key.startswith("tier_count:"):
            out.append(TierCount(key.split(":", 1)[1], value))
        elif key.startswith("tier_cells:"):
            out.append(TierCells(key.split(":", 1)[1], value))
        elif key.startswith("tier_avg:"):
            out.append(TierAvgValue(key.split(":", 1)[1], value))
        elif key.startswith("cells_avg:"):
            out.append(CellsAvgValue(int(key.split(":", 1)[1]), value))
        elif key.startswith("tier_sum:"):
            out.append(ValueSum(key.split(":", 1)[1], value))
    return out
