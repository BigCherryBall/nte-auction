"""``SqliteGameStore``：唯一对局历史库入口（写入 + 只读查询）。

写入语义：
- 每局调用一次 ``save_game``；整局、配置、全部回合/子表、保留淘汰在同一
  ``BEGIN IMMEDIATE`` 事务中提交，任何异常整批回滚并返回 ``SaveResult(ok=False)``；
- 不自动重试（由 ``AutomationEngine`` 按 ``TimingConfig.save_max_attempts`` 决定）；
- 同一 ``game_id`` 且规范化后内容相同视为幂等成功（首次已提交但回执丢失时安全）；
  内容不同则拒绝，不覆盖历史；
- 默认按 ``finished_at`` 保留最新 10000 局，硬上限不可超过 10000；淘汰与写入同事务；
- 只读查询只执行 SELECT，与写入共享同一连接并用 ``RLock`` 串行化，可供 P6 的
  历史页在其他线程读取。
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType

from nte_auction.common.log import get_logger
from nte_auction.domain.observations import SaveResult
from nte_auction.domain.records import GameRecord

from . import reader, writer
from .codecs import MAX_SQLITE_INT
from .errors import SchemaVersionError, StorageClosedError, StorageError
from .migrations import SCHEMA_VERSION, apply_migrations
from .query import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    GameFilter,
    GamePage,
    ItemOccurrence,
)

_logger = get_logger("storage")

DEFAULT_DATABASE_RELATIVE_PATH: Path = Path("data") / "auction.sqlite3"
MAX_RETAINED_GAMES: int = 10000
_SQLITE_BUSY_TIMEOUT_MS: int = 5000


class _DuplicateGame(Exception):
    """``game_id`` 已存在且内容不同；不覆盖。"""


def default_database_path() -> Path:
    """默认历史库路径：当前运行目录下的 ``data/auction.sqlite3``。

    P7 打包时由应用装配入口把运行目录固定为 exe 所在目录后调用/传入；数据库文件
    永远不放进包资源目录。
    """
    return Path.cwd() / DEFAULT_DATABASE_RELATIVE_PATH


class SqliteGameStore:
    """SQLite 对局历史库；实现 ``automation.ports.GameStorePort`` 的保存方法。"""

    _database_path: Path
    _retention_limit: int
    _connection: sqlite3.Connection | None
    _schema_version: int
    _lock: threading.RLock

    def __init__(
        self,
        database_path: Path | None = None,
        *,
        retention_limit: int = MAX_RETAINED_GAMES,
    ) -> None:
        if database_path is None:
            resolved_path: Path = default_database_path()
        elif isinstance(database_path, Path):
            resolved_path = database_path
        else:
            raise TypeError("database_path 必须是 pathlib.Path 或 None")
        _validate_retention_limit(retention_limit)
        self._database_path = resolved_path
        self._retention_limit = retention_limit
        self._connection = None
        self._schema_version = 0
        self._lock = threading.RLock()

        connection: sqlite3.Connection = _open_connection(resolved_path)
        try:
            version: int = apply_migrations(connection)
            if version != SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"迁移后 schema 版本为 {version}，期望 {SCHEMA_VERSION}"
                )
            evicted: int = _trim_existing_games(connection, retention_limit)
        except Exception:
            _rollback_quietly(connection)
            connection.close()
            raise
        self._connection = connection
        self._schema_version = version
        if evicted > 0:
            _logger.info(
                "打开历史库时按保留上限 %d 清理了 %d 局旧记录：%s",
                retention_limit,
                evicted,
                resolved_path,
            )

    # ------------------------------------------------------------------ 元信息

    @property
    def database_path(self) -> Path:
        return self._database_path

    @property
    def retention_limit(self) -> int:
        return self._retention_limit

    @property
    def schema_version(self) -> int:
        return self._schema_version

    @property
    def is_closed(self) -> bool:
        return self._connection is None

    # ------------------------------------------------------------------ 生命周期

    def close(self) -> None:
        """关闭连接；幂等。关闭后的查询抛 ``StorageClosedError``。"""
        with self._lock:
            connection: sqlite3.Connection | None = self._connection
            if connection is None:
                return
            self._connection = None
            try:
                _rollback_quietly(connection)
                connection.close()
            except sqlite3.Error as exc:
                _logger.warning("关闭对局历史库时出错：%s", exc)

    def __enter__(self) -> SqliteGameStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # ------------------------------------------------------------------ 写入

    def save_game(self, record: GameRecord) -> SaveResult:
        """整局一次事务写入并执行保留上限；失败回滚，绝不抛 IO 异常。"""
        if not isinstance(record, GameRecord):
            return SaveResult(ok=False, error="save_game 需要 GameRecord")
        try:
            canonical: GameRecord = writer.canonical_record(record)
        except (TypeError, ValueError) as exc:
            return SaveResult(ok=False, error=f"记录规范化失败：{exc}")
        with self._lock:
            connection: sqlite3.Connection | None = self._connection
            if connection is None:
                return SaveResult(ok=False, error="对局历史库已关闭")
            try:
                self._save_in_transaction(connection, record.game_id, canonical)
            except _DuplicateGame as exc:
                _logger.warning("拒绝覆盖对局历史：%s", exc)
                return SaveResult(ok=False, error=str(exc))
            except ValueError as exc:
                _rollback_quietly(connection)
                _logger.warning(
                    "对局记录校验失败，未写入：game_id=%s：%s",
                    record.game_id,
                    exc,
                )
                return SaveResult(ok=False, error=f"ValueError: {exc}")
            except Exception as exc:
                _rollback_quietly(connection)
                _logger.exception(
                    "保存对局失败并已回滚：game_id=%s：%s: %s",
                    record.game_id,
                    type(exc).__name__,
                    exc,
                )
                return SaveResult(
                    ok=False,
                    error=f"{type(exc).__name__}: {exc}",
                )
            return SaveResult(ok=True)

    def _save_in_transaction(
        self,
        connection: sqlite3.Connection,
        game_id: str,
        canonical: GameRecord,
    ) -> None:
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing: GameRecord | None = reader.load_game(connection, game_id)
            if existing is not None:
                if existing == canonical:
                    connection.execute("ROLLBACK")
                    _logger.info("对局 %s 已存在且内容一致，幂等保存成功", game_id)
                    return
                raise _DuplicateGame(
                    f"game_id={game_id!r} 已存在且内容不同，拒绝覆盖历史记录"
                )
            writer.insert_game(connection, canonical)
            evicted: int = writer.prune_games(connection, self._retention_limit)
            connection.execute("COMMIT")
        except BaseException:
            _rollback_quietly(connection)
            raise
        if evicted > 0:
            _logger.info(
                "对局 %s 已保存；保留上限 %d，清理最旧 %d 局",
                game_id,
                self._retention_limit,
                evicted,
            )

    # ------------------------------------------------------------------ 只读查询

    def list_games(
        self,
        query: GameFilter | None = None,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        offset: int = 0,
    ) -> GamePage:
        """按完成时间倒序返回一页摘要；默认最新 100 条。只执行 SELECT。"""
        effective_query: GameFilter = _resolve_filter(query)
        _validate_page(limit, offset)
        with self._lock:
            connection: sqlite3.Connection = self._require_connection()
            try:
                with _read_snapshot(connection):
                    return reader.list_game_summaries(
                        connection,
                        effective_query,
                        limit=limit,
                        offset=offset,
                    )
            except StorageError:
                raise
            except sqlite3.Error as exc:
                raise StorageError(f"查询对局历史失败：{exc}") from exc

    def count_games(self, query: GameFilter | None = None) -> int:
        """返回满足筛选条件的局数；只执行 SELECT。"""
        effective_query: GameFilter = _resolve_filter(query)
        with self._lock:
            connection: sqlite3.Connection = self._require_connection()
            try:
                return reader.count_games(connection, effective_query)
            except StorageError:
                raise
            except sqlite3.Error as exc:
                raise StorageError(f"统计对局历史失败：{exc}") from exc

    def get_game(self, game_id: str) -> GameRecord | None:
        """按 ``game_id`` 读取完整结构化记录；不存在返回 ``None``。只执行 SELECT。"""
        if not isinstance(game_id, str) or not game_id:
            raise ValueError("game_id 必须是非空 str")
        with self._lock:
            connection: sqlite3.Connection = self._require_connection()
            try:
                with _read_snapshot(connection):
                    return reader.load_game(connection, game_id)
            except StorageError:
                raise
            except sqlite3.Error as exc:
                raise StorageError(f"读取对局详情失败：{exc}") from exc

    def item_occurrences(
        self, query: GameFilter | None = None
    ) -> tuple[ItemOccurrence, ...]:
        """按真值网格统计藏品出现次数；重复出现逐次计，未知 item_id=0 排除。只读。"""
        effective_query: GameFilter = _resolve_filter(query)
        with self._lock:
            connection: sqlite3.Connection = self._require_connection()
            try:
                with _read_snapshot(connection):
                    return reader.item_occurrences(connection, effective_query)
            except StorageError:
                raise
            except sqlite3.Error as exc:
                raise StorageError(f"统计藏品出现次数失败：{exc}") from exc

    def _require_connection(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = self._connection
        if connection is None:
            raise StorageClosedError("对局历史库已关闭")
        return connection


def _validate_retention_limit(value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("retention_limit 必须是 int")
    if not 1 <= value <= MAX_RETAINED_GAMES:
        raise ValueError(
            f"retention_limit 必须在 1..{MAX_RETAINED_GAMES}（10000 局硬上限）"
        )


def _resolve_filter(query: GameFilter | None) -> GameFilter:
    if query is None:
        return GameFilter()
    if not isinstance(query, GameFilter):
        raise TypeError("query 必须是 GameFilter 或 None")
    return query


def _validate_page(limit: int, offset: int) -> None:
    if not isinstance(limit, int) or isinstance(limit, bool):
        raise ValueError("limit 必须是 int")
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValueError(f"limit 必须在 1..{MAX_PAGE_SIZE}")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ValueError("offset 必须是非负 int")
    if offset > MAX_SQLITE_INT:
        raise ValueError("offset 超出 SQLite signed 64-bit 范围")


def _open_connection(database_path: Path) -> sqlite3.Connection:
    path_text: str = str(database_path)
    if path_text != ":memory:":
        try:
            database_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageError(
                f"无法创建历史库目录 {database_path.parent}：{exc}"
            ) from exc
    try:
        connection: sqlite3.Connection = sqlite3.connect(
            path_text,
            timeout=_SQLITE_BUSY_TIMEOUT_MS / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
    except sqlite3.Error as exc:
        raise StorageError(f"无法打开对局历史库 {database_path}：{exc}") from exc
    connection.row_factory = sqlite3.Row
    try:
        connection.execute(f"PRAGMA busy_timeout = {_SQLITE_BUSY_TIMEOUT_MS}")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.Error as exc:
        connection.close()
        raise StorageError(f"初始化历史库连接失败：{exc}") from exc
    return connection


def _trim_existing_games(
    connection: sqlite3.Connection, retention_limit: int
) -> int:
    row: sqlite3.Row | None = connection.execute(
        "SELECT COUNT(*) AS total FROM games"
    ).fetchone()
    if row is None:
        raise StorageError("读取历史库局数失败")
    total: int = row["total"]
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise StorageError(f"历史库局数异常：{total!r}")
    if total <= retention_limit:
        return 0
    connection.execute("BEGIN IMMEDIATE")
    try:
        evicted: int = writer.prune_games(connection, retention_limit)
        connection.execute("COMMIT")
    except BaseException:
        _rollback_quietly(connection)
        raise
    return evicted


def _rollback_quietly(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass


@contextmanager
def _read_snapshot(connection: sqlite3.Connection) -> Iterator[None]:
    """把一次多语句只读查询包进同一 SQLite 读事务，保证 total/分页/详情一致。"""
    connection.execute("BEGIN")
    try:
        yield
    except BaseException:
        _rollback_quietly(connection)
        raise
    else:
        try:
            connection.execute("COMMIT")
        except BaseException:
            _rollback_quietly(connection)
            raise
