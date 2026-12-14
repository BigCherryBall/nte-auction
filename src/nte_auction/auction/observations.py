"""观测：玩家在局内获得的每一条信息 → 对仓库假设的一致性校验。

约定：weight(wh) 返回"该假设下看到这条信息的概率"。
- 硬信息（件数/彩格/轮廓/身份）返回 0/1；
- 数值类（金色总额/均价）当前也是暴力 0/1，精确条件采样见 M1；
- 随机展示类观测的"被抽中概率"似然（软权重）属 M1，当前按硬校验近似。

结构类观测（OutlineItem / ItemIdentity）在信念层走"条件再生成"而非硬筛
（见 belief.py），避免粒子被精确位置/身份筛灭绝。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from .warehouse import Warehouse


class Observation:
    """观测基类：weight(仓库假设) -> 概率。"""

    def weight(self, wh: Warehouse) -> float:
        raise NotImplementedError

    def describe(self) -> str:
        return self.__class__.__name__


@dataclass
class TotalCount(Observation):
    """本局藏品总件数（拍卖师/启言1）。"""

    n: int

    def weight(self, wh: Warehouse) -> float:
        return 1.0 if len(wh.placed) == self.n else 0.0

    def describe(self) -> str:
        return f"总件数={self.n}"


@dataclass
class TierCount(Observation):
    """某品质的精确件数（紫品计数 / 金品计数仪器）。"""

    quality: str
    n: int

    def weight(self, wh: Warehouse) -> float:
        return 1.0 if wh.count_of(self.quality) == self.n else 0.0

    def describe(self) -> str:
        return f"{self.quality}件数={self.n}"


@dataclass
class TierSetCount(Observation):
    """一组品质的**合计**件数（达芙蒂尔：紫+金+红的总件数，不分档）。"""

    qualities: tuple[str, ...]
    n: int

    def weight(self, wh: Warehouse) -> float:
        return 1.0 if sum(wh.count_of(q) for q in self.qualities) == self.n else 0.0

    def describe(self) -> str:
        return f"{'+'.join(self.qualities)}合计={self.n}"


@dataclass
class TotalCells(Observation):
    """本局藏品总占格数（拍卖师/金品占格仪器）。"""

    n: int

    def weight(self, wh: Warehouse) -> float:
        return 1.0 if wh.total_cells == self.n else 0.0

    def describe(self) -> str:
        return f"总占格数={self.n}"


@dataclass
class TierCells(Observation):
    """某品质藏品的总占格数（金品占格仪器）。"""

    quality: str
    n: int

    def weight(self, wh: Warehouse) -> float:
        s = sum(p.item.cells for p in wh.placed if p.item.quality == self.quality)
        return 1.0 if s == self.n else 0.0

    def describe(self) -> str:
        return f"{self.quality}总格数={self.n}"


@dataclass
class TierAvgValue(Observation):
    """某品质藏品的平均价值（金色均价仪器；舍去小数的整数）。"""

    quality: str
    target: int

    def weight(self, wh: Warehouse) -> float:
        vals = [p.item.value for p in wh.placed if p.item.quality == self.quality]
        if not vals:
            return 0.0
        return 1.0 if sum(vals) // len(vals) == self.target else 0.0

    def describe(self) -> str:
        return f"{self.quality}均价={self.target}"


@dataclass
class QualityCell(Observation):
    """品质揭示——该藏品此前轮廓未知：在其占位区域内随机一格显示品质色。"""

    y: int
    x: int
    quality: str

    def weight(self, wh: Warehouse) -> float:
        return 1.0 if any(
            p.covers(self.y, self.x) and p.item.quality == self.quality
            for p in wh.placed
        ) else 0.0

    def describe(self) -> str:
        return f"({self.y},{self.x})处出现{self.quality}彩格"


@dataclass
class OutlineItem(Observation):
    """轮廓揭示：某藏品以确定形状出现在确定位置（品质可选）。结构类观测。"""

    y: int
    x: int
    rows: int
    cols: int
    quality: str | None = None

    def weight(self, wh: Warehouse) -> float:
        for p in wh.placed:
            if (p.y, p.x, p.rows, p.cols) == (self.y, self.x, self.rows, self.cols):
                if self.quality is None or p.item.quality == self.quality:
                    return 1.0
        return 0.0

    def describe(self) -> str:
        q = f"{self.quality}" if self.quality else "品质未知"
        return f"({self.y},{self.x}) {self.rows}*{self.cols} 轮廓({q})"


@dataclass
class ItemIdentity(Observation):
    """身份揭示（小吱 R3 / 鉴定类仪器）：某件藏品被完整揭示。结构类观测。"""

    name: str
    y: int | None = None
    x: int | None = None
    rows: int | None = None
    cols: int | None = None

    def weight(self, wh: Warehouse) -> float:
        for p in wh.placed:
            if p.item.name != self.name:
                continue
            if self.y is None:
                return 1.0
            if (p.y, p.x, p.rows, p.cols) == (self.y, self.x, self.rows, self.cols):
                return 1.0
        return 0.0

    def describe(self) -> str:
        pos = "" if self.y is None else f"@({self.y},{self.x})"
        return f"身份揭示: {self.name}{pos}"


@dataclass
class ValueSum(Observation):
    """某品质全部藏品的价值总额（金色总额仪器）。

    注意：精确数值等式的条件采样需要 DP（M1），当前暴力校验在件数多时
    粒子存活率极低，正式使用前不要接入强依赖。
    """

    quality: str
    target: int

    def weight(self, wh: Warehouse) -> float:
        s = sum(p.item.value for p in wh.placed if p.item.quality == self.quality)
        return 1.0 if s == self.target else 0.0

    def describe(self) -> str:
        return f"{self.quality}总额={self.target}"


@dataclass
class CellsAvgValue(Observation):
    """某格数全部藏品的平均价值（2格均价 / 9格均价仪器，舍去小数的整数）。"""

    cells: int
    target: int

    def weight(self, wh: Warehouse) -> float:
        vals = [p.item.value for p in wh.placed if p.item.cells == self.cells]
        if not vals:
            return 0.0
        return 1.0 if sum(vals) // len(vals) == self.target else 0.0

    def describe(self) -> str:
        return f"{self.cells}格均价={self.target}"


# ---- 序列化（记录/重放用；眼睛与手只经 schema 交互，不感知本模块） ----

_OBS_TYPES: dict[str, type] = {
    cls.__name__: cls
    for cls in (TotalCount, TierCount, TierSetCount, TotalCells, TierCells, TierAvgValue,
                QualityCell, OutlineItem, ItemIdentity, ValueSum, CellsAvgValue)
}


def obs_to_dict(obs: Observation) -> dict:
    d = asdict(obs)
    d["type"] = type(obs).__name__
    if isinstance(obs, TierSetCount):
        d["qualities"] = list(d["qualities"])
    return d


def obs_from_dict(d: dict) -> Observation:
    d = dict(d)
    cls = _OBS_TYPES[d.pop("type")]
    if cls is TierSetCount:
        d["qualities"] = tuple(d["qualities"])
    return cls(**d)
