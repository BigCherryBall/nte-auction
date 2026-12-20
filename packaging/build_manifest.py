"""P7 Windows 打包清单：spec、构建脚本、校验脚本与测试共用的唯一事实来源。

这里只放"打包需要哪些东西"的静态清单与源文件自检，不导入项目业务模块，
因此可以在普通开发环境、构建环境与测试里直接导入。
"""

from __future__ import annotations

from pathlib import Path

PACKAGING_DIR: Path = Path(__file__).resolve().parent
PROJECT_ROOT: Path = PACKAGING_DIR.parent

EXE_NAME: str = "妮夏宝贝"
EXE_FILENAME: str = f"{EXE_NAME}.exe"
# 非提权探针（仅本地自动化验证用；与正式 exe 同源码、同 spec，仅不带 UAC manifest）。
PROBE_EXE_NAME: str = f"{EXE_NAME}-probe"
PROBE_EXE_FILENAME: str = f"{PROBE_EXE_NAME}.exe"

VERSION: str = "0.1.0"
VERSION_INFO_FILE: str = "version_info.txt"
LAUNCHER_FILE: str = "launcher.py"
SPEC_FILE: str = "nte_auction.spec"

# (项目根相对源目录, _MEIPASS 内目标目录)
RESOURCE_TREES: tuple[tuple[str, str], ...] = (
    ("src/nte_auction/resources", "nte_auction/resources"),
    (
        "src/nte_auction/perception/vendor/assets",
        "nte_auction/perception/vendor/assets",
    ),
)

# 打包后必须存在于 _MEIPASS（onefile 解包目录）里的应用资源文件。
RESOURCE_FILES: tuple[str, ...] = (
    "nte_auction/resources/database/catalog.sqlite",
    "nte_auction/resources/database/instruments.json",
    "nte_auction/resources/database/藏品大全.txt",
    "nte_auction/resources/database/角色技能.txt",
    "nte_auction/resources/models/catalog.json",
    "nte_auction/resources/models/valuation/configs/aggressive.json",
    "nte_auction/resources/models/valuation/configs/conservative.json",
    "nte_auction/resources/models/valuation/configs/standard.json",
    "nte_auction/resources/models/valuation/single_cell_average/weights.json",
    "nte_auction/perception/vendor/assets/items_cache.json",
)

# 网格识别模板：仅 1080p 一套，227 张 PNG。
TEMPLATE_DIR: str = "nte_auction/perception/vendor/assets/templates/1080p/"
TEMPLATE_FILE_COUNT: int = 227
TEMPLATE_SUFFIX: str = ".png"

# rapidocr 包内数据（模型/配置）。运行期 rapidocr 以 ``__file__`` 所在目录找它们，
# 所以必须落到 _MEIPASS/rapidocr/ 下，而不是某个重命名目录。
RAPIDOCR_FILES: tuple[str, ...] = (
    "rapidocr/config.yaml",
    "rapidocr/default_models.yaml",
    "rapidocr/inference_engine/pytorch/networks/arch_config.yaml",
    "rapidocr/models/PP-OCRv6_det_small.onnx",
    "rapidocr/models/PP-OCRv6_rec_small.onnx",
    "rapidocr/models/ch_ppocr_mobile_v2.0_cls_mobile.onnx",
)

# rapidocr 的 ``RapidOCR`` 是通过模块级 ``__getattr__`` + importlib 懒加载的，
# PyInstaller 的静态分析看不到 ``rapidocr.main``，必须显式列全（仅 onnxruntime 引擎）。
RAPIDOCR_HIDDENIMPORTS: tuple[str, ...] = (
    "rapidocr._version",
    "rapidocr.main",
    "rapidocr.cli",
    "rapidocr.cal_rec_boxes",
    "rapidocr.cal_rec_boxes.main",
    "rapidocr.ch_ppocr_det",
    "rapidocr.ch_ppocr_det.main",
    "rapidocr.ch_ppocr_det.utils",
    "rapidocr.ch_ppocr_cls",
    "rapidocr.ch_ppocr_cls.main",
    "rapidocr.ch_ppocr_cls.utils",
    "rapidocr.ch_ppocr_rec",
    "rapidocr.ch_ppocr_rec.main",
    "rapidocr.ch_ppocr_rec.utils",
    "rapidocr.ch_ppocr_rec.typings",
    "rapidocr.inference_engine",
    "rapidocr.inference_engine.base",
    "rapidocr.inference_engine.onnxruntime",
    "rapidocr.inference_engine.onnxruntime.main",
    "rapidocr.inference_engine.onnxruntime.provider_config",
    "rapidocr.utils",
    "rapidocr.utils.download_file",
    "rapidocr.utils.download_models",
    "rapidocr.utils.load_image",
    "rapidocr.utils.log",
    "rapidocr.utils.model_resolver",
    "rapidocr.utils.output",
    "rapidocr.utils.parse_parameters",
    "rapidocr.utils.process_img",
    "rapidocr.utils.to_json",
    "rapidocr.utils.to_markdown",
    "rapidocr.utils.typings",
    "rapidocr.utils.utils",
    "rapidocr.utils.vis_res",
)

