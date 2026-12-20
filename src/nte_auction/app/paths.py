"""运行目录约定：资源只读，数据库/动作账本写入运行目录的 ``data/``。

开发态以当前工作目录为运行目录；冻结打包态（PyInstaller）以 **exe 所在目录**
为运行目录，数据固定放在 exe 旁的 ``data/``，不随临时解包目录或启动 CWD 漂移。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ApplicationPaths:
    """一次桌面运行使用的全部可写路径（冻结态显式使用 exe 目录）。"""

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

    @classmethod
    def for_application(
        cls,
        *,
        frozen: bool | None = None,
        executable: Path | None = None,
        cwd: Path | None = None,
    ) -> ApplicationPaths:
        """按当前运行形态选择运行目录。

        - 冻结态（默认由 ``sys.frozen`` 判断，PyInstaller 设置）：运行目录为
          ``sys.executable`` 所在目录；不读 ``_MEIPASS``，也不跟启动 CWD 走。
        - 开发态：运行目录为 ``Path.cwd()``（与 P6 一致）。

        ``frozen``/``executable``/``cwd`` 仅用于测试或显式装配；正式入口不传。
        返回值仍是纯路径描述，不创建目录、不检查写权限。
        """
        if frozen is not None and not isinstance(frozen, bool):
            raise TypeError("frozen 必须是 bool 或 None")
        if cwd is not None and not isinstance(cwd, Path):
            raise TypeError("cwd 必须是 Path 或 None")
        if executable is not None and not isinstance(executable, Path):
            raise TypeError("executable 必须是 Path 或 None")
        is_frozen: bool = (
            bool(getattr(sys, "frozen", False)) if frozen is None else frozen
        )
        if is_frozen:
            exe_path: Path = executable if executable is not None else Path(sys.executable)
            return cls.for_runtime_dir(exe_path.resolve().parent)
        resolved_cwd: Path = cwd if cwd is not None else Path.cwd()
        return cls.for_runtime_dir(resolved_cwd.resolve())

    def ensure_directories(self) -> None:
        """创建运行期目录（不创建数据库文件本身）；失败时抛 OSError。"""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ 调试模式
    @property
    def debug_mode_marker(self) -> Path:
        """运行目录级的全局调试开关文件（存在即开启，删除即关闭）。"""
        return self.data_dir / "debug_mode"

    @property
    def grid_debug_dir(self) -> Path:
        """调试模式保存纯网格采样图/拼接图/对齐元数据的目录。"""
        return self.data_dir / "debug_grid"

    def debug_mode_enabled(self) -> bool:
        """是否处于全局调试模式。

        优先读环境变量 ``NTE_AUCTION_DEBUG``（1/true/yes/on 开，0/false/no/off 关，
        用于临时覆盖）；否则看 ``data/debug_mode`` 标记文件是否存在。调试模式目前
        只控制网格采样图落盘，不改变任何识别/对账/出价判定。
        """
        env_text: str | None = os.environ.get("NTE_AUCTION_DEBUG")
        if env_text is not None:
            return env_text.strip().lower() in {"1", "true", "yes", "on"}
        return self.debug_mode_marker.is_file()
