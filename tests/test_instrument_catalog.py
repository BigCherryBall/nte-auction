"""仪器目录 JSON 与由它生成的领域枚举：官方清单、费用、顺序与版本一致性。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from nte_auction.common.instrument_catalog import (
    INSTRUMENT_CATALOG_RESOURCE_PATH,
    SUPPORTED_SCHEMA_VERSION,
    load_instrument_catalog,
    parse_instrument_catalog_text,
)
from nte_auction.common.resources import resources_root
from nte_auction.domain.enums import (
    INSTRUMENT_CATALOG_VERSION,
    INSTRUMENT_COSTS,
    InstrumentGroup,
    InstrumentId,
)


EXPECTED_GROUPS: tuple[tuple[str, str, int, tuple[str, ...]], ...] = (
    (
        "GENERAL_BASIC",
        "初级泛用仪器组",
        2_000,
        ("微型品鉴仪器", "微型尺寸仪器", "微型鉴定仪器"),
    ),
    (
        "GENERAL_ADVANCED",
        "高级泛用仪器组",
        50_000,
        (
            "大型品鉴仪器",
            "大型尺寸仪器",
            "大型鉴定仪器",
            "金品估值仪器",
            "金品占格仪器",
            "二格均价仪器",
        ),
    ),
    (
        "APPRAISAL_ADVANCED",
        "高级品鉴仪器组",
        50_000,
        (
            "大型品鉴仪器",
            "大型尺寸仪器",
            "大型鉴定仪器",
            "紫品计数仪器",
            "金品均价仪器",
            "特殊品鉴仪器",
        ),
    ),
    (
        "SUPER_APPRAISAL",
        "超级品鉴仪器组",
        100_000,
        (
            "特殊鉴定仪器",
            "超级品鉴仪器",
            "超级尺寸仪器",
            "超级鉴定仪器",
            "金品计数仪器",
        ),
    ),
    (
        "SUPER_VALUATION",
        "超级估值仪器组",
        150_000,
        (
            "特殊估值仪器",
            "超级品鉴仪器",
            "超级尺寸仪器",
            "超级鉴定仪器",
            "金品计数仪器",
        ),
    ),
    (
        "SUPREME",
        "至尊仪器组",
        200_000,
        (
            "至尊鉴定仪器",
            "超级品鉴仪器",
            "超级尺寸仪器",
            "超级鉴定仪器",
            "九格均价仪器",
        ),
    ),
)

EXPECTED_COSTS: dict[str, int] = {
    "微型品鉴仪器": 500,
    "微型尺寸仪器": 1_000,
    "微型鉴定仪器": 500,
    "大型品鉴仪器": 5_000,
    "大型尺寸仪器": 5_000,
    "大型鉴定仪器": 5_000,
    "金品估值仪器": 5_000,
    "金品占格仪器": 5_000,
    "二格均价仪器": 25_000,
    "紫品计数仪器": 5_000,
    "金品均价仪器": 5_000,
    "特殊品鉴仪器": 25_000,
    "特殊鉴定仪器": 50_000,
    "超级品鉴仪器": 10_000,
    "超级尺寸仪器": 10_000,
    "超级鉴定仪器": 10_000,
    "金品计数仪器": 20_000,
    "特殊估值仪器": 100_000,
    "至尊鉴定仪器": 100_000,
    "九格均价仪器": 70_000,
}


class InstrumentCatalogJsonTests(unittest.TestCase):
    def test_catalog_resource_is_json_and_has_version(self) -> None:
        root: Path = Path(str(resources_root()))
        json_path: Path = root / INSTRUMENT_CATALOG_RESOURCE_PATH
        self.assertTrue(json_path.is_file(), json_path)
        self.assertEqual(json_path.suffix, ".json")
        self.assertFalse((root / "database" / "仪器.txt").exists())
        payload: dict[str, object] = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], SUPPORTED_SCHEMA_VERSION)
        self.assertEqual(INSTRUMENT_CATALOG_VERSION, payload["catalog_version"])
        catalog = load_instrument_catalog()
        self.assertEqual(catalog.catalog_version, INSTRUMENT_CATALOG_VERSION)
        self.assertEqual(catalog.schema_version, SUPPORTED_SCHEMA_VERSION)
        self.assertIn("2026-12-20", catalog.updated_at)

    def test_exactly_six_groups_twenty_instruments_with_official_order_and_costs(self) -> None:
        catalog = load_instrument_catalog()
        self.assertEqual(len(catalog.instruments), 20)
        self.assertEqual(len(catalog.groups), 6)
        self.assertEqual(
            {
                spec.name: spec.cost for spec in catalog.instruments
            },
            EXPECTED_COSTS,
        )
        for spec, expected in zip(catalog.groups, EXPECTED_GROUPS, strict=True):
            group_id, group_name, total, names = expected
            with self.subTest(group=group_name):
                self.assertEqual(spec.id, group_id)
                self.assertEqual(spec.name, group_name)
                self.assertEqual(spec.full_use_cost, total)
                self.assertEqual(
                    tuple(catalog.instrument(item).name for item in spec.instruments),
                    names,
                )

    def test_enum_members_are_generated_from_json_in_order(self) -> None:
        self.assertEqual(
            tuple((g.name, g.value, g.full_use_cost) for g in InstrumentGroup),
            tuple((item[0], item[1], item[2]) for item in EXPECTED_GROUPS),
        )
        self.assertEqual(len(list(InstrumentId)), 20)
        for group, (_, _, total, names) in zip(
            InstrumentGroup, EXPECTED_GROUPS, strict=True
        ):
            with self.subTest(group=group.value):
                self.assertEqual(
                    tuple(item.value for item in group.instruments), names
                )
                self.assertEqual(
                    sum(INSTRUMENT_COSTS[item] for item in group.instruments), total
                )
                self.assertEqual(group.full_use_cost, total)
        self.assertEqual(
            {item.value: INSTRUMENT_COSTS[item] for item in InstrumentId},
            EXPECTED_COSTS,
        )
        self.assertEqual(InstrumentId.GOLD_TOTAL.value, "金品估值仪器")
        self.assertEqual(InstrumentId.TWO_CELL_AVERAGE.value, "二格均价仪器")
        self.assertEqual(InstrumentId.GOLD_AVERAGE.value, "金品均价仪器")
        self.assertEqual(InstrumentId.NINE_CELL_AVERAGE.value, "九格均价仪器")
        self.assertEqual(InstrumentId.SPECIAL_VALUATION.cost, 100_000)
        self.assertEqual(InstrumentId.MICRO_SIZE.cost, 1_000)
        self.assertEqual(
            InstrumentId.GOLD_TOTAL.information, "显示所有金色品质藏品的总价值"
        )
        self.assertEqual(InstrumentId.TWO_CELL_AVERAGE.target, "二格藏品")

    def test_old_groups_and_old_names_are_not_recorded(self) -> None:
        names = {group.value for group in InstrumentGroup}
        self.assertEqual(names, {item[1] for item in EXPECTED_GROUPS})
        for old in (
            "中级泛用仪器组",
            "中级价值仪器组",
            "中级数量仪器组",
            "初级数据仪器组",
        ):
            self.assertNotIn(old, names)
        instrument_names = {item.value for item in InstrumentId}
        for old in ("金色总额", "金色均价", "2格均价", "9格均价", "微型品鉴仪"):
            self.assertNotIn(old, instrument_names)

    def test_parse_rejects_missing_unknown_or_mismatched_costs(self) -> None:
        path: Path = Path(str(resources_root())) / INSTRUMENT_CATALOG_RESOURCE_PATH
        base: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))

        def mutate(change) -> str:  # type: ignore[no-untyped-def]
            payload = json.loads(json.dumps(base))
            change(payload)
            return json.dumps(payload, ensure_ascii=False)

        bad_cases: list[tuple[str, object]] = [
            (
                "总费用不一致",
                lambda p: p["groups"][0].__setitem__("full_use_cost", 1_999),
            ),
            (
                "引用未知仪器",
                lambda p: p["groups"][0]["instruments"].append("NO_SUCH"),
            ),
            (
                "组内重复仪器",
                lambda p: p["groups"][0]["instruments"].append("MICRO_APPRAISAL"),
            ),
            (
                "未归属仪器",
                lambda p: p["instruments"].append(
                    {
                        "id": "ORPHAN",
                        "name": "未归属仪器",
                        "cost": 1,
                        "information": "无",
                    }
                ),
            ),
            (
                "版本不受支持",
                lambda p: p.__setitem__("schema_version", 99),
            ),
            (
                "费用非法",
                lambda p: p["instruments"][0].__setitem__("cost", True),
            ),
        ]
        for label, change in bad_cases:
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    parse_instrument_catalog_text(mutate(change))


if __name__ == "__main__":
    unittest.main()
