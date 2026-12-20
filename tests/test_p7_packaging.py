"""P7 Windows 打包：spec/脚本/清单静态约定 + 可选的真实 exe 静态校验与冻结态自检。

常规测试套件不会因为没有构建 exe 而失败：产物相关用例在 exe 不存在时自动 skip。
需要强制检查产物或运行冻结态自检时，显式设置环境变量：

- ``NTE_PACKAGING_REQUIRE_EXE=1``：要求 ``dist\\妮夏宝贝.exe`` 必须存在；
- ``NTE_PACKAGING_EXE=<path>``：改查指定 exe（仍按正式版 requireAdministrator 校验）；
- ``NTE_PACKAGING_RUN_SELFTEST=1``：把 exe 复制到临时目录并从干净 cwd 运行
  ``--self-test``（正式 exe 会按 UAC manifest 提权，交互环境可能弹 UAC 确认框）；
- ``NTE_PACKAGING_SKIP_ARTIFACTS=1``：即使产物存在也跳过产物用例。
"""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest import mock

PROJECT_ROOT: Path = Path(__file__).resolve().parents[1]
PACKAGING_DIR: Path = PROJECT_ROOT / "packaging"
if str(PACKAGING_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGING_DIR))

import build_manifest as manifest  # noqa: E402
import verify_exe  # noqa: E402

EXE_PATH: Path = Path(
    os.environ.get("NTE_PACKAGING_EXE", str(PROJECT_ROOT / "dist" / manifest.EXE_FILENAME))
)
PROBE_EXE_PATH: Path = (
    PROJECT_ROOT / "build" / "probe-dist" / manifest.PROBE_EXE_FILENAME
)


def _read(relative: str) -> str:
    return (PROJECT_ROOT / relative).read_text(encoding="utf-8-sig")


def _built_exe_available() -> bool:
    if os.environ.get("NTE_PACKAGING_SKIP_ARTIFACTS") == "1":
        return False
    return EXE_PATH.is_file()


