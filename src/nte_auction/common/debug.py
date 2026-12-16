"""调试轨迹（DebugTrace）。

用于在不改变模型 ``forward`` 签名的前提下，记录模型/框架的关键步骤：
- 通过 :func:`trace_scope` / :func:`current_trace` 以 ContextVar 传递当前轨迹；
- 事件字段 ``data`` 统一为 ``str -> str``，便于日志/JSONL 输出与严格类型；
- 可选写入 JSON Lines 文件，便于离线排查；
- 默认关闭（没有激活的 trace 时，模型不产生额外开销）。
"""

from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Iterator, Mapping

from .log import get_logger

_LOG_LEVEL_MAP: dict[str, int] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}


class TraceLevel(Enum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


@dataclass(frozen=True, slots=True)
class TraceEvent:
    seq: int
    timestamp: str
    level: TraceLevel
    category: str
    message: str
    data: tuple[tuple[str, str], ...] = ()


class DebugTrace:
    """一个可收集、可输出的事件轨迹。"""

    name: str
    enabled: bool
    max_events: int
    jsonl_path: Path | None
    _events: list[TraceEvent]
    _lock: threading.Lock
    _seq: int
    _logger: logging.Logger

    def __init__(
        self,
        name: str = "trace",
        enabled: bool = True,
        max_events: int = 10000,
        jsonl_path: Path | None = None,
        logger_name: str = "debug",
    ) -> None:
        self.name = name
        self.enabled = enabled
        self.max_events = max_events
        self.jsonl_path = jsonl_path
        self._events = []
        self._lock = threading.Lock()
        self._seq = 0
        self._logger = get_logger(logger_name)
        if jsonl_path is not None:
            jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def events(self) -> tuple[TraceEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def emit(
        self,
        category: str,
        message: str,
        level: TraceLevel = TraceLevel.DEBUG,
        data: Mapping[str, str] | None = None,
    ) -> None:
        if not self.enabled:
            return
        data_items: tuple[tuple[str, str], ...] = (
            tuple((str(key), str(value)) for key, value in data.items())
            if data is not None
            else ()
        )
        with self._lock:
            self._seq += 1
            seq: int = self._seq
            timestamp: str = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            event: TraceEvent = TraceEvent(
                seq=seq,
                timestamp=timestamp,
                level=level,
                category=category,
                message=message,
                data=data_items,
            )
            if self.max_events <= 0 or len(self._events) < self.max_events:
                self._events.append(event)
            self._write_event(event)

    def _write_event(self, event: TraceEvent) -> None:
        level_no: int = _LOG_LEVEL_MAP.get(event.level.value, logging.DEBUG)
        if self._logger.isEnabledFor(level_no):
            data_text: str = _format_data(event.data)
            self._logger.log(
                level_no,
                "[trace:%s] %s | %s%s",
                self.name,
                event.category,
                event.message,
                data_text,
            )
        if self.jsonl_path is None:
            return
        payload: dict[str, str] = {
            "seq": str(event.seq),
            "timestamp": event.timestamp,
            "level": event.level.value,
            "category": event.category,
            "message": event.message,
            "data": json.dumps(dict(event.data), ensure_ascii=False),
        }
        line: str = json.dumps(payload, ensure_ascii=False)
        try:
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError as exc:
            self._logger.warning("写入调试轨迹失败 %s: %s", self.jsonl_path, exc)


def _format_data(data: tuple[tuple[str, str], ...]) -> str:
    if not data:
        return ""
    pairs: list[str] = [f"{key}={value}" for key, value in data]
    return " {" + ", ".join(pairs) + "}"


_current_trace: ContextVar[DebugTrace | None] = ContextVar(
    "nte_auction_current_trace", default=None
)


def current_trace() -> DebugTrace | None:
    """返回当前上下文激活的调试轨迹；没有则返回 None。"""
    return _current_trace.get()


@contextmanager
def trace_scope(trace: DebugTrace) -> Iterator[DebugTrace]:
    """在当前线程/上下文中激活一个 DebugTrace。"""
    token: Token[DebugTrace | None] = _current_trace.set(trace)
    try:
        yield trace
    finally:
        _current_trace.reset(token)


def emit_current(
    category: str,
    message: str,
    level: TraceLevel = TraceLevel.DEBUG,
    data: Mapping[str, str] | None = None,
) -> None:
    """向当前上下文的 trace 发送事件；没有激活 trace 时为空操作。"""
    trace: DebugTrace | None = current_trace()
    if trace is not None:
        trace.emit(category=category, message=message, level=level, data=data)
