"""P7 首次启动自检与 ``--self-test`` 无窗口自检。

检查项：资源/模型/权重装配、vendor 模板、OCR 引擎（生成图识别）、数据目录可写、
历史库打开/迁移、Qt 离屏主窗口；游戏窗口与管理员权限只作信息记录，不作为
无窗口自检的失败条件（自检不强求游戏正在运行）。自检只读运行期数据目录中
的临时文件与既有历史库，不发送任何鼠标/键盘输入。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from nte_auction.agent.layout import CALIBRATION_VERSION
from nte_auction.app.assembly import assemble_models
from nte_auction.app.bootstrap import AppServices, build_services
from nte_auction.app.live_platform import is_process_elevated
from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.run_worker import AutoRunWorker
from nte_auction.app.version import APP_VERSION
from nte_auction.common.log import get_logger
from nte_auction.perception.catalog_bridge import (
    VENDOR_TEMPLATES_DIR,
    LegacyCatalogBridge,
)
from nte_auction.perception.ocr import RapidOcrReader
from nte_auction.perception.window import find_game_window

_LOGGER = get_logger("app.selfcheck")
SELFCHECK_REPORT_NAME: str = "selfcheck.json"
_OCR_DIGITS_RE: re.Pattern[str] = re.compile(r"\D+")

type JsonValue = (
    None
    | bool
    | int
    | float
    | str
    | list[JsonValue]
    | dict[str, JsonValue]
)


@dataclass(frozen=True, slots=True)
class SelfCheckOutcome:
    """一次自检的结果与报告位置。"""

    ok: bool
    report: dict[str, JsonValue]
    report_path: Path


def _check_ok(report: dict[str, JsonValue], name: str, detail: str) -> None:
    checks: dict[str, JsonValue] = report["checks"]  # type: ignore[assignment]
    checks[name] = {"ok": True, "detail": detail}


def _check_fail(
    report: dict[str, JsonValue], name: str, detail: str
) -> None:
    checks: dict[str, JsonValue] = report["checks"]  # type: ignore[assignment]
    checks[name] = {"ok": False, "detail": detail}
    errors: list[JsonValue] = report["errors"]  # type: ignore[assignment]
    errors.append(f"{name}: {detail}")


def _ocr_smoke_image() -> Image.Image:
    image: Image.Image = Image.new("RGB", (640, 160), (255, 255, 255))
    draw: ImageDraw.ImageDraw = ImageDraw.Draw(image)
    font_path: Path = Path("C:/Windows/Fonts/arial.ttf")
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont
    try:
        font = ImageFont.truetype(str(font_path), 72)
    except OSError:
        font = ImageFont.load_default()
    draw.text((40, 35), "12345", font=font, fill=(0, 0, 0))
    return image


def _run_ocr_check(report: dict[str, JsonValue]) -> None:
    started: float = time.monotonic()
    try:
        tokens = RapidOcrReader().read_image(_ocr_smoke_image())
    except Exception as exc:
        _check_fail(
            report, "ocr", f"OCR 初始化/识别失败：{type(exc).__name__}: {exc}"
        )
        return
    texts: list[str] = [token.text for token in tokens]
    digits: str = _OCR_DIGITS_RE.sub("", "".join(texts))
    elapsed: float = round(time.monotonic() - started, 2)
    checks: dict[str, JsonValue] = report["checks"]  # type: ignore[assignment]
    checks["ocr"] = {
        "ok": "12345" in digits,
        "detail": f"生成图 '12345' 识别 texts={texts!r} digits={digits!r}，{elapsed}s",
        "elapsed_seconds": elapsed,
        "token_count": len(tokens),
    }
    if "12345" not in digits:
        errors: list[JsonValue] = report["errors"]  # type: ignore[assignment]
        errors.append(f"ocr: 生成图未识别出 12345（texts={texts!r}）")


def _run_catalog_checks(catalog: ModelCatalog, report: dict[str, JsonValue]) -> None:
    try:
        valuation = catalog.valuation_models[0]
        bidding = catalog.bidding_models[0]
        assembly = assemble_models(
            catalog,
            valuation_model_id=valuation.model_id,
            valuation_config=valuation.default_config_name,
            bidding_model_id=bidding.model_id,
            bidding_settings=bidding.default_settings,
        )
        checks: dict[str, JsonValue] = report["checks"]  # type: ignore[assignment]
        checks["models"] = {
            "ok": True,
            "detail": (
                f"{valuation.model_id}/{valuation.default_config_name} + "
                f"{bidding.model_id} 已从实际模型装配；"
                f"图鉴 {len(catalog.catalog.items)} 件，权重摘要 {assembly.provenance.weights_digest[:12]}…"
            ),
            "catalog_count": len(catalog.catalog.items),
            "calibration_version": CALIBRATION_VERSION,
            "layout_version": assembly.provenance.layout_version,
        }
    except Exception as exc:
        _check_fail(report, "models", f"模型/权重装配失败：{type(exc).__name__}: {exc}")


def _run_vendor_checks(report: dict[str, JsonValue]) -> None:
    try:
        templates: list[Path] = sorted(
            path for path in VENDOR_TEMPLATES_DIR.rglob("*.png") if path.is_file()
        )
        bridge = LegacyCatalogBridge.load_default()
        checks: dict[str, JsonValue] = report["checks"]  # type: ignore[assignment]
        checks["vendor_templates"] = {
            "ok": len(templates) == 227,
            "detail": f"vendor 模板 {len(templates)} 张；图鉴桥 {bridge.catalog_size} 件",
            "template_count": len(templates),
            "catalog_size": bridge.catalog_size,
        }
        if len(templates) != 227:
            errors: list[JsonValue] = report["errors"]  # type: ignore[assignment]
            errors.append(f"vendor_templates: 期望 227 张模板，实际 {len(templates)}")
    except Exception as exc:
        _check_fail(
            report, "vendor_templates", f"vendor 模板/图鉴桥加载失败：{type(exc).__name__}: {exc}"
        )


def _run_paths_check(paths: ApplicationPaths, report: dict[str, JsonValue]) -> None:
    probe: Path = paths.data_dir / f".selfcheck-{os.getpid()}.tmp"
    try:
        paths.ensure_directories()
        probe.write_text("selfcheck", encoding="utf-8")
        content: str = probe.read_text(encoding="utf-8")
        probe.unlink(missing_ok=True)
        if content != "selfcheck":
            raise OSError("临时文件内容回读不一致")
        _check_ok(report, "data_writable", f"运行期数据目录可写：{paths.data_dir}")
    except Exception as exc:
        _check_fail(
            report,
            "data_writable",
            f"运行期数据目录不可写 {paths.data_dir}：{type(exc).__name__}: {exc}",
        )


def _run_game_probe(report: dict[str, JsonValue]) -> None:
    checks: dict[str, JsonValue] = report["checks"]  # type: ignore[assignment]
    info: dict[str, JsonValue] = {
        "ok": True,
        "elevated": bool(is_process_elevated()),
    }
    try:
        window = find_game_window()
    except Exception as exc:
        info["window_found"] = False
        info["detail"] = f"窗口探测异常（不影响离屏自检）：{type(exc).__name__}: {exc}"
    else:
        info["window_found"] = window is not None
        if window is not None:
            info["minimized"] = window.minimized
            info["foreground"] = window.foreground
            info["client_size"] = (
                f"{window.client_rect.width}×{window.client_rect.height}"
            )
            info["detail"] = (
                f"游戏窗口已找到：{window.client_rect.width}×{window.client_rect.height}，"
                f"minimized={window.minimized}，foreground={window.foreground}"
            )
        else:
            info["detail"] = "当前未找到异环游戏窗口（不影响离屏自检）"
    checks["game_environment"] = info


def _run_ui_check(
    paths: ApplicationPaths,
    report: dict[str, JsonValue],
) -> None:
    old_platform: str | None = os.environ.get("QT_QPA_PLATFORM")
    created_app: bool = False
    app = None
    window = None
    worker = None
    services: AppServices | None = None
    try:
        if old_platform is None:
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication, QPushButton

        from nte_auction.ui.main_window import MainWindow
        from nte_auction.ui.theme import apply_theme

        existing = QApplication.instance()
        if existing is None:
            app = QApplication(["nte-auction-selfcheck"])
            apply_theme(app)
            created_app = True
        else:
            app = existing
        services = build_services(paths)
        worker = AutoRunWorker(None)
        window = MainWindow(
            paths=paths,
            catalog=services.catalog,
            history_service=services.history,
            history_options=services.history_options,
            worker=worker,
            runtime_ready=True,
        )
        app.processEvents()
        tabs: tuple[str, ...] = tuple(
            window.tabs.tabText(index) for index in range(window.tabs.count())
        )
        buttons_ok: bool = (
            window.auto_page.findChild(QPushButton, "auto_start_button") is not None
            and window.auto_page.findChild(QPushButton, "auto_stop_button") is not None
        )
        checks: dict[str, JsonValue] = report["checks"]  # type: ignore[assignment]
        checks["ui"] = {
            "ok": tabs == ("主界面", "自动拍卖", "对局数据") and buttons_ok,
            "detail": f"离屏主窗口已创建；tabs={list(tabs)}；start/stop 按钮存在={buttons_ok}",
            "tabs": list(tabs),
        }
        if tabs != ("主界面", "自动拍卖", "对局数据") or not buttons_ok:
            errors: list[JsonValue] = report["errors"]  # type: ignore[assignment]
            errors.append("ui: 主窗口标签或关键按钮不完整")
    except Exception as exc:
        _check_fail(report, "ui", f"离屏 UI 创建失败：{type(exc).__name__}: {exc}")
    finally:
        try:
            if window is not None:
                window.close()
                window.deleteLater()
            if worker is not None:
                worker.close(timeout=1.0)
            if app is not None:
                app.processEvents()
            if services is not None:
                services.close()
        except Exception:
            _LOGGER.exception("清理离屏自检资源失败")
        if created_app and app is not None:
            app.quit()
        if old_platform is None:
            os.environ.pop("QT_QPA_PLATFORM", None)
        else:
            os.environ["QT_QPA_PLATFORM"] = old_platform


def _write_report(path: Path, report: dict[str, JsonValue]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp: Path = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temp.replace(path)


def run_self_check(
    paths: ApplicationPaths,
    *,
    output_path: Path | None = None,
    include_ui: bool = False,
    write_report: bool = True,
) -> SelfCheckOutcome:
    """运行自检并尽量写出 JSON 报告；不触发真实自动拍卖。"""
    if not isinstance(paths, ApplicationPaths):
        raise TypeError("paths 必须是 ApplicationPaths")
    if output_path is not None and not isinstance(output_path, Path):
        raise TypeError("output_path 必须是 Path 或 None")
    default_path: Path = paths.data_dir / "logs" / SELFCHECK_REPORT_NAME
    report_path: Path = output_path if output_path is not None else default_path
    report: dict[str, JsonValue] = {
        "ok": False,
        "app_version": APP_VERSION,
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "runtime_dir": str(paths.runtime_dir),
        "data_dir": str(paths.data_dir),
        "database_path": str(paths.database_path),
        "calibration_version": CALIBRATION_VERSION,
        "checks": {},
        "errors": [],
    }
    _run_paths_check(paths, report)
    _run_game_probe(report)
    try:
        catalog: ModelCatalog = ModelCatalog.load_default()
        _check_ok(
            report,
            "catalog",
            f"图鉴与模型目录已加载：{len(catalog.catalog.items)} 件",
        )
        _run_catalog_checks(catalog, report)
        from nte_auction.common.resources import read_resource_text

        version_text: str = read_resource_text("models/valuation/configs/standard.json")
        _check_ok(report, "resources", f"资源读取正常（standard.json {len(version_text)} 字符）")
    except Exception as exc:
        _check_fail(report, "catalog", f"图鉴/模型目录加载失败：{type(exc).__name__}: {exc}")
    _run_vendor_checks(report)
    _run_ocr_check(report)
    try:
        services: AppServices = build_services(paths)
        services.close()
        _check_ok(report, "history_database", f"历史库打开/迁移正常：{paths.database_path}")
    except Exception as exc:
        _check_fail(
            report, "history_database", f"历史库打开/迁移失败：{type(exc).__name__}: {exc}"
        )
    if include_ui:
        _run_ui_check(paths, report)
    errors: list[JsonValue] = report["errors"]  # type: ignore[assignment]
    report["ok"] = len(errors) == 0
    write_error: str | None = None
    if write_report:
        try:
            _write_report(report_path, report)
        except Exception as exc:
            write_error = f"写自检报告失败 {report_path}：{type(exc).__name__}: {exc}"
            report["ok"] = False
            errors.append(f"report_write: {write_error}")
    return SelfCheckOutcome(
        ok=bool(report["ok"]),
        report=report,
        report_path=report_path,
    )


def ensure_startup_self_check(paths: ApplicationPaths) -> SelfCheckOutcome:
    """正常启动时：报告缺失/版本变化/上次失败才重新做轻量自检（不建 UI）。"""
    default_path: Path = paths.data_dir / "logs" / SELFCHECK_REPORT_NAME
    if default_path.is_file():
        try:
            loaded = json.loads(default_path.read_text(encoding="utf-8"))
            if (
                isinstance(loaded, dict)
                and loaded.get("ok") is True
                and loaded.get("app_version") == APP_VERSION
                and loaded.get("frozen") == bool(getattr(sys, "frozen", False))
                and loaded.get("runtime_dir") == str(paths.runtime_dir)
            ):
                return SelfCheckOutcome(
                    True,
                    loaded,  # type: ignore[arg-type]
                    default_path,
                )
        except Exception:
            _LOGGER.warning("已有自检报告无法读取，将重新自检：%s", default_path)
    outcome: SelfCheckOutcome = run_self_check(
        paths, include_ui=False, write_report=True
    )
    _LOGGER.info("首次/失效自检完成：ok=%s report=%s", outcome.ok, outcome.report_path)
    return outcome


__all__: list[str] = [
    "SELFCHECK_REPORT_NAME",
    "SelfCheckOutcome",
    "ensure_startup_self_check",
    "run_self_check",
]
