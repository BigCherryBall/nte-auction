"""运行目录约定：资源只读，数据库/动作账本写入运行目录的 ``data/``。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ApplicationPaths:
    """一次桌面运行使用的全部可写路径（P7 打包时会显式传入 exe 目录）。"""

    runtime_dir: Path
    data_dir: Path
    database_path: Path
    ledger_path: Path

    @classmethod
    def for_runtime_dir(cls, runtime_dir: Path) -> ApplicationPaths:
        if not isinstance(runtime_dir, Path):
            raise TypeError("runtime_dir 必须是 pathlib.Path")
        data_dir: Path = runtime_dir / "data"
        return cls(
            runtime_dir=runtime_dir,
            data_dir=data_dir,
            database_path=data_dir / "auction.sqlite3",
            ledger_path=data_dir / "agent" / "action_ledger.json",
        )

    @classmethod
    def from_working_directory(cls) -> ApplicationPaths:
        """开发态入口：以当前工作目录为运行目录（与 P5 默认库路径一致）。"""
        return cls.for_runtime_dir(Path.cwd())

    def ensure_directories(self) -> None:
        """创建运行期目录（不创建数据库文件本身）；失败时抛 OSError。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
