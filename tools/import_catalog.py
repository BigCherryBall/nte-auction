#!/usr/bin/env python3
"""图鉴入库：src/nte_auction/resources/database/藏品大全.txt → catalog.sqlite，并打印校验统计。

catalog.sqlite 是全项目共用的静态数据库（后续对局日志/观测记录也进这个库）。
"""

import sqlite3
from collections import defaultdict

from nte_auction.auction import config
from nte_auction.auction.catalog import Catalog

SCHEMA = """
DROP TABLE IF EXISTS items;
CREATE TABLE items (
    name     TEXT PRIMARY KEY,
    value    INTEGER NOT NULL,
    quality  TEXT NOT NULL,
    category TEXT NOT NULL,
    shape    TEXT,            -- 如 '4*4'；NULL = 待补全
    rows     INTEGER,
    cols     INTEGER,
    cells    INTEGER NOT NULL
);
"""


def write_db(cat: Catalog) -> None:
    conn = sqlite3.connect(config.CATALOG_DB)
    conn.executescript(SCHEMA)
    conn.executemany(
        "INSERT INTO items VALUES (?,?,?,?,?,?,?,?)",
        [
            (
                it.name, it.value, it.quality, it.category,
                None if it.shape is None else f"{it.shape[0]}*{it.shape[1]}",
                it.rows or None, it.cols or None, it.cells,
            )
            for it in cat.items
        ],
    )
    conn.commit()
    conn.close()


def print_stats(cat: Catalog) -> None:
    print(f"\n[品质分布] 共 {len(cat.items)} 件")
    for q in config.QUALITIES:
        its = cat.by_quality.get(q, [])
        if not its:
            continue
        total = sum(i.value for i in its)
        print(f"  {q}: {len(its):>3} 件  合计 {total:>12,}  最高 {max(i.value for i in its):>10,}")

    miss = cat.missing_shape()
    print(f"\n[形状] 已录入 {len(cat.items) - len(miss)} 件，待补全 {len(miss)} 件（补全前不参与落位）")

    by_qs: dict[tuple, list] = defaultdict(list)
    by_qst: dict[tuple, list] = defaultdict(list)
    for it in cat.items:
        if it.shape:
            key = f"{it.shape[0]}*{it.shape[1]}"
            by_qs[(it.quality, key)].append(it)
            by_qst[(it.quality, key, it.category)].append(it)
    uniq = sum(1 for v in by_qs.values() if len(v) == 1)
    amb = {k: v for k, v in by_qst.items() if len(v) > 1}
    print(f"[锚定] (品质,形状) 组合 {len(by_qs)} 个，其中 {uniq} 个可唯一定位")
    print(f"       即便 (品质,形状,类型) 全知，仍有 {len(amb)} 组无法区分（涉及 {sum(len(v) for v in amb.values())} 件）")

    top = sorted(cat.items, key=lambda i: -i.value)[:5]
    print("[最贵 Top5] " + "  ".join(f"{i.name}({i.value:,})" for i in top))


def main() -> None:
    cat = Catalog.load()
    write_db(cat)
    print(f"已写入 {config.CATALOG_DB}")
    print_stats(cat)


if __name__ == "__main__":
    main()
