# Windows 独立 exe 打包（P7）

> **2026-12-20 18:20 状态**：用户要求先停后台打包任务，等代码调好后再重建。
> 当前 `dist\妮夏宝贝.exe` 仍是 13:08 的旧构建，不含新仪器 JSON 与 P7 合入；
> 打包清单已改指向 `instruments.json`，重建前旧 exe 静态校验会报缺该资源。

把《异环》即刻落槌竞拍辅助打成 **Windows 10/11 x64** 上无需 Python 的单文件 exe：

- 交付产物：`dist\妮夏宝贝.exe`（PyInstaller **onefile / windowed / UAC requireAdministrator**）
- 业务入口：`nte_auction.__main__:main`（与 `python -m nte_auction`、`nte-auction` 完全同一入口）；
  冻结入口 shim 是 `packaging/launcher.py`，它只做转交与启动期崩溃落盘，不改业务装配
- 运行期数据：固定放在 **exe 所在目录的 `data\`**（例如 `dist\data\`），不跟启动 cwd 走，
  也不写进 onefile 的临时解包目录 `_MEIPASS`
- 实测体积：**123.59 MiB（129,589,879 bytes）**；干净构建约 **51 秒**（本机）

> 本机实测环境：Windows 10 专业版 22H2（10.0.19045）x64、Python 3.14.10（`.venv`）、
> PyInstaller 6.22.3、PySide6 6.12.1、onnxruntime 1.32.0、opencv-python 5.1.0.95、rapidocr 3.10.1。
> Windows 11 未单独实机验证；产物是 x64，不支持 32 位/ARM。

## 一、构建

需要 64 位 Windows + Python 3.14（`pyproject.toml` 的 `requires-python`）。推荐直接用项目
`.venv`（与运行依赖同环境）；不需要额外的 `.venv-build`，也不会改 `pyproject.toml` 的运行依赖。

```powershell
# 在项目根目录；默认：.venv\Scripts\python.exe，缺 PyInstaller 时自动 pip install "pyinstaller>=6.0"
pwsh -File scripts\build_exe.ps1

# 构建后加做冻结态 --self-test（会按 UAC manifest 提权，交互桌面可能弹 UAC 确认）
pwsh -File scripts\build_exe.ps1 -SelfTest

# 无交互环境（不能点 UAC）用“非提权探针”验证：产物在 build\probe-dist\妮夏宝贝-probe.exe
pwsh -File scripts\build_exe.ps1 -Probe -SelfTest
```

如果系统执行策略禁止运行脚本（`PSSecurityException` / “在此系统上禁止运行脚本”）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_exe.ps1
# 或仅在当前会话进程内放行：Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass; .\scripts\build_exe.ps1
```

构建脚本做的事（参数详见 `Get-Help scripts\build_exe.ps1 -Detailed`）：

1. 校验 Python >= 3.14、Windows x64；缺 PyInstaller 时安装（`-SkipInstall` 可禁止自动安装）。
2. 运行 `python packaging\build_manifest.py`：核对资源树、**227 张 1080p 模板**、
   rapidocr 模型/配置、关键依赖是否齐全。
3. 调用 PyInstaller 读取 `packaging\nte_auction.spec`：
   `python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller packaging\nte_auction.spec`
   （完整日志自动写到 `build\pyinstaller-build.log`；用 `-NoClean` 可去掉 `--clean`）。
4. 默认调用 `python packaging\verify_exe.py dist\妮夏宝贝.exe --expect-admin` 做静态校验；
   加 `-SelfTest` 时再执行冻结态 `--self-test`（复制 exe 到全新临时目录、从另一个空 cwd 启动）。
5. 打印产物路径/大小，失败时非零退出。

