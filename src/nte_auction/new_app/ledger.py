"""新神经中枢自己的独立 JSON 安全动作账本。

从已验证的旧账本状态语义复制改写并放入 ``new_app``，**不复用旧文件/旧类/旧路径**：
写入顺序固定为 ``PLANNED → 手发送 → SENT/UNCERTAIN/FAILED → 眼睛确认 CONFIRMED``；
启动读到任何 ``PLANNED``/``SENT``/``UNCERTAIN`` 必须阻断自动运行，直到用户确认
已经离开旧活跃回合。账本只用于运行安全，不属于对局历史库。
"""

from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TypedDict, TypeVar

from nte_auction.domain.actions import (
    ActionLedgerEntry,
    ActiveGameMarker,
)
from nte_auction.domain.enums import (
    ActionKind,
    ActionLedgerStatus,
    InstrumentId,
)

_SCHEMA_VERSION: int = 1


class ActionLedgerError(RuntimeError):
    """新中枢账本读写失败或内容校验失败。"""


class _RawEntry(TypedDict):
    attempt_id: str
    run_id: str
    game_id: str
    round_no: int
    kind: str
    target: str
    status: str
    amount: int
    original_amount: int
    instrument_id: str | None
    sent_at: float
    updated_at: float
    detail: str | None


class _RawMarker(TypedDict):
    run_id: str
    game_id: str
    game_index: int
    round_no: int
    started_at: str


class _RawState(TypedDict):
    schema_version: int
    entries: list[_RawEntry]
    active_game: _RawMarker | None


