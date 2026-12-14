"""数据层：对局记录、落盘、复盘（遗憾分析）与先验校准辅助。

存储形态：每局一个 JSON 文件（data/records/<match_id>.json），包含
开局 / 每轮情报与建议 / 实际出价 / 公示 / 结算真值——"一局"是数据的原子单位。
周期性重拟合（先验参数、对手族参数、后验校准）以这些记录为燃料（见
docs/model-design.md §6.5：单局不学习，回填真值 + 复盘 + 累积）。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .rules import winning_cost


@dataclass
class RoundRecord:
    round: int
    system_estimate: int | None = None
    intel_public: list = field(default_factory=list)
    intel_private: list = field(default_factory=list)
    recommendation: dict | None = None
    my_bid: int | None = None
    followed: bool | None = None
    reveal: dict | None = None


@dataclass
class MatchRecord:
    match_id: str
    seed: int
    model_version: str
    setup: dict
    rounds: list[RoundRecord] = field(default_factory=list)
    settlement: dict | None = None
    pnl: int | None = None
    my_price: int | None = None
    winner_seat: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class RecordStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, record: MatchRecord) -> Path:
        path = self.root / f"{record.match_id}.json"
        path.write_text(
            json.dumps(record.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return path

    def load_all(self) -> list[dict]:
        return [
            json.loads(f.read_text(encoding="utf-8"))
            for f in sorted(self.root.glob("*.json"))
        ]


def regret_analysis(record: dict) -> dict:
    """事后复盘：逐轮"若要直接拿下需要付多少"，以及本局事后最优与遗憾。"""
    st = record.get("settlement") or {}
    V = st.get("true_value")
    if V is None:
        return {"ok": False, "reason": "无结算真值"}
    my_seat = record["setup"]["my_seat"]
    lines = []
    best = None
    for rr in record.get("rounds", []):
        bids = (rr.get("reveal") or {}).get("bids")
        if not bids:
            continue
        x = winning_cost({int(k): v for k, v in bids.items()}, rr["round"], exclude_seat=my_seat)
        line = {"round": rr["round"], "cost": x, "profit_if_taken": V - x, "my_bid": rr.get("my_bid")}
        lines.append(line)
        if V - x > 0 and (best is None or V - x > best["profit_if_taken"]):
            best = line
    actual = record.get("pnl") or 0
    optimal = best["profit_if_taken"] if best else 0
    return {
        "ok": True, "actual_pnl": actual, "best_round": best,
        "optimal_profit": optimal, "regret": optimal - actual, "rounds": lines,
    }


def spawn_calibration(records: list[dict]) -> dict:
    """先验校准辅助：从结算真值统计 N 分布与每件藏品频率（供 SpawnModel 拟合）。"""
    n_hist: dict[int, int] = {}
    freq: dict[str, int] = {}
    matches = 0
    for rec in records:
        items = (rec.get("settlement") or {}).get("true_items")
        if not items:
            continue
        matches += 1
        n_hist[len(items)] = n_hist.get(len(items), 0) + 1
        for it in items:
            freq[it["name"]] = freq.get(it["name"], 0) + 1
    return {"matches": matches, "n_hist": n_hist, "item_freq": freq}
