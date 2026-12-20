"""P7 打包产物校验：PE/UAC/版本信息、onefile 归档清单与冻结态 ``--self-test``。

静态部分只读 exe 文件（``pefile`` + PyInstaller 自带的 ``CArchiveReader``），不启动进程：

    .venv\\Scripts\\python.exe packaging\\verify_exe.py dist\\妮夏宝贝.exe --expect-admin

加上 ``--run-self-test`` 后还会把 exe 复制到全新的临时目录、从另一个空 cwd 启动
``exe --self-test --self-test-output <json>``，核对退出码、自检 JSON、``data/`` 落点
与启动耗时。启动走 ``ShellExecuteExW``，所以能正确触发 UAC manifest（非提权探针
则直接以当前权限运行）；交互式确认 UAC 时可能弹确认框。

脚本退出码 0 = 全部通过；1 = 有失败项；2 = 用法/依赖缺失。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

PACKAGING_DIR: Path = Path(__file__).resolve().parent
if str(PACKAGING_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGING_DIR))

import build_manifest as manifest  # noqa: E402

# 归档里必须存在的二进制/扩展（onefile 解包后由 bootloader 加载）。
REQUIRED_BINARY_SUFFIXES: tuple[str, ...] = (
    "python314.dll",
    "PySide6/Qt6Core.dll",
    "PySide6/Qt6Gui.dll",
    "PySide6/Qt6Widgets.dll",
    "PySide6/plugins/platforms/qwindows.dll",
    "onnxruntime/capi/onnxruntime.dll",
)
# 只做“存在任意一项即可”的组件探测（不同 PyInstaller 版本落点可能差一层目录）。
REQUIRED_BINARY_PROBES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("opencv(cv2) 扩展", ("cv2/cv2",)),
    ("Pillow 图像扩展", ("PIL/_imaging.",)),
    ("numpy 核心", ("numpy/_core/_multiarray_umath.", "numpy/core/_multiarray_umath.")),
)
# 自检 JSON 必须包含的 checks 项（见 src/nte_auction/app/selfcheck.py）。
REQUIRED_SELFCHECK_KEYS: tuple[str, ...] = (
    "data_writable",
    "game_environment",
    "catalog",
    "models",
    "resources",
    "vendor_templates",
    "ocr",
    "history_database",
    "ui",
)


def _normalize_names(names: list[str]) -> set[str]:
    return {name.replace("\\", "/") for name in names}


def _read_resource_blobs(pe: Any, type_id: int) -> list[bytes]:
    """读取 PE 资源表里某一类资源的全部字节块（RT_MANIFEST=24，RT_VERSION=16）。"""
    blobs: list[bytes] = []
    root = getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None)
    if root is None:
        return blobs
    for type_entry in root.entries:
        if type_entry.id != type_id:
            continue
        for name_entry in type_entry.directory.entries:
            for lang_entry in name_entry.directory.entries:
                data_entry = lang_entry.data
                start = pe.get_offset_from_rva(data_entry.struct.OffsetToData)
                blobs.append(pe.__data__[start : start + data_entry.struct.Size])
    return blobs


def _read_version_strings(pe: Any) -> dict[str, str]:
    """解析 RT_VERSION 的 StringFileInfo；没有版本资源时返回空 dict。"""
    root = getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None)
    if root is None:
        return {}
    for type_entry in root.entries:
        if type_entry.id != 16:
            continue
        for name_entry in type_entry.directory.entries:
            for lang_entry in name_entry.directory.entries:
                try:
                    pe.parse_version_information(lang_entry.data.struct)
                except Exception:
                    continue
    strings: dict[str, str] = {}
    for file_info in getattr(pe, "FileInfo", None) or []:
        for entry in file_info:
            for table in getattr(entry, "StringTable", None) or []:
                for key, value in table.entries.items():
                    strings[key.decode("utf-8", "replace")] = value.decode(
                        "utf-8", "replace"
                    )
    return strings


def _archive_names(exe_path: Path) -> list[str]:
    from PyInstaller.archive.readers import CArchiveReader

    reader = CArchiveReader(str(exe_path))
    return [str(name) for name in reader.toc.keys()]


def inspect_exe(exe_path: Path, *, expect_admin: bool | None = None) -> dict[str, Any]:
    """静态检查 exe；返回 JSON 可序列化的报告（``ok``/``errors``/``checks``）。"""
    import pefile

    exe_path = Path(exe_path)
    report: dict[str, Any] = {
        "exe": str(exe_path),
        "ok": False,
        "errors": [],
        "warnings": [],
        "checks": {},
    }
    errors: list[str] = report["errors"]
    warnings: list[str] = report["warnings"]
    checks: dict[str, str] = report["checks"]

    if not exe_path.is_file():
        errors.append(f"找不到 exe：{exe_path}")
        return report
    size_bytes = exe_path.stat().st_size
    report["size_bytes"] = size_bytes
    report["size_mb"] = round(size_bytes / (1024 * 1024), 2)

    try:
        pe = pefile.PE(str(exe_path), fast_load=False)
    except Exception as exc:
        errors.append(f"无法解析 PE 文件：{type(exc).__name__}: {exc}")
        return report
    machine = int(pe.FILE_HEADER.Machine)
    subsystem = int(pe.OPTIONAL_HEADER.Subsystem)
    report["machine"] = hex(machine)
    report["subsystem"] = subsystem
    if machine != 0x8664:
        errors.append(f"不是 x64 PE（Machine={hex(machine)}）")
    else:
        checks["pe_x64"] = "Machine=0x8664"
    if subsystem != 2:  # IMAGE_SUBSYSTEM_WINDOWS_GUI
        errors.append(f"不是 windowed GUI 子系统（Subsystem={subsystem}，期望 2）")
    else:
        checks["windowed_subsystem"] = "IMAGE_SUBSYSTEM_WINDOWS_GUI"

    # ---- UAC manifest ----
    manifest_text = ""
    for blob in _read_resource_blobs(pe, 24):
        manifest_text += blob.decode("utf-8", "replace")
    match = re.search(r'requestedExecutionLevel[^>]*level="([^"]+)"', manifest_text)
    level = match.group(1) if match else None
    report["manifest_level"] = level
    if level is None:
        errors.append("未找到 requestedExecutionLevel（缺少 UAC manifest）")
    elif expect_admin is True and level != "requireAdministrator":
        errors.append(f"UAC manifest 级别为 {level!r}，期望 requireAdministrator")
    elif expect_admin is False and level == "requireAdministrator":
        errors.append("探针变体不应带 requireAdministrator manifest")
    else:
        checks["uac_manifest"] = f"requestedExecutionLevel={level}"

    # ---- 版本资源 ----
    version_strings = _read_version_strings(pe)
    report["version_info"] = version_strings
    if not version_strings:
        errors.append("缺少 RT_VERSION 版本信息")
    else:
        product = version_strings.get("ProductName", "")
        file_version = version_strings.get("FileVersion", "")
        if product != manifest.EXE_NAME:
            errors.append(f"ProductName={product!r}，期望 {manifest.EXE_NAME!r}")
        if not file_version.startswith(manifest.VERSION):
            errors.append(
                f"FileVersion={file_version!r}，期望以 {manifest.VERSION!r} 开头"
            )
        if product == manifest.EXE_NAME and file_version.startswith(manifest.VERSION):
            checks["version_info"] = (
                f"ProductName={product}; FileVersion={file_version}; "
                f"FileDescription={version_strings.get('FileDescription', '')}"
            )

    # ---- onefile 归档 ----
    try:
        names = _archive_names(exe_path)
    except Exception as exc:  # pragma: no cover - 归档损坏时才会走到
        errors.append(f"读取 PyInstaller 归档失败：{type(exc).__name__}: {exc}")
        return report
    normalized = _normalize_names(names)
    report["archive_entry_count"] = len(normalized)

    missing_resources = [name for name in manifest.RESOURCE_FILES if name not in normalized]
    if missing_resources:
        errors.append(f"归档缺少应用资源：{missing_resources}")
    else:
        checks["app_resources"] = f"{len(manifest.RESOURCE_FILES)} 个关键资源文件均在归档中"

    template_names = [
        name
        for name in normalized
        if name.startswith(manifest.TEMPLATE_DIR) and name.endswith(manifest.TEMPLATE_SUFFIX)
    ]
    report["template_count"] = len(template_names)
    if len(template_names) != manifest.TEMPLATE_FILE_COUNT:
        errors.append(
            f"归档模板数量 {len(template_names)}，期望 {manifest.TEMPLATE_FILE_COUNT}"
        )
    else:
        checks["templates"] = f"{len(template_names)} 张 1080p 模板"

    missing_rapidocr = [name for name in manifest.RAPIDOCR_FILES if name not in normalized]
    if missing_rapidocr:
        errors.append(f"归档缺少 rapidocr 模型/配置：{missing_rapidocr}")
    else:
        checks["rapidocr_assets"] = "config/default_models/3 个 onnx 模型均在归档中"

    missing_binaries = [name for name in REQUIRED_BINARY_SUFFIXES if name not in normalized]
    if missing_binaries:
        errors.append(f"归档缺少运行库：{missing_binaries}")
    else:
        checks["runtime_binaries"] = (
            "python314.dll + Qt6Core/Gui/Widgets + qwindows 平台插件 + onnxruntime.dll"
        )
    for label, candidates in REQUIRED_BINARY_PROBES:
        if any(name.startswith(candidates) for name in normalized):
            checks[f"binary:{label}"] = "ok"
        else:
            errors.append(f"归档缺少 {label}（候选后缀：{candidates}）")

    forbidden = sorted(
        name
        for name in normalized
        if any(fragment in name for fragment in manifest.FORBIDDEN_ARCHIVE_FRAGMENTS)
        or any(name.startswith(prefix) for prefix in manifest.PRUNED_BINARY_PREFIXES)
    )
    if forbidden:
        errors.append(f"归档包含本应剔除的 Qt/ffmpeg/Pillow 大块头：{forbidden[:10]}")
    else:
        checks["slimming"] = (
            "未混入 WebEngine/Quick/Qml/Pdf/Svg/OpenGL/opengl32sw/ffmpeg/Pillow-AVIF 等大块头"
        )

    metadata_prefix = f"nte_auction-{manifest.VERSION}.dist-info/"
    if any(name.startswith(metadata_prefix) for name in normalized):
        checks["package_metadata"] = f"{metadata_prefix} 已随包（importlib.metadata 读版本）"
    else:
        warnings.append("未找到 nte_auction dist-info（版本将回退 FALLBACK_VERSION）")

    report["ok"] = not errors
    return report


def _shell_execute_wait(
    exe_path: Path, parameters: str, working_directory: Path, timeout_seconds: float
) -> tuple[int, float, str]:
    """用 ShellExecuteExW 启动 exe（遵守 UAC manifest 并自动提权）。

    返回 ``(exit_code, elapsed_seconds, error_message)``；启动失败时 exit_code=-1、
    error_message 非空。仅 Windows 可用。
    """
    if sys.platform != "win32":
        raise RuntimeError("ShellExecuteExW 仅 Windows 可用")

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SEE_MASK_NOASYNC = 0x00000100
    SW_HIDE = 0
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 0x00000102
    PROCESS_TERMINATE = 0x0001

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    sei.hwnd = None
    sei.lpVerb = None  # 默认 open：requireAdministrator 的应用由系统按需提权
    sei.lpFile = str(exe_path)
    sei.lpParameters = parameters
    sei.lpDirectory = str(working_directory)
    sei.nShow = SW_HIDE
    sei.lpIDList = None
    sei.lpClass = None
    sei.hkeyClass = None
    sei.dwHotKey = 0
    sei.hIconOrMonitor = None
    sei.hProcess = None

    started = time.perf_counter()
    ok = shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        error_code = ctypes.get_last_error()
        if error_code == 1223:  # ERROR_CANCELLED
            return -1, 0.0, "用户取消了 UAC 提权（ERROR_CANCELLED）"
        return -1, 0.0, f"ShellExecuteExW 失败，Win32 错误 {error_code}"
    process_handle = sei.hProcess
    if not process_handle:
        return -1, time.perf_counter() - started, "ShellExecuteExW 未返回进程句柄"
    try:
        waited = kernel32.WaitForSingleObject(process_handle, int(timeout_seconds * 1000))
        elapsed = time.perf_counter() - started
        if waited == WAIT_TIMEOUT:
            kernel32.TerminateProcess(process_handle, 1)
            kernel32.WaitForSingleObject(process_handle, 5000)
            return -1, elapsed, f"自检超过 {timeout_seconds:.0f}s 未退出，已终止进程"
        if waited != WAIT_OBJECT_0:
            return -1, elapsed, f"等待进程失败：WaitForSingleObject={waited}"
        exit_code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(process_handle, ctypes.byref(exit_code)):
            return -1, elapsed, "GetExitCodeProcess 失败"
        return int(exit_code.value), elapsed, ""
    finally:
        kernel32.CloseHandle(process_handle)


def _all_checks_true(checks: Any) -> tuple[bool, list[str]]:
    """兼容 dict[str, bool] 与 list[{name, ok}] 两种 checks 形态。"""
    failed: list[str] = []
    if isinstance(checks, dict):
        for key, value in checks.items():
            if isinstance(value, dict):
                passed = bool(value.get("ok", value.get("passed", False)))
            else:
                passed = bool(value)
            if not passed:
                failed.append(str(key))
        return (bool(checks) and not failed), failed
    if isinstance(checks, list):
        for index, item in enumerate(checks):
            if isinstance(item, dict):
                passed = bool(item.get("ok", item.get("passed", False)))
                name = str(item.get("name", item.get("check", index)))
            else:
                passed = bool(item)
                name = str(index)
            if not passed:
                failed.append(name)
        return (bool(checks) and not failed), failed
    return False, ["checks 缺失或类型不是 dict/list"]


def run_self_test(
    exe_path: Path,
    *,
    timeout_seconds: float = 300.0,
    keep_temp: bool = False,
    json_output: Path | None = None,
) -> dict[str, Any]:
    """把 exe 复制到全新临时目录，从另一个空 cwd 运行 ``--self-test`` 并核对结果。"""
    exe_path = Path(exe_path).resolve()
    report: dict[str, Any] = {
        "exe": str(exe_path),
        "ok": False,
        "errors": [],
        "warnings": [],
        "checks": {},
    }
    errors: list[str] = report["errors"]
    checks: dict[str, Any] = report["checks"]
    if not exe_path.is_file():
        errors.append(f"找不到 exe：{exe_path}")
        return report

    # 注意：不能用 tempfile.mkdtemp —— 它在 Windows 上用 0o700 创建目录，会得到
    # "仅 OWNER RIGHTS/SYSTEM/Administrators" 的保护 DACL；之后提权 exe 写出的文件
    # 会把 OWNER RIGHTS 解析成 Administrators，普通（中完整性）校验进程反而读不了。
    # 用默认 mkdir 继承父目录 ACL（当前用户显式有完全控制），提权进程写出的文件也
    # 会继承同一条 ACL，校验方才能读取 selfcheck JSON 与 data/。
    temp_parent = Path(tempfile.gettempdir())
    temp_root = temp_parent / f"nte_p7_selftest_{os.getpid()}_{secrets.token_hex(4)}"
    temp_root.mkdir(parents=False, exist_ok=False)
    exe_dir = temp_root / "app"
    clean_cwd = temp_root / "clean_cwd"
    exe_dir.mkdir(parents=True, exist_ok=True)
    clean_cwd.mkdir(parents=True, exist_ok=True)
    copied_exe = exe_dir / exe_path.name
    shutil.copy2(exe_path, copied_exe)
    selfcheck_json = temp_root / "selfcheck-output.json"
    report["temp_root"] = str(temp_root)
    report["clean_cwd"] = str(clean_cwd)

    try:
        parameters = f'--self-test --self-test-output "{selfcheck_json}"'
        exit_code, elapsed, launch_error = _shell_execute_wait(
            copied_exe, parameters, clean_cwd, timeout_seconds
        )
        report["exit_code"] = exit_code
        report["elapsed_seconds"] = round(elapsed, 2)
        if launch_error:
            errors.append(launch_error)
            return report
        checks["exit_code"] = exit_code
        if exit_code != 0:
            errors.append(f"--self-test 退出码为 {exit_code}（期望 0）")

        payload: dict[str, Any] = {}
        if selfcheck_json.is_file():
            try:
                payload = json.loads(selfcheck_json.read_text(encoding="utf-8"))
            except Exception as exc:
                errors.append(f"自检 JSON 无法解析：{type(exc).__name__}: {exc}")
        else:
            errors.append(f"未生成自检 JSON：{selfcheck_json}")
            candidates = list(exe_dir.glob("data/logs/*.json"))
            report["candidate_json"] = [str(path) for path in candidates]
        report["payload"] = payload

        resolved_exe_dir = exe_dir.resolve()
        expected_data = resolved_exe_dir / "data"
        if payload:
            if payload.get("ok") is not True:
                errors.append(f"自检 JSON ok={payload.get('ok')!r}（期望 true）")
            if payload.get("frozen") is not True:
                errors.append(f"自检 JSON frozen={payload.get('frozen')!r}（期望 true）")
            app_version = str(payload.get("app_version") or payload.get("version") or "")
            if not app_version.strip():
                errors.append("自检 JSON 缺少 app_version/version")
            elif app_version != manifest.VERSION:
                errors.append(
                    f"自检 JSON 版本 {app_version!r} 与打包清单 {manifest.VERSION!r} 不一致"
                )
            executable_value = payload.get("executable")
            if executable_value is not None and (
                Path(str(executable_value)).resolve() != copied_exe.resolve()
            ):
                errors.append(
                    f"自检 JSON executable={executable_value}，期望 {copied_exe}"
                )
            runtime_dir = Path(str(payload.get("runtime_dir", "")))
            if runtime_dir.resolve() != resolved_exe_dir:
                errors.append(
                    f"runtime_dir={runtime_dir}，期望 exe 所在目录 {resolved_exe_dir}"
                )
            data_dir = Path(str(payload.get("data_dir", "")))
            if data_dir.resolve() != expected_data.resolve():
                errors.append(f"data_dir={data_dir}，期望 {expected_data}")
            database_path = Path(str(payload.get("database_path", "")))
            if database_path.resolve() != (expected_data / "auction.sqlite3").resolve():
                errors.append(f"database_path={database_path}，期望 data/auction.sqlite3")
            raw_checks = payload.get("checks")
            if isinstance(raw_checks, dict):
                missing_checks = [
                    key for key in REQUIRED_SELFCHECK_KEYS if key not in raw_checks
                ]
                if missing_checks:
                    errors.append(f"自检 checks 缺少检查项：{missing_checks}")
            checks_ok, failed_checks = _all_checks_true(raw_checks)
            if not checks_ok:
                errors.append(f"自检 checks 未全部通过：{failed_checks}")
            if payload.get("errors"):
                errors.append(f"自检 errors 非空：{payload.get('errors')}")
            if not errors:
                checks["selfcheck_json"] = "ok=true, frozen=true, checks 全部为真"

        if (clean_cwd / "data").exists():
            errors.append(f"干净 cwd 下被写入了 data/：{clean_cwd / 'data'}")
        else:
            checks["cwd_untouched"] = "启动 cwd 下未产生 data/"
        if expected_data.is_dir():
            checks["data_beside_exe"] = f"{expected_data} 已创建"
        else:
            errors.append(f"exe 旁未创建 data/：{expected_data}")
        database_file = expected_data / "auction.sqlite3"
        if database_file.is_file():
            checks["database_created"] = (
                f"auction.sqlite3 {database_file.stat().st_size} bytes"
            )
        else:
            errors.append(f"自检后未找到数据库：{database_file}")

        if not keep_temp and not json_output:
            report["ok"] = not errors
            return report
        if json_output is not None:
            json_output.parent.mkdir(parents=True, exist_ok=True)
            json_output.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            report["report_json"] = str(json_output)
        report["ok"] = not errors
        return report
    finally:
        if not keep_temp and errors:
            # 失败时保留临时目录，便于查看 selfcheck JSON 与 data/logs。
            report["kept_temp_root"] = str(temp_root)
        elif not keep_temp:
            shutil.rmtree(temp_root, ignore_errors=True)


def _print_report(report: dict[str, Any], title: str) -> None:
    status = "PASS" if report.get("ok") else "FAIL"
    print(f"[{status}] {title}: {report.get('exe', '')}")
    if "size_mb" in report:
        print(f"        大小: {report['size_mb']} MB（{report.get('size_bytes')} bytes）")
    if "elapsed_seconds" in report and "exit_code" in report:
        print(
            f"        冷启动耗时: {report['elapsed_seconds']}s（exit={report['exit_code']}）"
        )
    for name, detail in report.get("checks", {}).items():
        print(f"        ok  {name}: {detail}")
    for warning in report.get("warnings", []):
        print(f"        warn {warning}")
    for error in report.get("errors", []):
        print(f"        ERR {error}")
    if report.get("kept_temp_root"):
        print(f"        自检现场保留（含 selfcheck JSON 与 data/logs）：{report['kept_temp_root']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验妮夏宝贝打包产物（静态 + 可选自检）")
    parser.add_argument("exe", type=Path, help="待校验的 exe 路径")
    admin_group = parser.add_mutually_exclusive_group()
    admin_group.add_argument(
        "--expect-admin", action="store_true", help="要求 UAC manifest 为 requireAdministrator（正式 exe）"
    )
    admin_group.add_argument(
        "--expect-non-admin", action="store_true", help="要求不是 requireAdministrator（探针变体）"
    )
    parser.add_argument(
        "--run-self-test", action="store_true", help="复制到临时目录并从干净 cwd 运行 --self-test"
    )
    parser.add_argument("--self-test-timeout", type=float, default=300.0)
    parser.add_argument("--keep-temp", action="store_true")
    parser.add_argument("--json", type=Path, default=None, help="完整报告写入 JSON 文件")
    args = parser.parse_args(argv)

    expect_admin: bool | None = None
    if args.expect_admin:
        expect_admin = True
    elif args.expect_non_admin:
        expect_admin = False

    try:
        import pefile  # noqa: F401
        from PyInstaller.archive.readers import CArchiveReader  # noqa: F401
    except ImportError as exc:
        print(f"缺少校验依赖（pefile / PyInstaller）：{exc}；请先 pip install 'pyinstaller>=6.0'")
        return 2

    static_report = inspect_exe(args.exe, expect_admin=expect_admin)
    _print_report(static_report, "静态校验")
    result: dict[str, Any] = {"static": static_report}
    all_ok = bool(static_report["ok"])

    if args.run_self_test:
        runtime_report = run_self_test(
            args.exe,
            timeout_seconds=args.self_test_timeout,
            keep_temp=args.keep_temp,
            json_output=None,
        )
        result["runtime"] = runtime_report
        _print_report(runtime_report, "冻结态 --self-test")
        all_ok = all_ok and bool(runtime_report["ok"])

    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"报告已写入：{args.json}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
