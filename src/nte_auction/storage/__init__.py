"""P5 对局历史库：SQLite、整局一次事务、10000 局保留与只读筛选/详情。

公开入口：
- ``SqliteGameStore`` / ``default_database_path``；
- 查询值对象 ``GameFilter``、``GamePage``、``GameSummary``、``GameSettlement``、
  ``HistoryOutcome``、``IntRange``；
- 常量 ``SCHEMA_VERSION``、``MAX_RETAINED_GAMES``、``MIN_SQLITE_INT``、
  ``MAX_SQLITE_INT``（整数存储范围）。

保存入口满足 P2 ``GameStorePort.save_game(GameRecord) -> SaveResult``；查询接口只读。
"""

from __future__ import annotations

from .codecs import MAX_SQLITE_INT, MIN_SQLITE_INT
from .errors import (
    SchemaVersionError,
    StorageClosedError,
    StorageDataError,
    StorageError,
)
from .migrations import SCHEMA_VERSION
from .query import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    GameFilter,
    GamePage,
    GameSettlement,
    GameSummary,
    HistoryOutcome,
    IntRange,
    ItemOccurrence,
)
from .store import (
    DEFAULT_DATABASE_RELATIVE_PATH,
    MAX_RETAINED_GAMES,
    SqliteGameStore,
    default_database_path,
)

__all__ = [
    "DEFAULT_DATABASE_RELATIVE_PATH",
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "MAX_RETAINED_GAMES",
    "MAX_SQLITE_INT",
    "MIN_SQLITE_INT",
    "SCHEMA_VERSION",
    "GameFilter",
    "GamePage",
    "GameSettlement",
    "GameSummary",
    "HistoryOutcome",
    "IntRange",
    "ItemOccurrence",
    "SchemaVersionError",
    "SqliteGameStore",
    "StorageClosedError",
    "StorageDataError",
    "StorageError",
    "default_database_path",
]