# 其他显式 hidden imports（多为动态/条件导入；完整清单在 spec 里拼装）。
REQUIRED_HIDDENIMPORTS: tuple[str, ...] = RAPIDOCR_HIDDENIMPORTS + (
    "PIL.ImageGrab",
    "onnxruntime",
    "shapely",
    "pyclipper",
    "yaml",
    "omegaconf",
)

# rapidocr 里这些可选的推理后端不需要（本项目只用 onnxruntime 默认引擎）。
RAPIDOCR_OPTIONAL_ENGINE_PREFIXES: tuple[str, ...] = (
    "rapidocr.inference_engine.pytorch",
    "rapidocr.inference_engine.openvino",
    "rapidocr.inference_engine.paddle",
    "rapidocr.inference_engine.tensorrt",
    "rapidocr.inference_engine.mnn",
)

# 瘦身：PySide6 只用到 QtCore/QtGui/QtWidgets（见 src/nte_auction/ui/*.py）；
# 其余 Qt 附加模块与未用到的科学计算/训练/测试栈一律排除。
EXCLUDED_MODULES: tuple[str, ...] = (
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebChannel",
    "PySide6.QtWebSockets",
    "PySide6.QtQml",
    "PySide6.QtQmlModels",
    "PySide6.QtQmlWorkerScript",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuick3D",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DExtras",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtDesigner",
    "PySide6.QtHelp",
    "PySide6.QtCharts",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtDataVisualization",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtLocation",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSerialBus",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtStateMachine",
    "PySide6.QtTextToSpeech",
    "PySide6.QtSpatialAudio",
    "PySide6.QtHttpServer",
    "PySide6.QtNetworkAuth",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtWebView",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "rapidocr_onnxruntime",
    "rapidocr.inference_engine.pytorch",
    "rapidocr.inference_engine.openvino",
    "rapidocr.inference_engine.paddle",
    "rapidocr.inference_engine.tensorrt",
    "rapidocr.inference_engine.mnn",
    "torch",
    "torchvision",
    "paddle",
    "paddleclas",
    "openvino",
    "tensorrt",
    "MNN",
    "matplotlib",
    "pandas",
    "scipy",
    "sklearn",
    "IPython",
    "jupyter",
    "pytest",
    "openpyxl",
    "tkinter",
    "_tkinter",
)


# ---------------------------------------------------------------------------
# 瘦身：Analysis 之后从 a.binaries 里剔除的归档路径前缀。
# 依据（PySide6 6.12.1 / opencv-python 5.1.0.95 / Pillow 13）：
# - PySide6 的 QtGui 插件链会把 PDF/SVG/虚拟键盘带入 Qt6Pdf/Svg/VirtualKeyboard，
#   虚拟键盘再拖入 Qt6Quick/Qt6Qml（共 ~20 MB）；本项目 UI 只用 QtCore/QtGui/QtWidgets
#   的文字、表格与样式表，不加载图片/图标/SVG/PDF/QML/OpenGL（ui/*.py 无 QIcon/QPixmap/
#   QOpenGL 用法），故连同对应插件一起剔除。
# - opencv 的 ffmpeg 视频解码 DLL（~16 MB）只在 VideoCapture 时动态加载，本项目只用
#   resize/cvtColor；Pillow 的 AVIF/ImageCms/Tk 扩展同样不在截图/OCR 路径上。
# - PySide6 自己会 import PySide6.QtNetwork（PySide6/__init__.py），QtNetwork 及其
#   tls/networkinformation 插件必须保留。
# 剔除后需跑 exe 冻结态自检（含离屏窗口）与一次真实窗口启动确认 UI 未受损。
PRUNED_BINARY_PREFIXES: tuple[str, ...] = (
    "PySide6/Qt6Pdf.dll",
    "PySide6/Qt6Svg.dll",
    "PySide6/Qt6VirtualKeyboard.dll",
    "PySide6/Qt6Quick.dll",
    "PySide6/Qt6Qml.dll",
    "PySide6/Qt6QmlMeta.dll",
    "PySide6/Qt6QmlModels.dll",
    "PySide6/Qt6QmlWorkerScript.dll",
    "PySide6/Qt6OpenGL.dll",
    "PySide6/opengl32sw.dll",
    "PySide6/plugins/imageformats/qpdf.dll",
    "PySide6/plugins/imageformats/qsvg.dll",
    "PySide6/plugins/iconengines/",
    "PySide6/plugins/platforminputcontexts/",
    "cv2/opencv_videoio_ffmpeg",
    "PIL/_avif",
    "PIL/_imagingcms",
    "PIL/_imagingtk",
)

