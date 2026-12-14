# 架构与演进规划

本文记录当前分层、跨平台边界，以及面向"完整自动化工具（UI + 数据统计 + 自动操作 + exe）"的演进方向。

## 1. 目标

- 输入：游戏画面（截图/识别）+ 人工录入（必要时）。
- 模型：对未知仓库价值做贝叶斯推断，对对手行为读心，给出带风险控制的出价建议。
- 输出：先以悬浮窗第二意见辅助人工出价；验证充分后加入自动输入执行。
- 交付：Windows 10/11 x64 上无需安装 Python 即可运行的独立 exe。

## 2. 当前分层

```text
┌──────────────────────────────────────────────┐
│ nte_auction.agent        应用编排 / 悬浮窗 / 热键   │
├──────────────────────────────────────────────┤
│ nte_auction.perception   截图 → 网格/模板/OCR → 观测│
├──────────────────────────────────────────────┤
│ nte_auction.auction      粒子滤波 / 读心 / 决策/记录│
└──────────────────────────────────────────────┘
```

| 包 | 职责 | 依赖 |
|---|---|---|
| `nte_auction.auction` | 图鉴、网格、刷新先验、观测、信念、对手读心、决策、表达、对局记录 | 仅标准库（sqlite3 属于标准库） |
| `nte_auction.perception` | 窗口查找/截图、坐标归一化、网格标定、模板识别、逐格判色、OCR、自检 | Pillow、numpy、opencv-python、rapidocr |
| `nte_auction.agent` | 会话运行时、悬浮窗、全局热键、手动补录、程序入口 | 上述两层 + tkinter（Windows 实时功能） |
| `src/nte_auction/resources/` | 图鉴文本与 sqlite 数据库、技能/仪器资料 | 包内资源目录，作为包数据随包分发 |
| `tools/` | 离线诊断、标定、图鉴入库、端到端演示 | 以可编辑安装方式调用 `nte-auction` |
| `tests/` | 单元测试 + 离线截图 fixture | unittest |

分层规则：

- 模型内核对识别和 UI 无依赖，可以单独测试与复用。
- 感知层只输出结构化观测，不直接调用决策。
- 应用层负责把感知读数喂给模型、再把结果交给 UI。
- 资源文件放在包内（`src/nte_auction/resources/`、`src/nte_auction/perception/vendor/assets/`），以便后续打包进 exe。

## 3. 后续模块规划

以下目录等真正开工时再创建，不预建空目录。名称是暂定，但边界先定好：

| 计划模块 | 职责 | 备注 |
|---|---|---|
| `nte_auction.ui` | 完整桌面界面：启动/配置页、出价助手、统计面板 | 当前 tkinter 悬浮窗先留在 `agent/`；UI 成形后迁移并抽出视图模型 |
| `nte_auction.automation` | 自动点击、输入数字、键鼠动作序列、执行前的安全校验 | 需要抽象成可测试的"动作计划"，再由平台输入后端执行 |
| `nte_auction.backends` | 平台相关实现：窗口枚举、截屏、键鼠输入、热键、置顶窗口 | `win32` 为第一实现；Linux/macOS 可先提供桩实现；避免在业务层写 `ctypes.windll` |
| `nte_auction.analytics`（或 `stats`） | 跨对局统计：胜率、盈亏、出价偏差、先验校准、图表数据 | 数据来源为 `data/agent/records/*.json` 或统一 sqlite；先做只读聚合 |
| `nte_auction.config` | 用户配置 schema、默认值、迁移与校验 | 目前配置散在 `perception/settings.py` 的 `_schema` 与 `data/agent/calibration.json`，后续统一 |

建议的演进顺序：

1. 先把当前模型/感知层的 P0/P1 问题修完，保证建议价可信。
2. 抽象 `backends`，让 Windows 实时功能与 Linux 开发测试解耦。
3. 增加统计模块（先命令行/只读），积累对局数据。
4. 做完整 UI（可继续用 tkinter/ttk，或评估 PySide6；在依赖体积与打包难度之间权衡）。
5. 最后开启自动点击/自动出价，默认需要显式开关与人工确认，避免误操作。

