"""仪器目录 JSON 的加载与校验（唯一官方数据源：``resources/database/instruments.json``）。

为什么用 JSON：

- 仪器组、仪器、费用、说明与总费用都在一个带版本号的文件里；游戏更新时只改
  JSON，不用改枚举代码或解析自由文本。
- 领域枚举在导入时由本模块的目录生成（见 ``domain.enums``），UI 下拉、策略
  校验、仪器识别映射与资源文案使用同一份数据，避免多处手写清单漂移。

边界：本模块只做文本 → 不可变规格/严格校验，不读截图、不调用 OCR、不输入。
任何字段缺失、重复、组引用未知仪器、总费用不等于明细合计都会抛 ``ValueError``，
让错误在启动时立即暴露，而不是运行到一半才发现清单不一致。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache

from .resources import read_resource_text

INSTRUMENT_CATALOG_RESOURCE_PATH: str = "database/instruments.json"
SUPPORTED_SCHEMA_VERSION: int = 1
_ID_RE: re.Pattern[str] = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _ensure_nonempty_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空字符串：{value!r}")
    return value.strip()


def _ensure_uint(name: str, value: object, *, minimum: int = 0) -> int:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < minimum
    ):
        raise ValueError(f"{name} 必须是 >= {minimum} 的整数：{value!r}")
    return value


@dataclass(frozen=True, slots=True)
class InstrumentSpec:
    """一种仪器的官方规格（JSON ``instruments[]``）。"""

    id: str
    name: str
    cost: int
    target: str
    information: str

    def __post_init__(self) -> None:
        _ensure_nonempty_str("instrument.id", self.id)
        _ensure_nonempty_str("instrument.name", self.name)
        _ensure_uint("instrument.cost", self.cost, minimum=1)
        if not isinstance(self.target, str):
            raise ValueError(f"instrument.target 必须是 str：{self.target!r}")
        _ensure_nonempty_str("instrument.information", self.information)


@dataclass(frozen=True, slots=True)
class InstrumentGroupSpec:
    """一个仪器组的官方规格（JSON ``groups[]``，仪器顺序即组内顺序）。"""

    id: str
    name: str
    full_use_cost: int
    instruments: tuple[str, ...]

    def __post_init__(self) -> None:
        _ensure_nonempty_str("group.id", self.id)
        _ensure_nonempty_str("group.name", self.name)
        _ensure_uint("group.full_use_cost", self.full_use_cost, minimum=1)
        if not isinstance(self.instruments, tuple) or not self.instruments:
            raise ValueError("group.instruments 必须是非空 tuple")
        if len(set(self.instruments)) != len(self.instruments):
            raise ValueError(f"{self.name} 内仪器重复：{self.instruments!r}")
        for instrument_id in self.instruments:
            _ensure_nonempty_str("group.instruments 元素", instrument_id)


@dataclass(frozen=True, slots=True)
class InstrumentCatalog:
    """已通过严格校验的仪器目录；版本号用于追踪游戏清单更新。"""

    schema_version: int
    catalog_version: str
    updated_at: str
    source: str
    rules: tuple[str, ...]
    instruments: tuple[InstrumentSpec, ...]
    groups: tuple[InstrumentGroupSpec, ...]

    def instrument(self, instrument_id: str) -> InstrumentSpec:
        for spec in self.instruments:
            if spec.id == instrument_id:
                return spec
        raise KeyError(f"未录入的仪器 id：{instrument_id!r}")

    def group(self, group_id: str) -> InstrumentGroupSpec:
        for spec in self.groups:
            if spec.id == group_id:
                return spec
        raise KeyError(f"未录入的仪器组 id：{group_id!r}")


def parse_instrument_catalog_text(text: str) -> InstrumentCatalog:
    """解析并严格校验 JSON 文本；独立函数便于离线/未来迁移测试。"""
    try:
        payload: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"仪器目录 JSON 语法错误：{exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("仪器目录根节点必须是 JSON 对象")
    schema_version: int = _ensure_uint(
        "schema_version", payload.get("schema_version"), minimum=1
    )
    if schema_version != SUPPORTED_SCHEMA_VERSION:
        raise ValueError(
            f"仪器目录 schema_version={schema_version} 不受支持"
            f"（当前 {SUPPORTED_SCHEMA_VERSION}）"
        )
    catalog_version: str = _ensure_nonempty_str(
        "catalog_version", payload.get("catalog_version")
    )
    updated_at: str = _ensure_nonempty_str("updated_at", payload.get("updated_at"))
    source: str = _ensure_nonempty_str("source", payload.get("source"))

    raw_rules: object = payload.get("rules", [])
    if not isinstance(raw_rules, list):
        raise ValueError("rules 必须是字符串数组")
    rules: tuple[str, ...] = tuple(
        _ensure_nonempty_str(f"rules[{index}]", rule)
        for index, rule in enumerate(raw_rules)
    )

    raw_instruments: object = payload.get("instruments")
    if not isinstance(raw_instruments, list) or not raw_instruments:
        raise ValueError("instruments 必须是非空数组")
    instruments: list[InstrumentSpec] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for index, raw_item in enumerate(raw_instruments):
        if not isinstance(raw_item, dict):
            raise ValueError(f"instruments[{index}] 必须是 JSON 对象")
        instrument_id: str = _ensure_nonempty_str(
            f"instruments[{index}].id", raw_item.get("id")
        )
        if _ID_RE.fullmatch(instrument_id) is None:
            raise ValueError(
                f"instruments[{index}].id 只能是大写字母/数字/下划线：{instrument_id!r}"
            )
        if instrument_id in seen_ids:
            raise ValueError(f"仪器 id 重复：{instrument_id!r}")
        name: str = _ensure_nonempty_str(
            f"instruments[{index}].name", raw_item.get("name")
        )
        if name in seen_names:
            raise ValueError(f"仪器名称重复：{name!r}")
        cost: int = _ensure_uint(
            f"instruments[{index}].cost", raw_item.get("cost"), minimum=1
        )
        raw_target: object = raw_item.get("target", "")
        if not isinstance(raw_target, str):
            raise ValueError(f"instruments[{index}].target 必须是字符串")
        information: str = _ensure_nonempty_str(
            f"instruments[{index}].information", raw_item.get("information")
        )
        seen_ids.add(instrument_id)
        seen_names.add(name)
        instruments.append(
            InstrumentSpec(
                id=instrument_id,
                name=name,
                cost=cost,
                target=raw_target.strip(),
                information=information,
            )
        )
    costs_by_id: dict[str, int] = {
        spec.id: spec.cost for spec in instruments
    }

    raw_groups: object = payload.get("groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        raise ValueError("groups 必须是非空数组")
    groups: list[InstrumentGroupSpec] = []
    seen_group_ids: set[str] = set()
    seen_group_names: set[str] = set()
    used_ids: set[str] = set()
    for index, raw_item in enumerate(raw_groups):
        if not isinstance(raw_item, dict):
            raise ValueError(f"groups[{index}] 必须是 JSON 对象")
        group_id: str = _ensure_nonempty_str(
            f"groups[{index}].id", raw_item.get("id")
        )
        if _ID_RE.fullmatch(group_id) is None:
            raise ValueError(
                f"groups[{index}].id 只能是大写字母/数字/下划线：{group_id!r}"
            )
        if group_id in seen_group_ids:
            raise ValueError(f"仪器组 id 重复：{group_id!r}")
        name = _ensure_nonempty_str(
            f"groups[{index}].name", raw_item.get("name")
        )
        if name in seen_group_names:
            raise ValueError(f"仪器组名称重复：{name!r}")
        raw_members: object = raw_item.get("instruments")
        if not isinstance(raw_members, list) or not raw_members:
            raise ValueError(f"groups[{index}].instruments 必须是非空数组")
        member_ids: list[str] = []
        for member_index, raw_member in enumerate(raw_members):
            member_id = _ensure_nonempty_str(
                f"groups[{index}].instruments[{member_index}]", raw_member
            )
            if member_id not in costs_by_id:
                raise ValueError(
                    f"仪器组 {name!r} 引用了未录入的仪器 id：{member_id!r}"
                )
            member_ids.append(member_id)
            used_ids.add(member_id)
        if len(set(member_ids)) != len(member_ids):
            raise ValueError(f"仪器组 {name!r} 内仪器重复：{member_ids!r}")
        full_use_cost: int = _ensure_uint(
            f"groups[{index}].full_use_cost",
            raw_item.get("full_use_cost"),
            minimum=1,
        )
        expected_total: int = sum(costs_by_id[item] for item in member_ids)
        if full_use_cost != expected_total:
            raise ValueError(
                f"仪器组 {name!r} 的 full_use_cost={full_use_cost} 与明细合计 "
                f"{expected_total} 不一致"
            )
        seen_group_ids.add(group_id)
        seen_group_names.add(name)
        groups.append(
            InstrumentGroupSpec(
                id=group_id,
                name=name,
                full_use_cost=full_use_cost,
                instruments=tuple(member_ids),
            )
        )
    unused: list[str] = [
        spec.name for spec in instruments if spec.id not in used_ids
    ]
    if unused:
        raise ValueError(
            "以下仪器录入了但未属于任何受支持仪器组：" + "、".join(unused)
        )

    return InstrumentCatalog(
        schema_version=schema_version,
        catalog_version=catalog_version,
        updated_at=updated_at,
        source=source,
        rules=rules,
        instruments=tuple(instruments),
        groups=tuple(groups),
    )


@lru_cache(maxsize=1)
def load_instrument_catalog() -> InstrumentCatalog:
    """读取包内 JSON 并返回缓存目录；导入/启动阶段调用，失败即抛错。"""
    text: str = read_resource_text(INSTRUMENT_CATALOG_RESOURCE_PATH)
    return parse_instrument_catalog_text(text)


def instrument_catalog_resource_files() -> tuple[str, ...]:
    """供打包/自检核对：仪器目录只依赖这一个 JSON（不再使用 .txt）。"""
    return (INSTRUMENT_CATALOG_RESOURCE_PATH,)


__all__: list[str] = [
    "INSTRUMENT_CATALOG_RESOURCE_PATH",
    "SUPPORTED_SCHEMA_VERSION",
    "InstrumentCatalog",
    "InstrumentGroupSpec",
    "InstrumentSpec",
    "instrument_catalog_resource_files",
    "load_instrument_catalog",
    "parse_instrument_catalog_text",
]
