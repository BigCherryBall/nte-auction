# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec：妮夏宝贝 onefile / windowed / UAC-admin（Windows x64）。

正式构建由 ``scripts/build_exe.ps1`` 调用：

    .venv\\Scripts\\python.exe -m PyInstaller --noconfirm --clean ^
        --distpath dist --workpath build\\pyinstaller packaging\\nte_auction.spec

产物固定为 ``dist\\妮夏宝贝.exe``（onefile，无控制台，manifest requireAdministrator）。
设置环境变量 ``NTE_PACKAGE_VARIANT=probe`` 时改出非提权探针
``build\\probe-dist\\妮夏宝贝-probe.exe``（正文与正式 exe 完全相同，仅不带 UAC manifest，
供无法交互确认 UAC 的自动化环境做运行时自检）；正式发布不使用该变体。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, copy_metadata

PACKAGING_DIR = Path(SPECPATH).resolve()
PROJECT_ROOT = PACKAGING_DIR.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(PACKAGING_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGING_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import build_manifest as manifest  # noqa: E402  （spec 从 packaging/ 目录运行）

VARIANT = os.environ.get("NTE_PACKAGE_VARIANT", "release").strip().lower()
IS_PROBE = VARIANT == "probe"
if VARIANT not in ("release", "probe"):
    raise SystemExit(f"未知的 NTE_PACKAGE_VARIANT：{VARIANT!r}（可选 release / probe）")

EXE_NAME = manifest.PROBE_EXE_NAME if IS_PROBE else manifest.EXE_NAME

# ---- 资源（_MEIPASS 内相对路径必须与源码里 importlib.resources 的期望一致）---------
datas: list[tuple[str, str]] = []
for source_relative, destination in manifest.RESOURCE_TREES:
    source_dir = PROJECT_ROOT / source_relative
    if not source_dir.is_dir():
        raise SystemExit(f"缺少需要打包的资源目录：{source_dir}")
    datas.append((str(source_dir), destination))

# rapidocr 的模型/配置：保留 rapidocr/ 包内相对目录（rapidocr 用 __file__ 定位 models/）。
rapidocr_data = collect_data_files("rapidocr")
if not rapidocr_data:
    raise SystemExit("collect_data_files('rapidocr') 没有收集到任何数据文件")
datas += rapidocr_data

# importlib.metadata.version('nte-auction') 读取应用版本（APP_VERSION）。
datas += copy_metadata("nte-auction")

# ---- hidden imports ----------------------------------------------------------
hiddenimports: list[str] = []
hiddenimports += list(manifest.REQUIRED_HIDDENIMPORTS)
hiddenimports += manifest.project_submodules(PROJECT_ROOT)

# ---- Analysis / PYZ / onefile EXE -------------------------------------------
a = Analysis(
    [str(PACKAGING_DIR / manifest.LAUNCHER_FILE)],
    pathex=[str(SRC_DIR), str(PACKAGING_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=list(manifest.EXCLUDED_MODULES),
    noarchive=False,
    optimize=0,
)

# ---- 瘦身：剔除未使用的 Qt 插件链 / ffmpeg / Pillow 可选扩展 -------------------
def _prune_binaries(entries):
    """按 manifest.PRUNED_BINARY_PREFIXES 过滤 a.binaries，并打印被剔除项。"""
    kept = []
    removed = []
    for entry in entries:
        name = str(entry[0]).replace("\\", "/")
        if any(name.startswith(prefix) for prefix in manifest.PRUNED_BINARY_PREFIXES):
            removed.append(name)
        else:
            kept.append(entry)
    print(f"[nte_auction.spec] 瘦身剔除 {len(removed)} 个文件：")
    for name in sorted(removed):
        print(f"    - {name}")
    return kept


a.binaries = _prune_binaries(a.binaries)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=EXE_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
    version=str(PACKAGING_DIR / manifest.VERSION_INFO_FILE),
    uac_admin=not IS_PROBE,
)
