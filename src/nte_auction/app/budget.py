"""界面“特别关注藏品预算”六项的显式清单与图鉴名称解析。

这六项是产品自定义的关注清单，不是游戏规则里的“大红”六件（后者按价值
≥ 500 万定义，包含超级存储盘）。顺序与上限来自已确认的界面设计；名称以
图鉴的稳定 ``item_id`` 为准，不按 OCR 昵称绑定。
"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.catalog import JsonCatalog

# (item_id, 界面上限)；顺序就是界面展示顺序。
_SPECIAL_BUDGET_SPECS: tuple[tuple[int, int], ...] = (
    (4, 30_000_000),  # 碧波天垂
    (7, 3_000_000),  # 「永恒之心」
    (1, 10_000_000),  # 金锦鲤雕像
    (2, 10_000_000),  # Pendragon模型
    (3, 10_000_000),  # 夜光杯
    (5, 10_000_000),  # 翠刃
)


@dataclass(frozen=True, slots=True)
class SpecialBudgetItem:
    """一个“特别关注藏品预算”表单项：稳定 item_id、正式名称与允许范围。"""

    item_id: int
    name: str
    maximum: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.item_id, int)
            or isinstance(self.item_id, bool)
            or self.item_id <= 0
        ):
            raise ValueError(f"非法特别关注藏品 item_id：{self.item_id!r}")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("特别关注藏品名称不能为空")
        if (
            not isinstance(self.maximum, int)
            or isinstance(self.maximum, bool)
            or self.maximum <= 0
        ):
            raise ValueError(f"非法特别关注藏品预算上限：{self.maximum!r}")

    @property
    def label(self) -> str:
        """界面标签（显示图鉴正式名称与稳定编号，方便核对）。"""
        return f"{self.name}（#{self.item_id}）"


def special_budget_items(catalog: JsonCatalog) -> tuple[SpecialBudgetItem, ...]:
    """按已确认顺序构造六项预算项；图鉴缺少任一项时拒绝，绝不按猜测名称匹配。"""
    names: dict[int, str] = {item.item_id: item.name for item in catalog.items}
    items: list[SpecialBudgetItem] = []
    for item_id, maximum in _SPECIAL_BUDGET_SPECS:
        name: str | None = names.get(item_id)
        if name is None:
            raise ValueError(
                f"当前图鉴缺少特别关注藏品 item_id={item_id}，无法生成预算配置"
            )
        items.append(SpecialBudgetItem(item_id=item_id, name=name, maximum=maximum))
    return tuple(items)
