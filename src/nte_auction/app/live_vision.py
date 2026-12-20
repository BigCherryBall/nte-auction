"""P7 实机读屏的纯合并逻辑（不读图、不输入、不依赖 Qt）。

当前版本仪器组弹层一次最多显示 5 行；6 件仪器组必须滚动后读取第二帧。
P4 的 ``read_instrument_panel_hud`` 单帧仍保持严格 ``complete`` 语义：单帧
行数不足时 ``complete=False``、``available=()``。本模块把同一弹层在“顶部”
与“底部”两帧读到的行合并：

- 顶部帧必须是目标组的前缀，底部帧必须是有序连续子序列；
- 两帧重叠行必须存在且 ``used`` 状态一致；
- 最终必须覆盖目标组的全部仪器，否则拒绝（绝不把被遮住的隐藏行猜成可用）；
- 仅当以上全部成立且组无歧义时返回一个 ``complete=True`` 的面板观测，供
  ``setup_observation_from_read`` 使用。
"""

from __future__ import annotations

from collections.abc import Sequence

from nte_auction.domain.enums import InstrumentGroup, InstrumentId
from nte_auction.perception.observations import (
    InstrumentPanelObservation,
    InstrumentPanelRow,
)


class PanelMergeError(ValueError):
    """多帧仪器面板合并失败；消息为可直接写日志的中文原因。"""


def merge_instrument_panel_observations(
    observations: Sequence[InstrumentPanelObservation],
    expected_group: InstrumentGroup,
) -> InstrumentPanelObservation:
    """合并同一仪器组弹层的顶部/底部读数，返回完整面板观测或抛错。

    要求按读取顺序传入（第一帧为顶部）。每帧的 ``rows`` 必须有映射；
    为保守起见，每帧的仪器索引必须严格递增且连续（只允许滚动造成的前缀/
    后缀裁切，不允许中间漏行或乱序）。
    """
    if not isinstance(expected_group, InstrumentGroup):
        raise PanelMergeError("expected_group 必须是 InstrumentGroup")
    frames: tuple[InstrumentPanelObservation, ...] = tuple(observations)
    if not frames:
        raise PanelMergeError("没有可合并的仪器面板读数")
    expected: tuple[InstrumentId, ...] = expected_group.instruments
    id_to_index: dict[InstrumentId, int] = {
        instrument: index for index, instrument in enumerate(expected)
    }

    merged: dict[int, InstrumentPanelRow] = {}
    slices: list[tuple[int, int]] = []
    for frame_index, observation in enumerate(frames):
        if not isinstance(observation, InstrumentPanelObservation):
            raise PanelMergeError(f"第 {frame_index + 1} 帧不是 InstrumentPanelObservation")
        if observation.group is not None and observation.group is not expected_group:
            raise PanelMergeError(
                f"第 {frame_index + 1} 帧确认的仪器组是 {observation.group.value}，"
                f"与目标 {expected_group.value} 不一致"
            )
        indices: list[int] = []
        for row in observation.rows:
            if row.instrument_id is None:
                raise PanelMergeError(
                    f"第 {frame_index + 1} 帧存在无法映射的仪器行：{row.text!r}"
                )
            if row.instrument_id not in id_to_index:
                raise PanelMergeError(
                    f"第 {frame_index + 1} 帧仪器 {row.instrument_id.value!r} "
                    f"不属于 {expected_group.value}"
                )
            indices.append(id_to_index[row.instrument_id])
        if not indices:
            raise PanelMergeError(f"第 {frame_index + 1} 帧没有读到任何仪器行")
        if any(right != left + 1 for left, right in zip(indices, indices[1:])):
            raise PanelMergeError(
                f"第 {frame_index + 1} 帧仪器行不是连续递增顺序：{indices}"
            )
        slices.append((indices[0], indices[-1]))
        for index, row in zip(indices, observation.rows):
            previous: InstrumentPanelRow | None = merged.get(index)
            if previous is None:
                merged[index] = row
                continue
            if previous.used != row.used:
                raise PanelMergeError(
                    f"重叠行 {expected[index].value} 的「已使用」状态在两帧中矛盾："
                    f"{previous.used} != {row.used}"
                )
            # 保留第一次读数；文本可能因 OCR 轻微差异，但身份与状态已逐一核对。

    if slices[0][0] != 0:
        raise PanelMergeError(
            f"第一帧不是目标组顶部（从组内第 {slices[0][0] + 1} 件开始），"
            "不能证明顶部行已读到"
        )
    for previous, current in zip(slices, slices[1:]):
        if current[0] > previous[1] + 1:
            raise PanelMergeError(
                f"底部帧与上一帧之间缺少组内行：上一帧到 {previous[1] + 1}，"
                f"下一帧从 {current[0] + 1} 开始"
            )
    if slices[-1][1] != len(expected) - 1:
        raise PanelMergeError(
            f"最后一帧只读到组内第 {slices[-1][1] + 1}/{len(expected)} 件，"
            "底部仍有未读行"
        )
    missing: tuple[int, ...] = tuple(
        index for index in range(len(expected)) if index not in merged
    )
    if missing:
        raise PanelMergeError(
            "合并后仍缺少仪器行："
            + "、".join(expected[index].value for index in missing)
        )

    ordered_rows: tuple[InstrumentPanelRow, ...] = tuple(
        merged[index] for index in range(len(expected))
    )
    available: tuple[InstrumentId, ...] = tuple(
        row.instrument_id
        for row in ordered_rows
        if row.instrument_id is not None and not row.used
    )
    return InstrumentPanelObservation(
        group=expected_group,
        rows=ordered_rows,
        available_instrument_ids=available,
        complete=True,
        can_refill=any(frame.can_refill for frame in frames),
        issues=(),
        group_text=expected_group.value,
    )


__all__: list[str] = [
    "PanelMergeError",
    "merge_instrument_panel_observations",
]
