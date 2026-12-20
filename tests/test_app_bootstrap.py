"""P6 应用装配：运行路径、离线服务、历史筛选项与版本信息。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nte_auction.app.bootstrap import (
    AppServices,
    build_history_options,
    build_services,
)
from nte_auction.app.history import HistoryFilterDraft, HistoryPageResult
from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.version import APP_NAME, APP_VERSION
from nte_auction.storage import SqliteGameStore


class ApplicationPathsTests(unittest.TestCase):
    def test_paths_are_derived_from_runtime_dir(self) -> None:
        runtime: Path = Path(tempfile.gettempdir()) / "nte-auction-path-test"
        paths: ApplicationPaths = ApplicationPaths.for_runtime_dir(runtime)
        self.assertEqual(paths.runtime_dir, runtime)
        self.assertEqual(paths.data_dir, runtime / "data")
        self.assertEqual(paths.database_path, runtime / "data" / "auction.sqlite3")
        self.assertEqual(
            paths.ledger_path,
            runtime / "data" / "agent" / "action_ledger.json",
        )
        paths.ensure_directories()
        self.assertTrue(paths.data_dir.is_dir())
        self.assertTrue(paths.ledger_path.parent.is_dir())

    def test_version_metadata_is_available(self) -> None:
        self.assertTrue(APP_NAME)
        self.assertTrue(APP_VERSION.strip())
        self.assertRegex(APP_VERSION, r"^\d+\.\d+\.\d+")


class BootstrapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ModelCatalog.load_default()

    def test_build_history_options_from_explicit_catalog(self) -> None:
        options = build_history_options(self.catalog)
        self.assertEqual(
            [option.value for option in options.valuation_models],
            ["single_cell_average"],
        )
        self.assertIn("单格均价基线模型", options.valuation_models[0].label)
        self.assertEqual(
            [option.value for option in options.valuation_configs],
            ["standard", "conservative", "aggressive"],
        )
        self.assertEqual(
            [option.label for option in options.valuation_configs],
            ["标准型（standard）", "保守型（conservative）", "激进型（aggressive）"],
        )
        self.assertEqual(
            [option.value for option in options.bidding_models], ["simple_linear"]
        )
        self.assertIn("线性出价模型", options.bidding_models[0].label)

    def test_build_services_opens_temp_store_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            paths: ApplicationPaths = ApplicationPaths.for_runtime_dir(
                Path(directory)
            )
            services: AppServices = build_services(paths)
            try:
                self.assertIsInstance(services.store, SqliteGameStore)
                self.assertTrue(paths.database_path.is_file())
                self.assertEqual(services.store.schema_version, 1)
                self.assertEqual(services.store.database_path, paths.database_path)
                self.assertEqual(services.history.catalog, services.catalog.catalog)
                self.assertEqual(
                    services.history_options,
                    build_history_options(services.catalog),
                )
                self.assertTrue(paths.ledger_path.parent.is_dir())
                result: HistoryPageResult = services.history.query(
                    HistoryFilterDraft.empty(),
                    page_index=0,
                    page_size=20,
                )
                self.assertEqual(result.page.total, 0)
                self.assertEqual(result.page.items, ())
                self.assertEqual(result.occurrences, ())
            finally:
                services.close()
            self.assertTrue(services.store.is_closed)
            services.close()  # 幂等

if __name__ == "__main__":
    unittest.main()