> 构建后会在 `dist\` 留下 `妮夏宝贝.exe`；`dist/`、`build/` 已被 `.gitignore` 忽略，不入库。
> 仅 Windows 可构建：PyInstaller 不能从 Linux 交叉编译。

## 二、运行

### 放置与数据目录

把 `妮夏宝贝.exe` 放到**当前用户可写**的目录（例如 `D:\Tools\妮夏宝贝\`，或项目 `dist\`），
直接双击运行。首次运行会在 exe 旁边创建：

| 路径（相对 exe 所在目录） | 内容 |
| --- | --- |
| `data\auction.sqlite3` | 对局历史库（首次启动自动建库/迁移） |
| `data\agent\action_ledger.json` | 动作安全账本 |
| `data\logs\app.log` | 应用日志（UTF-8） |
| `data\logs\selfcheck.json` | 启动自检报告（首次/版本变化/上次失败时重写；`--self-test` 默认也写这里） |
| `data\logs\startup_error.log` | 仅当启动期出现未捕获异常时由冻结入口写入（含 traceback） |

- **不要**把 exe 放进 `C:\Program Files` 等只读目录：`data\` 必须可写，否则自检
  `data_writable` 失败，程序会弹错误框并退出（报告里会写明路径）。
- 移动/备份程序时把 `data\` 一起带上；从任意 cwd（快捷方式、计划任务等）启动都只认 exe 所在目录。
- 首次正常启动会先做一次轻量自检（不建 UI，含 OCR 冒烟，实测约 4 秒）并写 `selfcheck.json`；
  之后若 `selfcheck.json` 的 `ok / app_version / frozen / runtime_dir` 都匹配就跳过重跑。
- onefile 每次启动都要把约 400MB 内容解包到 `%TEMP%\_MEIxxxx`（退出后自动清理），所以：
  **首次启动明显偏慢**（实测 `--self-test` 冷启动总耗时 **10.91s**，其中 onefile 解包+Python 启动约 7s、
  OCR 3.36s，另有离屏窗口检查；正常启动首次还需等约 4s 自检后再创建窗口）；
  二次启动仍需解包，但会跳过重型自检。杀毒软件实时扫描可能进一步拖慢首次启动。
- 单实例：同一用户会话内只允许一个实例（`Local\NTE...` 命名互斥量）；重复启动会提示并退出。
  `--self-test` 不获取单实例锁、不启动自动拍卖、不发送任何输入。

### UAC 管理员权限

exe 的 manifest 是 `requestedExecutionLevel level="requireAdministrator"`（`EXE(..., uac_admin=True)`）。
原因：目标游戏 `HTGame.exe` 可能是高完整性进程，普通中完整性进程向它发送输入会被 UIPI 拒绝；
`sendinput`/窗口操作必须在同一（或更高）完整性级别运行。

- 双击时 Windows 会按 UAC 策略请求管理员权限（本构建机策略为自动提权；普通机器会弹 UAC，需点“是”）。
- 不带 `-Verb RunAs` 的普通 `CreateProcess` 启动会得到 `WinError 740`；脚本/自动化请用
  `ShellExecuteExW` 或 `Start-Process`（`packaging\verify_exe.py` 已这样做）。
- 若用标准用户账户且没有管理员凭据，exe 无法启动。**`-Probe` 探针产物是 `asInvoker`，仅供验证，不是交付物。**
- 以管理员身份运行时，被运行的可执行文件/脚本等同获得高权限，请只运行可信来源的本程序。

### 未签名与 SmartScreen

本 exe **没有代码签名**。从资源管理器/浏览器下载或首次运行未签名 exe 时，Windows 可能弹
“Windows 已保护你的电脑”（SmartScreen）：点“更多信息 → 仍要运行”即可。这不是程序自己的弹窗；
程序内部只有 Qt 消息框（启动自检失败/启动失败/单实例提示）。企业环境若被组策略拦截，需要管理员放行。

### 自检（`--self-test`）

```powershell
# 默认报告写 <exe目录>\data\logs\selfcheck.json；退出码 0=通过，1=失败
.\dist\妮夏宝贝.exe --self-test

