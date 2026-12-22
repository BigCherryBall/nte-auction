"""新神经中枢自己的运行期路径约定（独立于旧 ``app.paths``）。

所有运行期可写文件放在调用方给定的 ``data_dir`` 下；新账本与旧账本文件完全分开。
网格调试图/失败诊断的父目录沿用旧中枢习惯（``data/debug_grid``、``data/logs/failures``），
文件名/目录名带 ``new_app`` 标识以区别于旧产物。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class NewAppPaths:
    """新中枢的账本、运行日志与网格诊断路径。"""

    data_dir: Path
    ledger_path: Path
    journal_dir: Path
    failure_dir: Path
    grid_debug_dir: Path

    @classmethod
    def for_data_dir(cls, data_dir: Path) -> NewAppPaths:
        if not isinstance(data_dir, Path):
            raise TypeError("data_dir 必须是 pathlib.Path")
        new_app_dir: Path = data_dir / "new_app"
        return cls(
            data_dir=data_dir,
            ledger_path=new_app_dir / "action_ledger.json",
            journal_dir=data_dir / "logs" / "new_app_runs",
            failure_dir=data_dir / "logs" / "failures",
            grid_debug_dir=data_dir / "debug_grid",
        )

    def ensure_directories(self) -> None:
        """创建运行期目录（不创建数据库/账本文件本身）；失败抛 OSError。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self.journal_dir.mkdir(parents=True, exist_ok=True)


__all__: list[str] = ["NewAppPaths"]