## 4. 平台边界

| 能力 | Windows | Linux |
|---|---|---|
| 模型内核 / 离线工具 / 对局演示 | ✅ | ✅ |
| 离线截图识别（`tools/probe.py --image`） | ✅ | ✅（需安装 Pillow/numpy/opencv/rapidocr 及系统库） |
| 单元测试 | ✅ | ✅（`screen.py`、`hotkeys.py` 已做导入保护） |
| 实时截图（游戏窗口） | ✅ | ❌ 计划由 `backends` 抽象 |
| 全局热键 / 置顶悬浮窗 / 自动输入 | ✅ | ❌（仅 Windows 目标） |
| exe 构建 | ✅（唯一支持构建的平台） | ❌（PyInstaller 不能交叉编译） |

实现约束：

- 平台相关代码集中在少数模块（目前是 `perception/screen.py`、`agent/hotkeys.py`、`agent/overlay.py`、`agent/app.py`、`agent/runtime.py` 中少量调用），后续统一收拢到 `nte_auction.backends`。
- 非 Windows 上允许模块被导入、允许测试跳过实时功能测试；不要让 `import` 阶段访问 `ctypes.windll` 或 `ctypes.wintypes`。

## 5. exe 打包规划（Windows 10/11）

- **构建平台**：必须在 Windows 上构建（PyInstaller 不支持从 Linux 交叉编译）。后续可加 GitHub Actions `windows-latest` 构建；本地构建在自己的 Windows 机器上进行。
- **构建环境**：单独使用干净的构建虚拟环境（如 `.venv-build/`，不入库），Python 3.14 x64（与开发/测试版本一致），`pip install -e ".[dev]"`（dev 含 PyInstaller）。
- **入口**：`nte_auction.agent.app:main`（`pyproject.toml` 中已声明 console script；打包时用其导入入口或 `packaging/` 下的启动脚本）。
- **形态**：优先评估 PyInstaller `--onedir`（启动快、杀毒误报相对少、便于替换资源）；如果确实需要单文件再评估 `--onefile` 的启动解压开销与体积。
- **资源打包**：需要显式收集
  - `src/nte_auction/resources/database/`（图鉴 txt/sqlite）；
  - `src/nte_auction/perception/vendor/assets/`（items_cache.json、templates/1080p 的 PNG 与 JSON）；
  - rapidocr / onnxruntime 的模型与 DLL；
  - 代码中 `Path(__file__)` 定位资源的写法在 frozen 状态下要改为 `sys._MEIPASS`/资源定位函数。
- **运行数据目录**：exe 安装目录通常不可写，运行期数据（日志、标定、对局记录）应使用用户目录（当前逻辑已有 `LOCALAPPDATA` 候选，打包阶段再明确优先顺序与环境变量覆盖）。
- **目标机器**：Windows 10/11 x64，无 Python；不依赖目标机已有的 Visual C++ 运行库（打包时验证，必要时显式带上）。
- **验收**：在干净的 Windows 10/11 虚拟机/机器上解压运行，确认启动、截图识别、热键、悬浮窗、记录写入均正常；关闭控制台窗口；检查杀毒软件误报。
- 打包产物 `dist/`、`build/` 不入库。

## 6. 开发约定

- 依赖与入口以 `pyproject.toml` 为准；Windows 用 `scripts/bootstrap.ps1`，Linux 用 `scripts/bootstrap.sh`。
- 测试统一用标准库 `unittest`，不要求游戏运行；依赖截图/识别的测试放在 `tests/` 下并以 fixture 驱动。
- 截图等调试素材放在 `tests/fixtures/screenshots/`，不要放运行期日志或真实账号数据。
- 第三方代码隔离在 `src/nte_auction/perception/vendor/`，不与其他业务代码混写；来源和许可记录在 `docs/perception.md`。