# 指定报告路径（父目录不存在会自动创建）
.\dist\妮夏宝贝.exe --self-test --self-test-output D:\tmp\selfcheck.json
```

- 无窗口（`QT_QPA_PLATFORM=offscreen`；若外部已设置 `QT_QPA_PLATFORM` 则尊重外部值）、不拿单实例锁、
  不启动自动运行、不发送鼠标/键盘输入；只读数据目录里的临时探针文件与既有历史库。
- **windowed exe 没有控制台 stdout**，结论以退出码 + JSON 为准。
- JSON 字段：`ok`、`app_version`、`frozen`、`executable`、`runtime_dir`、`data_dir`、
  `database_path`、`calibration_version`、`checks{}`、`errors[]`。
  `checks` 每项为 `{ok, detail, ...}`，包含：`data_writable`、`catalog`、`models`、`resources`、
  `vendor_templates`（227 张）、`ocr`（生成图识别 `12345`）、`history_database`、`ui`
  （离屏主窗口、三标签、开始/停止按钮）；`game_environment` 只记录是否提权/是否找到游戏窗口，**不作为失败条件**。
- 本机实测（最终 exe，复制到全新临时目录 + 另一个干净 cwd 启动）：**exit=0，冷启动 10.91s**，
  9 项 `checks` 全为 `true`（OCR 识别 `12345`，3.36s）；`runtime_dir` = exe 所在目录；
  `data\auction.sqlite3` 建在 exe 旁（278,528 bytes）；启动 cwd 未产生 `data\`。报告存档见
  `build\verify-final.json`（`runtime.payload`）。
- 自检失败排查顺序：`data\logs\selfcheck.json` 的 `errors` → `data\logs\app.log` →
  `data\logs\startup_error.log` → 系统事件查看器；`ocr` 失败优先查杀毒隔离/`_MEI` 解包是否完整，
  `data_writable` 失败查目录权限/磁盘空间，`ui` 失败查 `qoffscreen/qwindows` 插件是否被杀软删除。

## 三、打包内容与瘦身

### 内置清单（单一事实来源：`packaging/build_manifest.py`）

- 应用资源：`nte_auction/resources/**`（`database/catalog.sqlite` + `database/instruments.json` 仪器图鉴 + 2 个 txt、`models/catalog.json`、
  3 个估价配置 JSON、`single_cell_average/weights.json`）
- 识别模板：`nte_auction/perception/vendor/assets/**`（`items_cache.json`、`templates/1080p/manifest.json` + **227 张 PNG**）
- rapidocr 模型/配置：落到 `_MEIPASS/rapidocr/`（保持包内相对路径，rapidocr 用 `__file__` 定位）——
  `config.yaml`、`default_models.yaml`、`inference_engine/pytorch/networks/arch_config.yaml`、
  `models/PP-OCRv6_det_small.onnx`、`models/PP-OCRv6_rec_small.onnx`、`models/ch_ppocr_mobile_v2.0_cls_mobile.onnx`
- 运行库：PySide6（`QtCore/QtGui/QtWidgets/QtNetwork` 等 DLL 与 `.pyd`）、Qt 平台插件
  `platforms/qwindows.dll` + `qoffscreen.dll`（自检离屏窗口必需）、`styles/qmodernwindowsstyle.dll`、
  基础 imageformats/tls/networkinformation 插件；onnxruntime（`capi/onnxruntime.dll`、
  `onnxruntime_pybind11_state.pyd`）；opencv（`cv2/cv2.pyd`）；numpy + OpenBLAS；Pillow；
  shapely/pyclipper（OCR 检测后处理）；omegaconf/PyYAML；requests/tqdm；Python 3.14 运行时、
  sqlite3、VC++ runtime 等。
- `nte_auction-0.1.0.dist-info/`（`copy_metadata`）：冻结态 `importlib.metadata.version("nte-auction")`
  仍能读到真实版本，供 `APP_VERSION`/`RuntimeProvenance` 使用。
- hidden imports：`rapidocr` 的 `RapidOCR` 是模块级 `__getattr__` + importlib 懒加载，静态分析发现不了
  `rapidocr.main`，因此 `build_manifest.RAPIDOCR_HIDDENIMPORTS` 显式列出 onnxruntime 引擎所需的全部子模块；
  另收录 `src/nte_auction` 下全部纯 Python 模块（`project_submodules()`，防 P7 按名装配漏模块）。

### 已剔除的“大块头”（`build_manifest.PRUNED_BINARY_PREFIXES`，实测 18 个文件，体积 159.7 → 123.6 MiB）

- `PySide6/Qt6Quick.dll`、`Qt6Qml*.dll`、`Qt6Pdf.dll`、`Qt6Svg.dll`、`Qt6VirtualKeyboard.dll`、
  `Qt6OpenGL.dll`、`opengl32sw.dll`，以及拖入它们的插件：`imageformats/qpdf.dll`、`imageformats/qsvg.dll`、
  `iconengines/qsvgicon.dll`、`platforminputcontexts/qtvirtualkeyboardplugin.dll`
- `cv2/opencv_videoio_ffmpeg510_64.dll`（仅 `VideoCapture` 时动态加载；项目只用 resize/cvtColor）
- `PIL/_avif*.pyd`、`PIL/_imagingcms*.pyd`、`PIL/_imagingtk*.pyd`

依据：UI 只用 QtCore/QtGui/QtWidgets 的文字、表格与样式表（`ui/*.py` 无 `QIcon/QPixmap/QOpenGL/QML` 用法），
OCR 只用 PIL 的裁剪/缩放与 cv2 的 resize/cvtColor。**必须保留** `PySide6/__init__.py` 自己 import 的
`PySide6.QtNetwork`（含 `Qt6Network.dll`、tls/networkinformation 插件）；`qwindows`/`qoffscreen`/
`qmodernwindowsstyle` 也不能删——否则真实窗口/离屏自检会失败。

> 若未来 UI 用到 SVG/PDF/QML/OpenGL 图标、视频或 AVIF：从 `PRUNED_BINARY_PREFIXES` 里移除对应项并重新
> 构建 + 自检（`verify_exe.py` 的 `slimming` 检查会防止这些大块头悄悄回归）。

## 四、校验与测试

```powershell
# 静态校验（不启动 exe）：PE x64、GUI 子系统、requireAdministrator、版本资源、onefile 归档清单、227 模板、onnx、运行库、瘦身
.\.venv\Scripts\python.exe packaging\verify_exe.py dist\妮夏宝贝.exe --expect-admin

# 静态 + 冻结态 --self-test（复制 exe 到全新目录、从干净 cwd 启动；正式 exe 会提权，可能弹 UAC）
.\.venv\Scripts\python.exe packaging\verify_exe.py dist\妮夏宝贝.exe --expect-admin --run-self-test --json build\verify-final.json

# 打包相关 unittest：exe 不存在时产物用例自动 skip，不阻塞常规套件
.\.venv\Scripts\python.exe -m unittest tests.test_p7_packaging -v

# 显式要求产物存在 / 允许启动冻结态自检
$env:NTE_PACKAGING_REQUIRE_EXE='1'; $env:NTE_PACKAGING_RUN_SELFTEST='1'
.\.venv\Scripts\python.exe -m unittest tests.test_p7_packaging -v
```

- `verify_exe.py` 退出码：0 全过、1 有失败、2 缺依赖。`--keep-temp` 可保留自检现场；
  失败时会自动保留临时目录并打印路径。`--json` 写完整报告（含自检 payload）。
- 环境变量：`NTE_PACKAGING_EXE=<path>` 改查指定 exe；`NTE_PACKAGING_SKIP_ARTIFACTS=1` 跳过产物用例；
  `NTE_PACKAGING_REQUIRE_EXE=1` 强制产物存在；`NTE_PACKAGING_RUN_SELFTEST=1` 允许测试启动 exe。
- `verify_exe.py --run-self-test` 用 `ShellExecuteExW` 启动（自动遵守 UAC manifest），并把 exe 复制到
  **全新目录**、从另一个**空 cwd** 启动以验证 `runtime_dir=exe 目录`、`cwd` 不产生 `data/`。
  临时目录用普通 `mkdir`（继承 ACL）而非 `tempfile.mkdtemp`：后者在 Windows 上产生仅 OWNER RIGHTS/
  SYSTEM/Administrators 的保护 DACL，提权 exe 写出的文件会变成 Administrators 所有，中完整性校验进程无法读取。
- 本机最终校验结果：静态 13 项全过；冻结态 `--self-test` PASS，**10.91s**，exit 0。

## 五、目录与文件

| 文件 | 作用 |
| --- | --- |
| `packaging/nte_auction.spec` | PyInstaller spec：onefile、`console=False`、`uac_admin=not IS_PROBE`、资源/元数据/隐藏导入/瘦身过滤、版本资源 |
| `packaging/launcher.py` | 冻结入口 shim：`nte_auction.__main__:main` → 原样返回退出码；启动期未捕获异常写 `data\logs\startup_error.log` 并弹消息框（`--self-test` 时不弹框） |
| `packaging/build_manifest.py` | 资源/依赖/瘦身/模板清单与构建前自检（spec、构建脚本、校验脚本、测试共用） |
| `packaging/version_info.txt` | Windows 版本资源（`ProductName=妮夏宝贝`、`FileVersion=0.1.0` 等）；随 `pyproject.toml` 版本同步 |
| `packaging/verify_exe.py` | 产物静态校验 + 冻结态 `--self-test` 运行器（可被测试复用） |
| `scripts/build_exe.ps1` | 可重复构建脚本（UTF-8 BOM，兼容 Windows PowerShell 5.1 与 PowerShell 7） |
| `tests/test_p7_packaging.py` | 清单/spec/脚本/文档静态测试 + 可选 exe 静态校验与自检测试 |

## 六、已知限制与注意事项

- **未签名**：可能触发 SmartScreen（见上）；无安装器、无自动更新、无代码签名/时间戳。
- **UAC 管理员**：manifest 固定 `requireAdministrator`；`-Probe` 只是非提权验证变体（`build\probe-dist\`），
  不可作为交付物分发。提权后的 exe 与游戏同权，请从可信路径运行。
- **一次性解包**：onefile 冷启动慢（本机 10.91s 含完整自检），每次启动都会在 `%TEMP%` 解包约 400MB
  （`_MEIxxxx`）。若 `%TEMP%` 不可写、磁盘满或安全软件拦截，PyInstaller bootloader 会报
  `Could not create temporary directory!` / `Failed to extract ...`（不是应用自检错误）；请检查
  `TEMP/TMP` 指向的目录可写、剩余空间、杀软隔离区。
- **数据目录可写**：exe 所在目录不可写时启动自检失败（`data_writable`）；不要放 Program Files。
- **真实窗口可见性**：`--self-test` 覆盖离屏主窗口/三标签/开始停止按钮；自动化静态与自检不替代一次
  人工双击确认主窗口正常显示。开发探针曾用 `SW_HIDE` 方式启动过正常 GUI，窗口因此不可见，不能作为
  可见性证据。
- **真实对局/自动拍卖联调**、游戏页面校准、动作账本与高完整性输入属于 P7 实机验收范围，不由打包脚本验证；
  `game_environment` 只探测窗口/提权状态，不验证输入能否送达。
- **瘦身与 Qt 依赖**：见第三节；改 UI 依赖后需同步清单并重建重测。
- 第三方识别代码/模板来源与许可见 `docs/perception.md`：当前仅供个人自用，**对外分发前须处理许可**。
- `version_info.txt` 与 `pyproject.toml` 的版本号需同步（测试会校验 `manifest.VERSION`）；改资源路径时同步
  `common/resources.py`、`catalog_bridge.py` 的 `_MEIPASS` 兼容层与 `build_manifest.RESOURCE_TREES` 目标路径
  （必须是 `nte_auction/resources` 与 `nte_auction/perception/vendor/assets`）。
- 运行期数据目录结构/历史库 schema 与 P5/P6 一致（`data\auction.sqlite3`）；本打包流程不引入新数据迁移。
