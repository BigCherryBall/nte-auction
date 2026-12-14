"""全局常量与路径：网格尺寸、品质顺序、数据文件位置。"""

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]     # .../src/nte_auction
REPO_ROOT = PACKAGE_ROOT.parents[1]                    # 仓库根（源码/可编辑安装时有效）
ROOT = PACKAGE_ROOT                                    # 兼容旧引用
DB_DIR = PACKAGE_ROOT / "resources" / "database"
CATALOG_TXT = DB_DIR / "藏品大全.txt"
CATALOG_DB = DB_DIR / "catalog.sqlite"

# 货舱网格：25 行 × 10 列（行 = 上下方向，列 = 左右方向）
GRID_ROWS = 25
GRID_COLS = 10

# 品质从低到高（图鉴中的叫法）
QUALITIES = ("白色", "绿色", "蓝色", "紫色", "金色", "红色")
