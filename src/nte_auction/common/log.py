"""统一日志入口。

设计：
- 所有业务模块通过 :func:`get_logger` 获取 ``nte_auction.*`` 下的标准 logging.Logger；
- 应用入口可调用 :func:`configure_logging`（或 :func:`configure_logging_from_env`）
  配置级别、stderr 输出以及可选的文件输出（普通文本或 JSON Lines）；
- 配置更新是线程安全的，并会关闭替换掉的旧 handler，避免重复输出。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

LOGGER_ROOT: str = "nte_auction"
LOG_FORMAT: str = "%(asctime)s %(levelname)s %(name)s: %(message)s"
DATE_FORMAT: str = "%Y-%m-%d %H:%M:%S"

_CONFIG_LOCK: threading.Lock = threading.Lock()


class JsonLogFormatter(logging.Formatter):
    """把日志记录输出为单行 JSON。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, str] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info is not None:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def get_logger(name: str) -> logging.Logger:
    """获取业务 logger。自动加上 ``nte_auction`` 前缀。"""
    full_name: str
    if name == LOGGER_ROOT or name.startswith(LOGGER_ROOT + "."):
        full_name = name
    elif name:
        full_name = f"{LOGGER_ROOT}.{name}"
    else:
        full_name = LOGGER_ROOT
    return logging.getLogger(full_name)


def configure_logging(
    level: str = "INFO",
    log_file: Path | None = None,
    json_lines: bool = False,
) -> None:
    """配置项目根 logger 的级别与输出。

    - stream 始终输出到 stderr；
    - 传入 ``log_file`` 时追加写入该文件；
    - ``json_lines=True`` 时文件和 stream 都使用 JSON Lines 格式。
    """
    normalized: str = level.upper().strip()
    levels: dict[str, int] = logging.getLevelNamesMapping()
    resolved_level: int = levels.get(normalized, logging.INFO)

    with _CONFIG_LOCK:
        logger: logging.Logger = logging.getLogger(LOGGER_ROOT)
        logger.setLevel(resolved_level)
        logger.propagate = False
        for old_handler in list(logger.handlers):
            logger.removeHandler(old_handler)
            old_handler.close()

        formatter: logging.Formatter
        if json_lines:
            formatter = JsonLogFormatter()
        else:
            formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

        stream_handler: logging.StreamHandler = logging.StreamHandler(sys.stderr)
        stream_handler.setLevel(resolved_level)
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)

        if log_file is not None:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            file_handler: logging.FileHandler = logging.FileHandler(
                log_file, mode="a", encoding="utf-8"
            )
            file_handler.setLevel(resolved_level)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)


def configure_logging_from_env(default_level: str = "INFO") -> None:
    """按环境变量配置日志。

    支持：
    - ``NTE_AUCTION_LOG_LEVEL``：DEBUG/INFO/WARNING/ERROR
    - ``NTE_AUCTION_LOG_FILE``：日志文件路径
    - ``NTE_AUCTION_LOG_JSON``：``1/true/yes`` 输出 JSON Lines
    """
    env_level: str = os.environ.get("NTE_AUCTION_LOG_LEVEL", default_level)
    file_text: str | None = os.environ.get("NTE_AUCTION_LOG_FILE")
    log_file: Path | None = Path(file_text) if file_text else None
    json_flag: str = os.environ.get("NTE_AUCTION_LOG_JSON", "").lower()
    json_lines: bool = json_flag in ("1", "true", "yes", "on")
    configure_logging(level=env_level, log_file=log_file, json_lines=json_lines)
