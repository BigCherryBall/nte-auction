"""单格均价模型的独立藏品权重表。

权重是动态校准数据，不写入图鉴对象池 ``CatalogItem``。
资源文件格式为 JSON 对象 ``{ "item_id": weight }``；
未列出的藏品使用默认权重 ``DEFAULT_ITEM_WEIGHT = 1.0``。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from pathlib import Path

from nte_auction.common.resources import read_resource_text

WEIGHTS_RESOURCE_PATH: str = "models/valuation/single_cell_average/weights.json"
DEFAULT_ITEM_WEIGHT: float = 1.0


class WeightError(ValueError):
    """权重数据加载/校验错误。"""


class WeightTable:
    """只读藏品权重表（按 item_id 查内存字典，缺失默认 1）。"""

    _weights: dict[int, float]

    def __init__(self, weights: Mapping[int, float]) -> None:
        validated: dict[int, float] = {}
        for item_id, weight in weights.items():
            if not isinstance(item_id, int) or isinstance(item_id, bool) or item_id <= 0:
                raise WeightError(f"非法权重 item_id：{item_id!r}")
            validated[item_id] = _validate_weight(weight, f"item_id={item_id}")
        self._weights = validated

    @classmethod
    def from_text(cls, text: str, source: str = "") -> WeightTable:
        """解析权重 JSON 文本；键必须为正整数字符串，值必须是正有限数。"""
        suffix: str = f"（{source}）" if source else ""
        try:
            raw: _RawWeightMap = json.loads(text)
        except json.JSONDecodeError as exc:
            raise WeightError(f"权重 JSON 解析失败{suffix}：{exc}") from exc
        if not isinstance(raw, dict):
            raise WeightError(f"权重根节点必须是对象{suffix}")
        weights: dict[int, float] = {}
        for key, raw_weight in raw.items():
            if not isinstance(key, str):
                raise WeightError(f"权重键必须是字符串{suffix}")
            try:
                item_id: int = int(key)
            except ValueError as exc:
                raise WeightError(f"非法权重键：{key!r}{suffix}") from exc
            if str(item_id) != key or item_id <= 0:
                raise WeightError(f"权重键必须是正整数字符串：{key!r}{suffix}")
            if isinstance(raw_weight, bool) or not isinstance(raw_weight, (int, float)):
                raise WeightError(f"权重值必须是数字：item_id={item_id}{suffix}")
            weight: float = float(raw_weight)
            if not math.isfinite(weight) or weight <= 0.0:
                raise WeightError(f"权重必须是正有限数：item_id={item_id}{suffix}")
            weights[item_id] = weight
        return cls(weights)

    @classmethod
    def load_default(cls) -> WeightTable:
        return cls.from_text(read_resource_text(WEIGHTS_RESOURCE_PATH), source=WEIGHTS_RESOURCE_PATH)

    @classmethod
    def from_path(cls, path: Path) -> WeightTable:
        try:
            text: str = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise WeightError(f"读取权重文件失败：{path}：{exc}") from exc
        return cls.from_text(text, source=str(path))

    def get(self, item_id: int) -> float:
        """返回 item_id 的权重；缺失返回默认权重 1。"""
        if not isinstance(item_id, int) or isinstance(item_id, bool) or item_id <= 0:
            raise WeightError(f"非法 item_id：{item_id!r}")
        return self._weights.get(item_id, DEFAULT_ITEM_WEIGHT)

    def __len__(self) -> int:
        return len(self._weights)

    def digest_sha256(self) -> str:
        """返回当前有效权重映射的规范 SHA-256（64 位小写十六进制）。

        算法（P6/P7 顶层 ``RunProvenance.weights_digest`` 按此复算同一值）：
        取 ``sorted(self._weights.items())``（按 ``item_id`` 升序的
        ``[item_id, weight]`` 对数组），用
        ``json.dumps(..., separators=(",", ":"), ensure_ascii=False)`` 编码为紧凑
        JSON 字符串，再对其 UTF-8 字节取 SHA-256 并输出小写 hexdigest。例如
        ``{10: 1.25, 3: 0.5, 1: 2.0}`` 的规范编码为
        ``[[1,2.0],[3,0.5],[10,1.25]]``。

        只编码权重表中显式存储的项（构造时已规范为有限正 ``float``）；未列出的
        ``item_id`` 按默认权重 1 使用、不进入摘要，``len(table)`` 同样是显式项数。
        摘要与插入顺序无关：内容相同则摘要相同，权重值或集合变化则摘要变化；
        不依赖文件路径/时间戳，不修改权重表状态。
        """
        canonical: str = json.dumps(
            sorted(self._weights.items()),
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


type _RawWeightMap = dict[str, float]


def _validate_weight(weight: float, label: str) -> float:
    if isinstance(weight, bool) or not isinstance(weight, (int, float)):
        raise WeightError(f"权重必须是数字：{label}")
    result: float = float(weight)
    if not math.isfinite(result) or result <= 0.0:
        raise WeightError(f"权重必须是正有限数：{label}")
    return result
