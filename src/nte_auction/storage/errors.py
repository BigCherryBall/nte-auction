"""对局历史库的异常类型。

公开的保存入口遵守 ``GameStorePort``：可预期的写入失败以 ``SaveResult`` 返回；
迁移/版本错误、查询读取失败和已关闭后的查询通过下列异常报告。
"""

from __future__ import annotations


class StorageError(Exception):
    """对局历史库的基类错误。"""


class SchemaVersionError(StorageError):
    """数据库版本高于当前程序、无版本标记但非空，或迁移失败。"""


class StorageDataError(StorageError):
    """数据库中的行无法还原为合法领域对象（损坏或来自不兼容版本）。"""


class StorageClosedError(StorageError):
    """在已关闭的 ``SqliteGameStore`` 上执行查询。"""
