"""P7 冻结态运行目录与自检入口的测试。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.selfcheck import (
    SELFCHECK_REPORT_NAME,
    SelfCheckOutcome,
    ensure_startup_self_check,
    run_self_check,
)


class ApplicationPathsTests(unittest.TestCase):
    def test_dev_uses_cwd_and_application_layout(self) -> None:
        paths = ApplicationPaths.for_application(
            frozen=False, cwd=Path("E:/some/project")
        )
        self.assertEqual(paths.runtime_dir, Path("E:/some/project"))
        self.assertEqual(paths.data_dir, Path("E:/some/project/data"))
        self.assertEqual(
            paths.database_path, Path("E:/some/project/data/auction.sqlite3")
        )
        self.assertEqual(
            paths.ledger_path,
            Path("E:/some/project/data/agent/action_ledger.json"),
        )

    def test_frozen_uses_executable_directory_not_cwd_or_meipass(self) -> None:
        paths = ApplicationPaths.for_application(
            frozen=True,
            executable=Path("E:/dist/妮夏宝贝.exe"),
            cwd=Path("C:/Users/someone/Desktop"),
        )
        self.assertEqual(paths.runtime_dir, Path("E:/dist"))
        self.assertEqual(paths.data_dir, Path("E:/dist/data"))
        self.assertEqual(paths.database_path, Path("E:/dist/data/auction.sqlite3"))
        self.assertEqual(
            paths.ledger_path, Path("E:/dist/data/agent/action_ledger.json")
        )

    def test_application_paths_validation(self) -> None:
        with self.assertRaises(TypeError):
            ApplicationPaths.for_application(frozen="yes")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ApplicationPaths.for_application(cwd="bad")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            ApplicationPaths.for_application(
                frozen=True, executable="bad"  # type: ignore[arg-type]
            )
        with self.assertRaises(TypeError):
            ApplicationPaths.for_runtime_dir("bad")  # type: ignore[arg-type]

    def test_ensure_directories_creates_data_and_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = ApplicationPaths.for_runtime_dir(Path(tmp))
            paths.ensure_directories()
            self.assertTrue(paths.data_dir.is_dir())
            self.assertTrue(paths.ledger_path.parent.is_dir())
            self.assertFalse(paths.database_path.exists())
            self.assertEqual(paths.grid_debug_dir, paths.data_dir / "debug_grid")


class SelfCheckTests(unittest.TestCase):
    def test_self_check_reports_all_checks_and_can_run_ui_offscreen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = ApplicationPaths.for_runtime_dir(Path(tmp))
            outcome = run_self_check(paths, include_ui=True, write_report=True)
            self.assertIsInstance(outcome, SelfCheckOutcome)
            self.assertTrue(outcome.report_path.is_file(), outcome.report.get("errors"))
            payload = json.loads(outcome.report_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["app_version"], "0.1.0")
            self.assertEqual(payload["runtime_dir"], str(paths.runtime_dir))
            self.assertEqual(payload["data_dir"], str(paths.data_dir))
            self.assertEqual(payload["checks"]["vendor_templates"]["template_count"], 227)
            self.assertEqual(payload["checks"]["catalog"]["ok"], True)
            self.assertEqual(payload["checks"]["models"]["catalog_count"], 227)
            self.assertIn("12345", payload["checks"]["ocr"]["detail"])
            self.assertEqual(payload["checks"]["ui"]["tabs"], ["主界面", "自动拍卖", "对局数据"])
            self.assertTrue(payload["checks"]["ui"]["ok"])
            self.assertTrue(payload["checks"]["history_database"]["ok"])
            self.assertEqual(outcome.report, payload)
            self.assertTrue(payload["ok"], payload.get("errors"))
            self.assertEqual(payload["errors"], [])
            self.assertTrue((paths.data_dir / "auction.sqlite3").is_file())
            self.assertFalse((Path.cwd() / "data" / "unexpected_selfcheck_marker").exists())

    def test_ensure_startup_self_check_reuses_matching_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = ApplicationPaths.for_runtime_dir(Path(tmp))
            first = run_self_check(paths, include_ui=False, write_report=True)
            self.assertTrue(first.ok, first.report.get("errors"))
            self.assertEqual(first.report_path.name, SELFCHECK_REPORT_NAME)
            mtime = first.report_path.stat().st_mtime_ns
            second = ensure_startup_self_check(paths)
            self.assertTrue(second.ok)
            self.assertEqual(second.report_path, first.report_path)
            self.assertEqual(second.report_path.stat().st_mtime_ns, mtime)

    def test_ensure_startup_self_check_reruns_on_bad_or_stale_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = ApplicationPaths.for_runtime_dir(Path(tmp))
            report_path = paths.data_dir / "logs" / SELFCHECK_REPORT_NAME
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text("{not-json", encoding="utf-8")
            outcome = ensure_startup_self_check(paths)
            self.assertTrue(outcome.ok, outcome.report.get("errors"))
            payload = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertTrue(payload["ok"])
            # frozen 标志变化也会使旧报告失效并重跑
            payload["frozen"] = True
            report_path.write_text(json.dumps(payload), encoding="utf-8")
            rerun = ensure_startup_self_check(paths)
            self.assertTrue(rerun.ok)
            self.assertFalse(json.loads(report_path.read_text(encoding="utf-8"))["frozen"])

    def test_self_check_output_path_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            paths = ApplicationPaths.for_runtime_dir(Path(tmp))
            output = Path(tmp) / "reports" / "custom-check.json"
            outcome = run_self_check(
                paths, output_path=output, include_ui=False, write_report=True
            )
            self.assertTrue(outcome.ok, outcome.report.get("errors"))
            self.assertEqual(outcome.report_path, output)
            self.assertTrue(output.is_file())
            self.assertFalse((paths.data_dir / "logs" / SELFCHECK_REPORT_NAME).exists())

    def test_self_check_validates_arguments(self) -> None:
        with self.assertRaises(TypeError):
            run_self_check("bad")  # type: ignore[arg-type]
        with tempfile.TemporaryDirectory() as tmp:
            paths = ApplicationPaths.for_runtime_dir(Path(tmp))
            with self.assertRaises(TypeError):
                run_self_check(paths, output_path="bad")  # type: ignore[arg-type]


class EntryArgumentTests(unittest.TestCase):
    def test_parse_entry_flags(self) -> None:
        from nte_auction.ui.entry import _parse_debug_flag, _parse_self_test

        self.assertIsNone(_parse_self_test(["nte-auction.exe"]))
        self.assertIsNone(_parse_self_test(["nte-auction.exe", "--other"]))
        self.assertIsNone(_parse_self_test(["nte-auction.exe", "--debug"]))
        flag = _parse_self_test(["nte-auction.exe", "--self-test"])
        self.assertIsNotNone(flag)
        if flag is not None:
            self.assertEqual(flag, (True, None))
        parsed = _parse_self_test(
            [
                "nte-auction.exe",
                "--self-test",
                "--self-test-output",
                "C:/tmp/report.json",
            ]
        )
        self.assertIsNotNone(parsed)
        if parsed is not None:
            enabled, path = parsed
            self.assertTrue(enabled)
            self.assertEqual(path, Path("C:/tmp/report.json").resolve())
        with self.assertRaisesRegex(ValueError, "不接受参数"):
            _parse_self_test(["nte-auction.exe", "--self-test", "--bogus"])
        with self.assertRaisesRegex(ValueError, "需要一个 JSON"):
            _parse_self_test(["nte-auction.exe", "--self-test", "--self-test-output"])

        # debug 仅由显式 --debug 开启；该参数不传给 QApplication。
        self.assertEqual(_parse_debug_flag(["nte-auction.exe"]), (False, ["nte-auction.exe"]))
        self.assertEqual(
            _parse_debug_flag(["nte-auction.exe", "--debug"]),
            (True, ["nte-auction.exe"]),
        )
        self.assertEqual(
            _parse_debug_flag(["nte-auction.exe", "--debug", "--other"]),
            (True, ["nte-auction.exe", "--other"]),
        )


if __name__ == "__main__":
    unittest.main()