# 归档里绝不应出现的大块头（防回归；verify_exe.py 会检查）。
FORBIDDEN_ARCHIVE_FRAGMENTS: tuple[str, ...] = (
    "QtWebEngine",
    "Qt6Quick",
    "Qt6Qml",
    "Qt6Pdf",
    "Qt6Multimedia",
    "opengl32sw",
    "opencv_videoio_ffmpeg",
    "PIL/_avif",
)


def template_source_dir(project_root: Path = PROJECT_ROOT) -> Path:
    return project_root / "src" / "nte_auction" / "perception" / "vendor" / "assets" / "templates" / "1080p"


def project_submodules(project_root: Path = PROJECT_ROOT) -> list[str]:
    """列出 ``src/nte_auction`` 下的全部模块（不导入包，避免触发副作用）。

    P7 的装配可能在函数里按名导入模块；直接把项目自己的纯 Python 模块全收进来，
    体量很小，换取“不会漏模块”的确定性。
    """
    src_root = project_root / "src"
    package_root = src_root / "nte_auction"
    names: list[str] = []
    for file_path in sorted(package_root.rglob("*.py")):
        if "__pycache__" in file_path.parts:
            continue
        relative = file_path.relative_to(src_root).with_suffix("")
        parts = list(relative.parts)
        if parts and parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:
            names.append(".".join(parts))
    return names


def source_problems(project_root: Path = PROJECT_ROOT) -> list[str]:
    """构建前自检：返回源树里缺失/数量不符的打包输入；空列表表示可以构建。"""
    problems: list[str] = []
    for relative, _destination in RESOURCE_TREES:
        directory = project_root / relative
        if not directory.is_dir():
            problems.append(f"缺少资源目录：{relative}")
    for relative in RESOURCE_FILES:
        if not (project_root / "src" / relative).is_file():
            problems.append(f"缺少资源文件：src/{relative}")
    template_dir = template_source_dir(project_root)
    if not template_dir.is_dir():
        problems.append(f"缺少模板目录：{template_dir}")
    else:
        png_count = sum(
            1
            for entry in template_dir.iterdir()
            if entry.is_file() and entry.suffix.lower() == TEMPLATE_SUFFIX
        )
        if png_count != TEMPLATE_FILE_COUNT:
            problems.append(
                f"模板数量不符：期望 {TEMPLATE_FILE_COUNT}，实际 {png_count}（{template_dir}）"
            )
    try:
        from importlib import util

        spec = util.find_spec("rapidocr")
    except (ImportError, ValueError):
        spec = None
    if spec is None or spec.origin is None:
        problems.append("当前 Python 环境未安装 rapidocr，无法收集 OCR 模型")
    else:
        rapidocr_root = Path(spec.origin).resolve().parent
        for relative in RAPIDOCR_FILES:
            data_relative = relative[len("rapidocr/") :]
            if not (rapidocr_root / data_relative).is_file():
                problems.append(f"rapidocr 缺少数据文件：{relative}")
    return problems


if __name__ == "__main__":  # 供构建脚本/人工快速自检：python packaging/build_manifest.py
    findings = source_problems()
    if findings:
        print("打包输入自检失败：")
        for finding in findings:
            print(f"  - {finding}")
        raise SystemExit(1)
    print("打包输入自检通过：资源树、227 张模板与 rapidocr 模型/配置均就位。")
