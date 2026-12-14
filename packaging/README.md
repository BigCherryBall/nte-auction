# Windows 独立 exe 打包（规划中）

本目录预留给 PyInstaller 配置与入口脚本。当前**尚未实现打包**，这里先记录目标与约束，后续迭代补齐。

## 目标

- 输出可在 Windows 10/11 x64 上运行、目标机器无需 Python 的 exe。
- 由独立的构建虚拟环境生成（例如 `.venv-build/`，不入库），不污染开发环境的依赖。
- 入口为 `nte_auction.agent.app:main`（`python -m nte_auction` 或 `nte-auction` 等价）。

## 计划步骤（下一阶段实现）

1. 在 Windows 上用 Python 3.14 x64 创建干净的构建 venv，并安装 `pip install -e ".[dev]"`（dev 依赖含 PyInstaller）。
2. 增加 PyInstaller spec（入口脚本 + 资源收集 + hidden imports）。
   - `src/nte_auction/resources/database/`
   - `src/nte_auction/perception/vendor/assets/`
   - rapidocr / onnxruntime 的模型与二进制
3. 在源码中增加冻结态资源定位（`sys.frozen` / `sys._MEIPASS`）和运行期数据目录选择（不可写时落 `%LOCALAPPDATA%\nte-auction`）。
4. 构建并验证：`--windowed`（无控制台），资源文件完整，截图识别/OCR/热键/悬浮窗可用。
5. 在干净的 Windows 10/11 环境做冒烟测试；输出物统一进 `dist/`（不入库）。
6. 可用 GitHub Actions `windows-latest` 做自动化构建（在确认本地流程稳定之后）。

## 当前约束

- PyInstaller 不支持从 Linux 交叉编译，因此构建只能在 Windows 上进行。
- 第三方识别代码/模板的来源与许可说明见 `docs/perception.md`，当前为个人自用。
- 详细架构与平台边界见 `docs/architecture.md`。