class NewAppActionLedger:
    """单进程单实例使用的新中枢 JSON 动作账本（独立文件）。"""

    _path: Path
    _lock: threading.RLock

    def __init__(self, path: Path) -> None:
        if not isinstance(path, Path):
            raise ValueError("NewAppActionLedger.path 必须是 Path")
        self._path = path
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def pending_actions(self) -> tuple[ActionLedgerEntry, ...]:
        with self._lock:
            entries: list[ActionLedgerEntry] = self._load_entries()
        return tuple(entry for entry in entries if entry.status.is_pending)

    def entries_for_game(self, game_id: str) -> tuple[ActionLedgerEntry, ...]:
        with self._lock:
            entries: list[ActionLedgerEntry] = self._load_entries()
        return tuple(entry for entry in entries if entry.game_id == game_id)

    def plan(self, entry: ActionLedgerEntry) -> None:
        if not isinstance(entry, ActionLedgerEntry):
            raise ActionLedgerError("plan 需要 ActionLedgerEntry")
        with self._lock:
            entries: list[ActionLedgerEntry] = self._load_entries()
            for existing in entries:
                if existing.attempt_id == entry.attempt_id:
                    raise ActionLedgerError(
                        f"attempt_id 已存在，拒绝覆盖：{entry.attempt_id}"
                    )
                if (
                    existing.game_id == entry.game_id
                    and existing.round_no == entry.round_no
                    and existing.kind is entry.kind
                ):
                    raise ActionLedgerError(
                        "同一局同一回合同一类不可撤销动作已存在账本项："
                        f"{entry.game_id} R{entry.round_no} {entry.kind.value}"
                    )
            entries.append(entry)
            self._save(entries, self._load_marker())

    def mark_sent(self, attempt_id: str, sent_at: float) -> ActionLedgerEntry:
        if (
            not isinstance(sent_at, float)
            or not math.isfinite(sent_at)
            or sent_at < 0.0
        ):
            raise ActionLedgerError("sent_at 必须是非负有限 float")
        with self._lock:
            entries, index = self._find(attempt_id)
            current: ActionLedgerEntry = entries[index]
            if current.status is not ActionLedgerStatus.PLANNED:
                raise ActionLedgerError(
                    f"只有 PLANNED 可以标记 SENT，当前 {current.status.value}"
                )
            updated: ActionLedgerEntry = replace(
                current,
                status=ActionLedgerStatus.SENT,
                sent_at=sent_at,
                updated_at=sent_at,
            )
            entries[index] = updated
            self._save(entries, self._load_marker())
            return updated

    def mark_status(
        self,
        attempt_id: str,
        status: ActionLedgerStatus,
        detail: str | None = None,
    ) -> ActionLedgerEntry:
        if not isinstance(status, ActionLedgerStatus):
            raise ActionLedgerError("status 必须是 ActionLedgerStatus")
        if detail is not None and not isinstance(detail, str):
            raise ActionLedgerError("detail 必须是 str 或 None")
        with self._lock:
            entries, index = self._find(attempt_id)
            current: ActionLedgerEntry = entries[index]
            allowed: dict[ActionLedgerStatus, frozenset[ActionLedgerStatus]] = {
                ActionLedgerStatus.PLANNED: frozenset(
                    {
                        ActionLedgerStatus.FAILED,
                        ActionLedgerStatus.UNCERTAIN,
                        ActionLedgerStatus.CONFIRMED,
                        ActionLedgerStatus.RESOLVED_BY_USER,
                    }
                ),
                ActionLedgerStatus.SENT: frozenset(
                    {
                        ActionLedgerStatus.CONFIRMED,
                        ActionLedgerStatus.FAILED,
                        ActionLedgerStatus.UNCERTAIN,
                    }
                ),
                ActionLedgerStatus.UNCERTAIN: frozenset(
                    {
                        ActionLedgerStatus.CONFIRMED,
                        ActionLedgerStatus.FAILED,
                        ActionLedgerStatus.UNCERTAIN,
                        ActionLedgerStatus.RESOLVED_BY_USER,
                    }
                ),
                ActionLedgerStatus.CONFIRMED: frozenset(),
                ActionLedgerStatus.FAILED: frozenset(),
                ActionLedgerStatus.RESOLVED_BY_USER: frozenset(),
            }
            if status not in allowed[current.status]:
                raise ActionLedgerError(
                    f"非法账本状态转换：{current.status.value} → {status.value}"
                )
            updated: ActionLedgerEntry = replace(
                current,
                status=status,
                detail=detail,
            )
            entries[index] = updated
            self._save(entries, self._load_marker())
            return updated

    def resolve_pending_by_user(self) -> int:
        with self._lock:
            entries: list[ActionLedgerEntry] = self._load_entries()
            count: int = 0
            for index, entry in enumerate(entries):
                if entry.status.is_pending:
                    entries[index] = replace(
                        entry,
                        status=ActionLedgerStatus.RESOLVED_BY_USER,
                        detail="用户已核对并确认离开旧活跃回合",
                    )
                    count += 1
            if count:
                self._save(entries, self._load_marker())
            return count

    def clear_game(self, game_id: str) -> int:
        if not isinstance(game_id, str) or not game_id:
            raise ActionLedgerError("game_id 必须是非空 str")
        with self._lock:
            entries: list[ActionLedgerEntry] = self._load_entries()
            kept: list[ActionLedgerEntry] = [
                entry for entry in entries if entry.game_id != game_id
            ]
            removed: int = len(entries) - len(kept)
            marker: ActiveGameMarker | None = self._load_marker()
            if removed or (marker is not None and marker.game_id == game_id):
                if marker is not None and marker.game_id == game_id:
                    marker = None
                self._save(kept, marker)
            return removed

    def has_action(self, game_id: str, round_no: int, kind: ActionKind) -> bool:
        with self._lock:
            entries: list[ActionLedgerEntry] = self._load_entries()
        return any(
            entry.game_id == game_id
            and entry.round_no == round_no
            and entry.kind is kind
            for entry in entries
        )

    def set_active_game(self, marker: ActiveGameMarker) -> None:
        if not isinstance(marker, ActiveGameMarker):
            raise ActionLedgerError("set_active_game 需要 ActiveGameMarker")
        with self._lock:
            current: ActiveGameMarker | None = self._load_marker()
            if current is not None and current.game_id != marker.game_id:
                raise ActionLedgerError(
                    "已有另一局活跃标记未清理，拒绝覆盖："
                    f"{current.game_id} -> {marker.game_id}"
                )
            self._save(self._load_entries(), marker)

    def active_game(self) -> ActiveGameMarker | None:
        with self._lock:
            return self._load_marker()

    def clear_active_game(self) -> None:
        with self._lock:
            marker: ActiveGameMarker | None = self._load_marker()
            if marker is not None:
                self._save(self._load_entries(), None)

    def _find(self, attempt_id: str) -> tuple[list[ActionLedgerEntry], int]:
        entries: list[ActionLedgerEntry] = self._load_entries()
        for index, entry in enumerate(entries):
            if entry.attempt_id == attempt_id:
                return (entries, index)
        raise ActionLedgerError(f"账本中不存在 attempt_id：{attempt_id}")

    def _load_entries(self) -> list[ActionLedgerEntry]:
        state: _RawState = self._load_state()
        entries: list[ActionLedgerEntry] = []
        for raw in state["entries"]:
            entries.append(_parse_entry(raw))
        return entries

    def _load_marker(self) -> ActiveGameMarker | None:
        state: _RawState = self._load_state()
        raw: _RawMarker | None = state["active_game"]
        if raw is None:
            return None
        return _parse_marker(raw)

    def _load_state(self) -> _RawState:
        if not self._path.exists():
            return {
                "schema_version": _SCHEMA_VERSION,
                "entries": [],
                "active_game": None,
            }
        try:
            text: str = self._path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ActionLedgerError(f"读取动作账本失败：{exc}") from exc
        try:
            raw: _RawState = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ActionLedgerError(f"动作账本 JSON 解析失败：{exc}") from exc
        if not isinstance(raw, dict):
            raise ActionLedgerError("动作账本根节点必须是对象")
        if raw.get("schema_version") != _SCHEMA_VERSION:
            raise ActionLedgerError(
                f"不支持的动作账本版本：{raw.get('schema_version')!r}"
            )
        entries_value: list[_RawEntry] | None = raw.get("entries")
        if not isinstance(entries_value, list):
            raise ActionLedgerError("动作账本 entries 必须是数组")
        for raw_entry in entries_value:
            if not isinstance(raw_entry, dict):
                raise ActionLedgerError("动作账本 entries 元素必须是对象")
        active_value: _RawMarker | None = raw.get("active_game")
        if active_value is not None and not isinstance(active_value, dict):
            raise ActionLedgerError("动作账本 active_game 必须是对象或 null")
        return raw

    def _save(
        self,
        entries: list[ActionLedgerEntry],
        marker: ActiveGameMarker | None,
    ) -> None:
        state: _RawState = {
            "schema_version": _SCHEMA_VERSION,
            "entries": [_serialize_entry(entry) for entry in entries],
            "active_game": None if marker is None else _serialize_marker(marker),
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: Path = self._path.with_name(self._path.name + ".tmp")
            with tmp_path.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(state, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self._path)
        except OSError as exc:
            raise ActionLedgerError(f"写入动作账本失败：{exc}") from exc


def _parse_entry(raw: _RawEntry) -> ActionLedgerEntry:
    try:
        attempt_id: str = _raw_str_entry(raw, "attempt_id")
        run_id: str = _raw_str_entry(raw, "run_id")
        game_id: str = _raw_str_entry(raw, "game_id")
        round_no: int = _raw_int_entry(raw, "round_no")
        kind: ActionKind = _enum_by_value(
            ActionKind, _raw_str_entry(raw, "kind"), "kind"
        )
        target: str = _raw_str_entry(raw, "target")
        status: ActionLedgerStatus = _enum_by_value(
            ActionLedgerStatus, _raw_str_entry(raw, "status"), "status"
        )
        amount: int = _raw_int_entry(raw, "amount")
        original_amount: int = _raw_int_entry(raw, "original_amount")
        instrument_raw: str | None = _raw_optional_str(raw, "instrument_id")
        instrument_id: InstrumentId | None = (
            None
            if instrument_raw is None
            else _enum_by_value(InstrumentId, instrument_raw, "instrument_id")
        )
        sent_at: float = _raw_float(raw, "sent_at")
        updated_at: float = _raw_float(raw, "updated_at")
        detail: str | None = _raw_optional_str(raw, "detail")
        return ActionLedgerEntry(
            attempt_id=attempt_id,
            run_id=run_id,
            game_id=game_id,
            round_no=round_no,
            kind=kind,
            target=target,
            status=status,
            amount=amount,
            original_amount=original_amount,
            instrument_id=instrument_id,
            sent_at=sent_at,
            updated_at=updated_at,
            detail=detail,
        )
    except (ValueError, KeyError) as exc:
        raise ActionLedgerError(f"动作账本条目无效：{exc}") from exc


def _parse_marker(raw: _RawMarker) -> ActiveGameMarker:
    try:
        started_text: str = _raw_str_marker(raw, "started_at")
        try:
            started_at: datetime = datetime.fromisoformat(started_text)
        except ValueError as exc:
            raise ActionLedgerError(
                f"active_game.started_at 非法：{started_text!r}"
            ) from exc
        return ActiveGameMarker(
            run_id=_raw_str_marker(raw, "run_id"),
            game_id=_raw_str_marker(raw, "game_id"),
            game_index=_raw_int_marker(raw, "game_index"),
            round_no=_raw_int_marker(raw, "round_no"),
            started_at=started_at,
        )
    except (ValueError, KeyError) as exc:
        raise ActionLedgerError(f"active_game 条目无效：{exc}") from exc


def _serialize_entry(entry: ActionLedgerEntry) -> _RawEntry:
    return {
        "attempt_id": entry.attempt_id,
        "run_id": entry.run_id,
        "game_id": entry.game_id,
        "round_no": entry.round_no,
        "kind": entry.kind.value,
        "target": entry.target,
        "status": entry.status.value,
        "amount": entry.amount,
        "original_amount": entry.original_amount,
        "instrument_id": (
            None if entry.instrument_id is None else entry.instrument_id.value
        ),
        "sent_at": entry.sent_at,
        "updated_at": entry.updated_at,
        "detail": entry.detail,
    }


def _serialize_marker(marker: ActiveGameMarker) -> _RawMarker:
    return {
        "run_id": marker.run_id,
        "game_id": marker.game_id,
        "game_index": marker.game_index,
        "round_no": marker.round_no,
        "started_at": marker.started_at.isoformat(),
    }


def _raw_str_entry(raw: _RawEntry, key: str) -> str:
    checked: str = raw[key]
    if not isinstance(checked, str):
        raise ActionLedgerError(f"账本字段 {key} 必须是 str")
    return checked


def _raw_str_marker(raw: _RawMarker, key: str) -> str:
    checked: str = raw[key]
    if not isinstance(checked, str):
        raise ActionLedgerError(f"账本字段 {key} 必须是 str")
    return checked


def _raw_optional_str(raw: _RawEntry, key: str) -> str | None:
    checked: str | None = raw.get(key)
    if checked is not None and not isinstance(checked, str):
        raise ActionLedgerError(f"账本字段 {key} 必须是 str 或 null")
    return checked


def _raw_int_entry(raw: _RawEntry, key: str) -> int:
    checked: int = raw[key]
    if not isinstance(checked, int) or isinstance(checked, bool):
        raise ActionLedgerError(f"账本字段 {key} 必须是 int")
    return checked


def _raw_int_marker(raw: _RawMarker, key: str) -> int:
    checked: int = raw[key]
    if not isinstance(checked, int) or isinstance(checked, bool):
        raise ActionLedgerError(f"账本字段 {key} 必须是 int")
    return checked


def _raw_float(raw: _RawEntry, key: str) -> float:
    checked: float = raw[key]
    if not isinstance(checked, (int, float)) or isinstance(checked, bool):
        raise ActionLedgerError(f"账本字段 {key} 必须是数值")
    value: float = float(checked)
    if not math.isfinite(value):
        raise ActionLedgerError(f"账本字段 {key} 必须是有限数值")
    return value


_EnumT = TypeVar("_EnumT", bound=Enum)


def _enum_by_value(enum_type: type[_EnumT], text: str, field: str) -> _EnumT:
    for member in enum_type:
        if member.value == text:
            return member
    raise ActionLedgerError(f"账本字段 {field} 的枚举值非法：{text!r}")


__all__: list[str] = [
    "ActionLedgerError",
    "NewAppActionLedger",
]
