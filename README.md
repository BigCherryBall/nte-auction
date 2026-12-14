# nte-auction（异环《即刻落槌》竞拍辅助）

《异环》"即刻落槌"竞拍玩法的出价辅助工具，最终目标是包含 UI、数据统计与自动化操作的完整桌面程序，并打包成可在 Windows 10/11 上独立运行的 exe。

当前完成的部分：

- **模型内核** `nte_auction.auction`：图鉴、仓库刷新先验、贝叶斯粒子滤波、对手读心、蒙特卡洛决策、表达层、对局记录与复盘。
- **感知层（眼睛）** `nte_auction.perception`：游戏窗口截图、网格标定、模板识别、OCR、占用推理、自检对账。
- **应用层（手）** `nte_auction.agent`：置顶悬浮窗、全局热键、手动补录、会话运行时。

> 仅个人自用。`src/nte_auction/perception/vendor/` 中的识别代码与模板来自外部程序"达芙计算器 v4.7.5"，来源说明见 [docs/perception.md](docs/perception.md)。

## 目录结构

```text
.
├─ pyproject.toml               项目元数据、依赖与入口点（nte-auction）
├─ README.md
├─ src/
│  └─ nte_auction/                   唯一导入包
│     ├─ auction/               模型内核
│     ├─ perception/            感知层（截图识别、OCR、自检）
│     │  └─ vendor/             第三方识别代码与模板（已入库，来源见 docs）
│     ├─ agent/                 应用编排（运行时、悬浮窗、热键）
│     └─ resources/database/    图鉴数据（藏品大全.txt、catalog.sqlite 等）
├─ tests/                       单元测试（unittest）
│  └─ fixtures/screenshots/     离线调试用游戏截图（含 debug/ 子目录）
├─ tools/                       离线诊断/标定/演示脚本
├─ examples/                    模型用法示例
├─ docs/                        规则、模型设计、感知实现、架构规划
├─ packaging/                   exe 打包规划与后续 spec
├─ scripts/                     Windows / Linux 环境初始化脚本
├─ data/                        运行期产物（日志/标定/对局记录），不入库
└─ .venv/                       本地虚拟环境，不入库
```

## 快速开始

需要 Python 3.14+。推荐直接使用初始化脚本（会创建 `.venv` 并以可编辑模式安装本项目）。

> 从旧版本升级时，如果已有 Python 3.10 的 `.venv`，请先删除它再重新运行初始化脚本。

### Windows

```powershell
powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
.venv\Scripts\python.exe -m unittest discover -s tests -v
.venv\Scripts\python.exe -m nte_auction.agent.app
```

### Linux

```bash
chmod +x scripts/bootstrap.sh
./scripts/bootstrap.sh
.venv/bin/python -m unittest discover -s tests -v
```

Linux 开发补充说明：

- 模型内核、离线截图识别、离线工具与单元测试可以在 Linux 运行。
- 实时窗口截图、全局热键、置顶悬浮窗目前仅支持 Windows（相关模块已做导入保护，模型/离线部分不受影响）。
- 若 `cv2` 或界面依赖缺失，Debian/Ubuntu 可先安装：`sudo apt install python3-tk libgl1 libglib2.0-0`。
- 打包 exe 必须在 Windows 上执行（PyInstaller 不支持交叉编译），规划见 [packaging/README.md](packaging/README.md)。

### 手动安装

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
```

Linux/macOS 将 `.venv\Scripts\python.exe` 换成 `.venv/bin/python`。

## 常用命令

```powershell
# 离线识别一张截图并打印建议价（游戏无需运行）
.venv\Scripts\python.exe tools\probe.py --image tests\fixtures\screenshots\对局2-第二回合.png --recommend

# 标定网格（换分辨率/窗口大小后跑一次）
.venv\Scripts\python.exe tools\calibrate.py --image tests\fixtures\screenshots\对局2-路人拍下仓库结算.png --save --regions

# 端到端模型演示
.venv\Scripts\python.exe tools\demo_session.py

# 重新生成图鉴数据库
.venv\Scripts\python.exe tools\import_catalog.py
```

> Linux 上把 `.venv\Scripts\python.exe` 换成 `.venv/bin/python`，路径分隔符换成 `/`。

安装后也可以直接运行命令 `nte-auction` 或 `python -m nte_auction`。

实时使用要求：游戏以 **1920×1080 无边框窗口**运行并保持在**前台**。运行期产物（日志、标定、对局记录）默认写入 `data/agent/`，也可以用环境变量 `NTE_AUCTION_RUNTIME` 指定目录。

## 测试与截图素材

- 测试命令：`python -m unittest discover -s tests -v`（需要临时目录可写；Linux 下注意 `TMPDIR`）。
- `tests/fixtures/screenshots/` 是离线调试截图（2560×1440），`debug/` 子目录是调试图；均随仓库提交，方便在其他设备上复现问题。
- 标定结果 `data/agent/calibration.json`、对局记录与日志不入库（属于运行期数据）。

## 文档

- [docs/游戏规则.md](docs/游戏规则.md)：游戏规则、界面、信息推算与实战经验。
- [docs/model.md](docs/model.md)：模型内核使用方式与关键设计决策。
- [docs/model-design.md](docs/model-design.md)：五层认知模型的设计。
- [docs/perception.md](docs/perception.md)：感知层实现、性能约束、已知限制与第三方代码来源。
- [docs/architecture.md](docs/architecture.md)：面向后续完整自动化工具（UI、数据统计、输入控制、打包）的架构规划。
- [docs/代码规范.md](docs/代码规范.md)：Python 强类型与类型标注规范（写代码前必读）。
- [packaging/README.md](packaging/README.md)：Windows 独立 exe 的打包规划。

## 当前状态

- 模型内核、感知层、悬浮窗均已实现并有单元测试覆盖；识别算法在 `tools/probe.py` 支持离线验证。
- 尚未完成：完整 UI、数据统计面板、自动点击/输入执行、正式 exe 构建。
- 模型内核 P0/P1 改进与打包将在后续提交中继续推进。