class PackagingFilesTests(unittest.TestCase):
    """打包所需文件与打包输入清单（无 exe 也运行）。"""

    def test_packaging_files_exist(self) -> None:
        required: tuple[str, ...] = (
            "packaging/nte_auction.spec",
            "packaging/launcher.py",
            "packaging/build_manifest.py",
            "packaging/verify_exe.py",
            "packaging/version_info.txt",
            "packaging/README.md",
            "scripts/build_exe.ps1",
        )
        for relative in required:
            path = PROJECT_ROOT / relative
            self.assertTrue(path.is_file(), f"缺少打包文件：{relative}")
            self.assertGreater(path.stat().st_size, 0, f"打包文件为空：{relative}")

    def test_source_manifest_is_complete(self) -> None:
        problems = manifest.source_problems()
        self.assertEqual(problems, [], f"打包输入不完整：{problems}")
        self.assertEqual(manifest.TEMPLATE_FILE_COUNT, 227)
        self.assertTrue(manifest.template_source_dir().is_dir())

    def test_resource_destinations_match_runtime_importlib_paths(self) -> None:
        destinations = dict(manifest.RESOURCE_TREES)
        self.assertEqual(
            destinations["src/nte_auction/resources"], "nte_auction/resources"
        )
        self.assertEqual(
            destinations["src/nte_auction/perception/vendor/assets"],
            "nte_auction/perception/vendor/assets",
        )
        for relative in manifest.RESOURCE_FILES:
            self.assertTrue(
                (PROJECT_ROOT / "src" / relative).is_file(),
                f"清单中的资源在源码树不存在：src/{relative}",
            )
        self.assertIn(
            "nte_auction/perception/vendor/assets/items_cache.json",
            manifest.RESOURCE_FILES,
        )

    def test_rapidocr_assets_and_lazy_hiddenimports_are_listed(self) -> None:
        onnx_files = [name for name in manifest.RAPIDOCR_FILES if name.endswith(".onnx")]
        self.assertEqual(len(onnx_files), 3)
        self.assertIn("rapidocr/models/PP-OCRv6_det_small.onnx", onnx_files)
        self.assertIn("rapidocr/models/PP-OCRv6_rec_small.onnx", onnx_files)
        self.assertIn("rapidocr/config.yaml", manifest.RAPIDOCR_FILES)
        self.assertIn("rapidocr/default_models.yaml", manifest.RAPIDOCR_FILES)
        # rapidocr 的 RapidOCR 由模块级 __getattr__ 懒加载，静态分析发现不了 rapidocr.main。
        self.assertIn("rapidocr.main", manifest.REQUIRED_HIDDENIMPORTS)
        self.assertIn("rapidocr.inference_engine.onnxruntime.main", manifest.REQUIRED_HIDDENIMPORTS)
        for engine in manifest.RAPIDOCR_OPTIONAL_ENGINE_PREFIXES:
            self.assertIn(engine, manifest.EXCLUDED_MODULES)

    def test_qt_slimming_list_keeps_required_binaries_out_of_pruned_set(self) -> None:
        kept_required: tuple[str, ...] = (
            "PySide6/Qt6Core.dll",
            "PySide6/Qt6Gui.dll",
            "PySide6/Qt6Widgets.dll",
            "PySide6/Qt6Network.dll",
            "PySide6/plugins/platforms/qwindows.dll",
            "PySide6/plugins/platforms/qoffscreen.dll",
        )
        for kept in kept_required:
            self.assertFalse(
                any(kept.startswith(prefix) for prefix in manifest.PRUNED_BINARY_PREFIXES),
                f"必备文件被误列进瘦身剔除清单：{kept}",
            )
        for fragment in ("QtWebEngine", "Qt6Quick", "Qt6Pdf", "opencv_videoio_ffmpeg"):
            self.assertIn(fragment, manifest.FORBIDDEN_ARCHIVE_FRAGMENTS)
        self.assertNotIn("PySide6.QtNetwork", manifest.EXCLUDED_MODULES)

    def test_project_submodules_include_entry_and_p7_modules(self) -> None:
        modules = set(manifest.project_submodules())
        self.assertIn("nte_auction.__main__", modules)
        self.assertIn("nte_auction.ui.entry", modules)
        self.assertIn("nte_auction.app.selfcheck", modules)

    def test_missing_source_tree_is_reported(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            problems = manifest.source_problems(Path(directory))
        self.assertTrue(any("缺少资源目录" in item for item in problems))
        self.assertTrue(any("模板" in item for item in problems))


class SpecAndScriptTests(unittest.TestCase):
    """spec / 启动器 / 构建脚本 / 版本资源 / 文档的静态约定。"""

    def test_spec_is_onefile_windowed_uac_admin(self) -> None:
        spec = _read("packaging/nte_auction.spec")
        self.assertIn("Analysis(", spec)
        self.assertIn("EXE(", spec)
        self.assertIn("console=False", spec)
        self.assertIn("uac_admin=not IS_PROBE", spec)
        self.assertIn("version=str(PACKAGING_DIR / manifest.VERSION_INFO_FILE)", spec)
        self.assertIn("collect_data_files(\"rapidocr\")", spec)
        self.assertIn("copy_metadata(\"nte-auction\")", spec)
        self.assertIn("manifest.RESOURCE_TREES", spec)
        self.assertIn("_prune_binaries(a.binaries)", spec)
        # onefile：EXE 直接收 a.binaries/a.datas，没有 onedir 的 COLLECT 段。
        self.assertNotIn("COLLECT(", spec)
        self.assertNotIn("exclude_binaries=True", spec)

    def test_spec_honours_probe_variant_without_uac_admin(self) -> None:
        spec = _read("packaging/nte_auction.spec")
        self.assertIn("NTE_PACKAGE_VARIANT", spec)
        self.assertIn("IS_PROBE", spec)
        self.assertIn("manifest.PROBE_EXE_NAME if IS_PROBE else manifest.EXE_NAME", spec)

    def test_version_info_matches_pyproject(self) -> None:
        with (PROJECT_ROOT / "pyproject.toml").open("rb") as handle:
            pyproject = tomllib.load(handle)
        project_version = pyproject["project"]["version"]
        self.assertEqual(manifest.VERSION, project_version)
        version_text = _read("packaging/version_info.txt")
        numbers = tuple(int(part) for part in project_version.split(".")[:4])
        while len(numbers) < 4:
            numbers += (0,)
        self.assertIn(f"filevers={numbers}", version_text)
        self.assertIn(f"prodvers={numbers}", version_text)
        self.assertIn("StringStruct('ProductName', '妮夏宝贝')", version_text)
        self.assertIn("StringStruct('OriginalFilename', '妮夏宝贝.exe')", version_text)

    def test_launcher_delegates_to_nte_auction_main(self) -> None:
        launcher_source = _read("packaging/launcher.py")
        self.assertIn("from nte_auction.__main__ import main as app_main", launcher_source)
        self.assertIn("int(app_main() or 0)", launcher_source)

        import importlib

        launcher_path = PACKAGING_DIR / "launcher.py"
        spec = spec_from_file_location("_nte_packaging_launcher_test", launcher_path)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        launcher = module_from_spec(spec)
        spec.loader.exec_module(launcher)
        nte_main_module = importlib.import_module("nte_auction.__main__")
        with mock.patch.object(nte_main_module, "main", return_value=7) as patched:
            self.assertEqual(launcher.main(), 7)
            patched.assert_called_once_with()
        with mock.patch.object(nte_main_module, "main", side_effect=SystemExit(5)):
            self.assertEqual(launcher.main(), 5)
        with mock.patch.object(nte_main_module, "main", return_value=0):
            self.assertEqual(launcher.main(), 0)

    def test_build_script_is_repeatable_and_utf8_bom(self) -> None:
        raw = (PROJECT_ROOT / "scripts" / "build_exe.ps1").read_bytes()
        self.assertEqual(raw[:3], b"\xef\xbb\xbf", "PowerShell 5.1 需要 UTF-8 BOM 才能正确读中文")
        script = raw.decode("utf-8-sig")
        for needle in (
            "packaging\\nte_auction.spec",
            "packaging\\build_manifest.py",
            "packaging\\verify_exe.py",
            "\"--noconfirm\"",
            "\"--clean\"",
            "NTE_PACKAGE_VARIANT",
            "pyinstaller>=6.0",
            "--run-self-test",
            "--expect-admin",
        ):
            self.assertIn(needle, script, f"build_exe.ps1 缺少：{needle}")

    def test_readme_documents_runtime_contract(self) -> None:
        readme = _read("packaging/README.md")
        for needle in (
            "dist\\data",
            "妮夏宝贝.exe",
            "--self-test",
            "requireAdministrator",
            "Windows 10/11 x64",
            "首次启动",
            "scripts\\build_exe.ps1",
            "-Probe",
            "data\\auction.sqlite3",
            "selfcheck.json",
        ):
            self.assertIn(needle, readme, f"packaging/README.md 未说明：{needle}")

    def test_verify_helper_check_shapes(self) -> None:
        ok, failed = verify_exe._all_checks_true(
            {"a": {"ok": True}, "b": {"ok": False}, "c": True}
        )
        self.assertFalse(ok)
        self.assertEqual(failed, ["b"])
        ok, failed = verify_exe._all_checks_true({"a": {"ok": True}, "b": True})
        self.assertTrue(ok)
        self.assertEqual(failed, [])
        ok, _failed = verify_exe._all_checks_true([{"name": "ui", "ok": True}])
        self.assertTrue(ok)


class RequiredExeTests(unittest.TestCase):
    def test_required_exe_exists_when_requested(self) -> None:
        if os.environ.get("NTE_PACKAGING_REQUIRE_EXE") != "1":
            self.skipTest("未设置 NTE_PACKAGING_REQUIRE_EXE=1；构建产物存在性由构建脚本保证")
        self.assertTrue(EXE_PATH.is_file(), f"要求产物存在但未找到：{EXE_PATH}")
        self.assertGreater(EXE_PATH.stat().st_size, 50 * 1024 * 1024)


@unittest.skipUnless(_built_exe_available(), "未构建 dist exe（或设置了 NTE_PACKAGING_SKIP_ARTIFACTS=1）")
class BuiltExeTests(unittest.TestCase):
    """真实 exe 的静态校验；只读文件，不启动进程。"""

    @classmethod
    def setUpClass(cls) -> None:
        try:
            import pefile  # noqa: F401
            from PyInstaller.archive.readers import CArchiveReader  # noqa: F401
        except ImportError as exc:  # pragma: no cover - 仅缺 dev 依赖时
            raise unittest.SkipTest(f"缺少 pefile/PyInstaller，跳过产物校验：{exc}")

    def test_static_inspection_passes(self) -> None:
        report = verify_exe.inspect_exe(EXE_PATH, expect_admin=True)
        errors = report["errors"]
        self.assertTrue(report["ok"], "静态校验失败：\n" + "\n".join(str(e) for e in errors))
        self.assertEqual(report["manifest_level"], "requireAdministrator")
        self.assertEqual(report["subsystem"], 2)
        self.assertEqual(report["machine"], "0x8664")
        self.assertEqual(report["template_count"], manifest.TEMPLATE_FILE_COUNT)
        self.assertEqual(
            report["version_info"].get("ProductName"), manifest.EXE_NAME
        )
        self.assertTrue(
            report["version_info"].get("FileVersion", "").startswith(manifest.VERSION)
        )
        self.assertGreaterEqual(report["size_bytes"], 80 * 1024 * 1024)
        self.assertGreater(report["archive_entry_count"], 300)

    def test_exe_is_newer_than_packaging_spec(self) -> None:
        if os.environ.get("NTE_PACKAGING_REQUIRE_EXE") != "1":
            self.skipTest("仅在显式校验产物（NTE_PACKAGING_REQUIRE_EXE=1）时检查源码/产物新旧关系")
        exe_mtime = EXE_PATH.stat().st_mtime
        for relative in (
            "packaging/nte_auction.spec",
            "packaging/launcher.py",
            "packaging/build_manifest.py",
            "src/nte_auction/__main__.py",
            "src/nte_auction/ui/entry.py",
        ):
            source_mtime = (PROJECT_ROOT / relative).stat().st_mtime
            self.assertGreaterEqual(
                exe_mtime + 1.0,
                source_mtime,
                f"{relative} 比 exe 新，需要重新构建（scripts/build_exe.ps1）",
            )

    def test_frozen_self_test_from_clean_cwd(self) -> None:
        if os.environ.get("NTE_PACKAGING_RUN_SELFTEST") != "1":
            self.skipTest(
                "设 NTE_PACKAGING_RUN_SELFTEST=1 才启动 exe（会按 UAC manifest 提权，可能弹确认框）"
            )
        report = verify_exe.run_self_test(EXE_PATH, timeout_seconds=300.0)
        self.assertTrue(
            report["ok"],
            "冻结态 --self-test 失败：\n"
            + json.dumps(report, ensure_ascii=False, indent=2)[:6000],
        )
        payload = report["payload"]
        self.assertEqual(report["exit_code"], 0)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["frozen"])
        self.assertEqual(payload.get("app_version"), manifest.VERSION)
        self.assertEqual(
            Path(payload["runtime_dir"]).resolve(), Path(report["temp_root"]).resolve() / "app"
        )
        self.assertEqual(
            Path(payload["data_dir"]).resolve(),
            Path(report["temp_root"]).resolve() / "app" / "data",
        )
        self.assertEqual(
            Path(payload["database_path"]).resolve(),
            Path(report["temp_root"]).resolve() / "app" / "data" / "auction.sqlite3",
        )
        self.assertEqual(report["checks"].get("cwd_untouched"), "启动 cwd 下未产生 data/")
        self.assertTrue(report["checks"].get("data_beside_exe"))
        for key in verify_exe.REQUIRED_SELFCHECK_KEYS:
            self.assertTrue(
                payload["checks"][key]["ok"],
                f"冻结态自检项未通过：{key} -> {payload['checks'].get(key)}",
            )
        self.assertLess(report["elapsed_seconds"], 180.0)


if __name__ == "__main__":
    unittest.main()
