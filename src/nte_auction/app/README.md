# 应用层（app）

> 状态：**P6 已完成并提交验收；P7 接线/自检已实现、实机验收进行中**。本层负责
> 启动装配、显式模型目录、界面草稿到 `RunConfig` 的映射、模型快照/`RunProvenance`
> 生成、单实例锁与单个自动拍卖工作线程宿主。P6 交付时未接真实眼睛/手；P7 已加
> 真实会话、预检、日志与启动自检，详见 §10 与
> [P7 实现报告](../../../docs/P7实现报告.md)。

相关文档：

- 桌面界面：[`../ui/README.md`](../ui/README.md)
- 领域契约：[`../domain/README.md`](../domain/README.md)
- 运行中枢：[`../automation/README.md`](../automation/README.md)
- 历史库：[`../storage/README.md`](../storage/README.md)
- 模型框架：[`../models/README.md`](../models/README.md)
- P6 速览：[`../../../docs/P6实现报告.md`](../../../docs/P6实现报告.md)

## 1. 文件职责

| 文件 | 只负责 |
|---|---|
| `version.py` | 应用名称/版本；版本取 `importlib.metadata.version("nte-auction")`，未安装时回退 `0.1.0`。 |
| `paths.py` | `ApplicationPaths`：运行目录 `data/`、历史库 `data/auction.sqlite3`、动作账本 `data/agent/action_ledger.json`。开发态以 CWD 为运行目录；P7 打包后必须改为 exe 目录。 |
| `model_catalog.py` | 显式模型目录 `ModelCatalog`（只登记 `single_cell_average` 与 `simple_linear`）、只读介绍、配置档列表与模型构造；不做反射表单/动态插件扫描。 |
| `budget.py` | 界面“特别关注藏品预算”六项的稳定 `item_id`、图鉴正式名称与上限；不是游戏规则“大红六件”。 |
| `assembly.py` | 从**实际**模型实例生成 `ModelSnapshot` 与 `RunProvenance`；图鉴/权重摘要、校准/布局/应用版本。 |
| `config_builder.py` | `BiddingSettingsDraft`/`RunConfigDraft` → `RunConfig` 的显式校验与映射；`FieldError`/`ConfigBuildError`；不依赖 Qt。 |
| `ids.py` | `new_run_id()`：时间戳 + 随机后缀的运行 ID。 |
| `history.py` | 对局数据页的纯 app 服务：筛选草稿、本地自然日→UTC、整数范围解析、`GameFilter` 构造、分页/详情/真品统计；不依赖 Qt。 |
| `run_worker.py` | `AutoRunWorker` 单工作线程宿主、`RunSession`/`RunSessionFactory` 协议、`WorkerUpdate`、未接线默认工厂；不依赖 Qt。 |
| `single_instance.py` | Windows 命名互斥量 `SingleInstanceLock`，防止同一时间运行两个桌面实例。 |
| `bootstrap.py` | 无 Qt 装配：`build_services` 加载模型目录、打开/迁移历史库、构造 `HistoryService` 与历史筛选选项；`AppServices.close()`。 |

依赖方向：`ui → app → 具体模型/存储/领域`；模型、存储、感知、手均不反向依赖
`app` 或 `ui`。入口为 `nte_auction.ui.entry`（见 UI 文档）。

## 2. 路径与启动装配

```python
from nte_auction.app.bootstrap import AppServices, build_services
from nte_auction.app.paths import ApplicationPaths

paths = ApplicationPaths.for_runtime_dir(runtime_dir)  # 开发态用 CWD；P7 传 exe 目录
services: AppServices = build_services(paths)
# services.catalog / services.store / services.history / services.history_options
services.close()
```

- `build_services` 先创建 `data/` 与 `data/agent/`，加载模型资源，再打开
  `SqliteGameStore`（自动迁移/保留清理）；任一步失败都会关闭已打开存储后抛出。
- `ApplicationPaths.from_working_directory()` 是开发态入口。**P7 打包后**要显式传入
  exe 所在的可写运行目录，不能依赖默认 CWD；模型/图鉴资源仍在只读包内。
- P6 入口把日志追加到 `data/logs/app.log`；数据库与日志均属于运行期数据，不入库。
- 默认历史库路径 `data/auction.sqlite3`，与 P5 一致；应用不自动写入/修改对局数据，
  只由运行中枢在局末调用 `save_game`。

## 3. 显式模型目录

```python
catalog = ModelCatalog.load_default()
valuation = catalog.valuation_models[0]      # model_id="single_cell_average"
bidding = catalog.bidding_models[0]          # model_id="simple_linear"
model = catalog.build_valuation_model(valuation.model_id, "standard")
bidding_model = catalog.build_bidding_model(
    bidding.model_id, bidding.default_settings
)
```

- 第一版只登记当前确定的两套模型；不扫描模块/不把 dataclass 反射成通用表单。
- 估价模型：`single_cell_average`；配置入口沿用现有资源档
  `standard`（默认）/`conservative`/`aggressive`，界面显示模型名、只读模型介绍与配置档选择。
  `SingleCellAverageParameters` 的规则阈值/推断规则/权重属于随资源与校准固定的模型
  内部参数，P6 不作为通用表单暴露；其**实际值**仍完整进入 `ModelSnapshot`（权重仅摘要）。
- 出价模型：`simple_linear`；界面不暴露 11 项 `SimpleLinearSettings` 私有参数，
  草稿固定取所选目录模型的 `default_settings`（`from_settings`；2026-12-20 UI 重做）。
  公共预算不属于模型私有参数，绝不从这里进入模型快照。
- 模型/配置选择必须通过 `ModelCatalog` 查找；未知 ID 抛 `ModelCatalogError`。
- 图鉴新增条目后，`ModelCatalog`、`special_budget_items` 与历史页名称映射都来自
  同一加载的 `JsonCatalog`；图鉴顺序/资源排版不影响摘要。

### 3.1 特别关注藏品预算清单

`special_budget_items(catalog.catalog)` 按确认顺序返回六项：

| 顺序 | item_id | 图鉴名称 | 上限 |
|---:|---:|---|---:|
| 1 | 4 | 碧波天垂 | 30,000,000 |
| 2 | 7 | 「永恒之心」 | 3,000,000 |
| 3 | 1 | 金锦鲤雕像 | 10,000,000 |
| 4 | 2 | Pendragon模型 | 10,000,000 |
| 5 | 3 | 夜光杯 | 10,000,000 |
| 6 | 5 | 翠刃 | 10,000,000 |

这是产品自定义“特别关注藏品预算”清单；游戏规则中的“大红件”是价值 ≥ 500 万的
六件（含超级存储盘 #6），两者不混用。清单名称按稳定 `item_id` 从当前图鉴解析，
缺失任一项直接拒绝，不按名称猜测。

## 4. 界面草稿 → `RunConfig`

`build_run_config(draft, catalog=catalog)` 是唯一入口；它先收集全部字段错误
（`ConfigBuildError.errors: tuple[FieldError, ...]`），全部通过后才构造实际模型、
`RunProvenance` 与 `RunConfig`。

| 界面字段 | 配置映射 | 范围/语义 |
|---|---|---|
| 场地/角色/仪器组 | `RunConfig.venue/assistant/instrument_group` | 枚举；角色不能是 `UNKNOWN` |
| 估价模型/配置 | `valuation_model_id`/`valuation_config` | 只能来自目录；默认 `single_cell_average` + `standard` |
| 出价模型 | `bidding_model_id` | 只能来自目录；当前 `simple_linear` |
| 出价修正系数（%） | `BudgetRule.budget_ratio = percent / 100` | -50.0..50.0，有限小数；示例 12.5% → 0.125 |
| 出价修正值 | `BudgetRule.budget_offset` | -500,000..500,000 整数 |
| 特别关注藏品预算（六项） | `special_item_budget_adjustments[item_id] = amount` | 每项 0..上限；只写非零项；未知/重复/item_id 不在清单拒绝 |
| 每回合道具策略 | `round_instrument_policies`（R1..R6） | 恰好 6 个 `InstrumentPolicy`；R6 必须 `NONE`；道具须属所选组 |
| 退出策略/阈值 | `exit_strategy`/`round_exit_thresholds` | 6 个非负整数；`THRESHOLD_PER_ROUND` 才在界面使用阈值；其余策略由 UI 收集全 0 |
| 逃跑判定 | `report_check_enabled` | bool；默认关闭 |
| 模型私有参数（界面不显示） | `SimpleLinearSettings` → 实际模型快照 | UI 固定取所选目录模型 `default_settings`；builder 校验暂保留；公共预算不重复 |
| 最多连续局数/最低资产（可选 API） | `RunConfig.max_games/required_min_assets` | `max_games` 在启动区（默认 1，0=不设限）；`required_min_assets` 仍未暴露 |
| 时序 | `TimingConfig()` 默认值 | P6 界面未暴露；P7 校准后用真实时序 |
| 运行溯源 | `RunConfig.provenance = assembly.provenance` | 由真实模型与资源生成，见 §5 |

- 初始默认值：估价 `standard`、场地海贝场、仪器组“高级泛用仪器组”；界面角色是
  “请选择角色”占位，未选时拒绝，不会静默替换。退出策略默认 NEVER；预算和阈值 0。
- 草稿不合法时抛 `ConfigBuildError`；`ui` 捕获后显示中文错误，不静默截断数值、
  不自动修正概率和/比例顺序/越界值。每次开始都重新构建不可变 `RunConfig` 快照；
  运行中 UI 表单禁用，修改控件不影响已提交运行。
- **公共预算只在 UI 公共区域配置**：不进入 `BiddingSettingsDraft` 或任何模型参数
  快照，经 `BiddingModelInput.budget_rule` 由中枢/适配器注入。
- `BuiltRun` 同时返回 `config` 与 `assembly`（实际模型对象 + 快照 + provenance）。
  P7 装配会话时应使用与 provenance 一致的这组模型；不要另建参数不同的模型。
- 模型私有参数/预算的约束最终以 `SimpleLinearSettings`/`BudgetRule` 构造校验为准；
  `build_bidding_settings` 额外给出字段级中文错误（概率和、非递减、百分比范围等）。
  **2026-12-20 UI 重做后界面不再展示/收集这 11 项**，草稿统一取目录默认值；后端配置与
  校验能力按用户指示暂留，待后续功能删减。

### 4.1 出价私有参数校验要点（后端保留，界面不暴露）

- `exit_small_grid_max/exit_low_mean_max/exit_street_premium`：非负整数；
  `exit_unknown_ratio`：`[0, 1]` 有限小数；
- `dark_bid_percentages`：6 项，各 1..100 的整数（R6 即使不用道具也保留比例）；
- `opening_h_ratios`：3 项非负且非递减；
- `opening_h_probabilities`、`opponent_scenario_probabilities`：各 3 项，位于
  `(0, 1]` 且和为 1（容差 1e-9）；
- `first_raise_ratio/high_extra_raise_ratio/trend_weight`：非负有限小数。

## 5. 模型快照与 `RunProvenance`

```python
from nte_auction.app.assembly import assemble_models

assembly = assemble_models(
    catalog,
    valuation_model_id="single_cell_average",
    valuation_config="standard",
    bidding_model_id="simple_linear",
    bidding_settings=SimpleLinearSettings(),
)
assembly.provenance    # RunProvenance，可直接放入 RunConfig.provenance
```

`assemble_models` 构造并保留**实际**估价/出价模型实例，调用它们的
`config_snapshot()`，再填充 `RunProvenance`：

- `app_version`：`app.version.APP_VERSION`（入口/测试可显式覆盖）；
- `catalog_schema_version`：图鉴资源 `schema_version`；
- `catalog_digest`：图鉴内容规范 SHA-256（见下）；
- `weights_digest`：`WeightTable.digest_sha256()`；并验证与估价快照的同名 STRING
  参数一致；
- `calibration_version`：取估价快照的同名 STRING 参数，并验证与所选配置档
  `prior.calibration_version` 一致；
- `layout_version`：P4 的 `CALIBRATION_VERSION`（入口/测试可显式覆盖）；
- `valuation_model`/`bidding_model`：实际实例的 `ModelSnapshot`；`simple_linear` 的
  `config_name` 必为空串。

P5 的 `RunConfig` 会再次做跨字段一致性校验。没有采集时保持
`RunConfig.provenance=None`，绝不拿默认值冒充；本仓库所有 P2 旧测试仍可构造无
provenance 配置，真实运行由本装配填入。

### 5.1 摘要算法（交付口径）

**图鉴内容摘要**（`catalog_digest_sha256`）：

1. 按 `item_id` 升序；每条仅取 `id`、`name`、`value`、`quality`（中文稳定值）、
   `item_type`（中文稳定值）、`shape=[rows, cols]`；
2. 顶层对象 `{"schema_version": <int>, "items": [...]}`；
3. `json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))`
   编码 UTF-8 后取 SHA-256，小写 64 位 hex。

与资源文件缩进/顺序/换行或路径无关，内容或集合变化则变化；`JsonCatalog.items`
是只读元组，供应用层摘要与展示使用。

**权重摘要**：严格按 `WeightTable.digest_sha256()` 定义（显式权重映射按 item_id
排序的 `[item_id, weight]` 对数组，紧凑 UTF-8 JSON，SHA-256）；P6 顶层摘要复用该
值并交叉校验，不另起算法。权重快照仍只保存摘要与 `weights_count`，不包含裸权重表。

**校准/布局/应用版本**：分别来自估价快照（配置 `prior`）/P4 `CALIBRATION_VERSION`/
包版本；均作为字符串原样入库，P6 不声称能重放其他版本的资源。

## 6. 自动拍卖运行宿主（`AutoRunWorker`）

```python
from nte_auction.app.run_worker import AutoRunWorker, UnavailableSessionFactory

worker = AutoRunWorker()                    # P6 默认：未接线，start 后报错且不发送输入
# worker = AutoRunWorker(session_factory)   # P7/测试注入会话工厂
accepted = worker.start(request)            # 立即返回；只接受一个活动 run
update = worker.poll()                      # UI 轮询：只读快照 + 新事件 + 终态/错误
worker.request_stop()                       # 仅登记停止，由会话在安全检查点生效
worker.close(timeout=30.0)                  # 退出收尾；不强杀
```

`RunSession` 协议（`AutomationEngine` 的公开方法直接满足）：
`run() -> RunOutcome`、`snapshot() -> RunSnapshot`、`events() -> tuple[RunEvent, ...]`、
`request_stop() -> None`。`snapshot()/events()` 必须在 `run()` 于另一线程执行时允许
非阻塞只读；`request_stop()` 线程安全且只登记请求。P2 `AutomationEngine` 已按此
验证（含真实引擎运行中并发 poll 与停止集成测试）。

- **线程**：一个 daemon 工作线程执行一次运行；`start` 持锁校验“无活动运行且未关闭”
  并立即返回。重复 `start` 返回 `False`，不替换原运行；上一轮结束后才可开始下一轮。
  启动阶段（session 尚未创建）`poll()` 返回 `running=True, snapshot=None`。
- **事件交付**：`poll()` 按 `seq` 升序、只交付自上次 poll 以来的新事件，每个事件
  只交付一次；新 run 重置游标；外来 `run_id` 事件被过滤。若 session 运行结束，
  工作线程先读取终态快照/事件并发布 `finished=True`；`poll()` 补齐尚未交付的事件后，
  后续返回同一终态且 `events=()`。`close()`/结束后仍可 `poll()` 取回终态。
- **停止**：`request_stop()` 只登记并同步转发 `session.request_stop()`；不自动 ESC、
  不杀线程、不伪造 `STOPPED`。若工厂尚未返回 session，请求会记住并在 `run()` 前
  立即转发；会话是否停下及何时停下完全取决于其安全检查点。P7 真实引擎遵循 P2
  停止语义（已发动作等待确认，不重发）。
- **错误**：工厂/会话抛 `Exception` 时，`error` 为中文消息（含异常类型与原文），
  记录 traceback，保留最后一次可读快照/事件；`outcome=None`、`running=False`，
  可立即重开。`KeyboardInterrupt/SystemExit` 等 `BaseException` 会先发布终态再重新
  抛出，不静默吞掉。`AutoRunWorker` 不接 Qt、不操作游戏。
- **关闭**：`close()` 请求停止并 join；`timeout` 超时不杀线程，仍为 daemon，可再次
  `close()/wait()`。应用入口在事件循环退出后 `worker.close(timeout=30.0)`。
- **P6 默认未接线**：`UnavailableSessionFactory` 始终抛 `RunNotAvailableError`
  （消息以“P6 未接线，未向游戏发送任何输入”开头）。UI 的“开始”会先完成表单/模型
  校验并构建 `RunConfig`，随后在页面显示“启动失败”与未接线错误；不会创建真实会话
  或输入。

## 7. 单实例锁

`SingleInstanceLock(name=...)` 用 Windows 命名互斥量（`CreateMutexW`）保证同用户
会话同时只有一个桌面实例；占用时 `acquire()` 返回 `False` 且不泄漏句柄，释放后
可重新取得；`with` 在未取得锁时抛 `RuntimeError`。默认互斥名
`Local\NteAuction.Desktop.SingleInstance`。测试只用唯一测试名，不占用真实应用锁。
非 Windows 平台 `acquire()` 抛明确 `RuntimeError`（当前交付目标为 Windows）。

入口 `ui.entry.main()` 在创建主窗口前取得锁；第二个实例显示提示后退出，不打开
历史库、不创建 worker。正常关闭/异常启动失败都会在 `finally` 释放锁与关闭服务。

## 8. 对局查询服务

`HistoryService` 只包装 `SqliteGameStore` 的只读接口。`HistoryFilterDraft` 把界面
本地自然日（闭区间，按注入/本地时区转 UTC aware）和可选整数范围映射为
`GameFilter`；非法日期顺序/整数/范围抛带 `field/label/detail` 的
`HistoryFilterError`，不截断。`query()` 返回同一筛选的 `HistoryPageResult`
（`page` + `occurrences`）；`get_game()` 缺失返回 `None`，坏数据/IO 异常向上抛，
由历史页显示错误态。本地时间边界、时区注入与 UI 行为见 UI 文档与测试。

## 9. 测试与边界

2026-12-21 按 [测试规范](../../../docs/测试规范.md) 清理后，P6 应用层局部离线单测
（`test_app_*`、`test_ui_*` 等，清理前应用层 123 项 + UI 113 项）已删除；保留 P7
真实接线/自检/运行态回归：

```powershell
$env:PYTHONPATH='src'
.\.venv\Scripts\python.exe -m unittest `
  tests.test_p7_live_session tests.test_p7_live_setup tests.test_p7_live_platform `
  tests.test_p7_paths_selfcheck tests.test_p7_ui_runtime tests.test_instrument_catalog -q
```

- 清理清单与历史计数见 [待删除测试清单](../../../docs/待删除测试清单.md)；UI 界面
  功能按《测试规范》由人类开发者实机逐项检查。
- 边界：**未接真实眼睛/手/游戏**（P7）；P6 的 `UnavailableSessionFactory` 只报错，
  无隐藏输入/OCR；`TimingConfig`、最大局数、最低资产未在界面暴露（使用默认值 0）；
  估价模型私有规则/权重不做通用表单编辑（配置档选择 + 完整快照）；不联网更新/不
  导出/不备份；单实例锁只在当前 Windows 用户会话有效。
- P7 待接：按运行目录固定 `data/`；把真实 `EyePort`/`HandPort`、环境预检、动作账本
  与会话工厂装入入口；用 `BuiltRun.assembly` 与 `RunProvenance` 保持真实模型一致；
  实机短跑验证、打包与路径/首次启动自检。

## 10. P7 真实会话、预检与自检（2026-12-20，实机验收进行中）

- `live_session.py`：`RealRunSessionFactory(paths, store, ...)` 为每次运行创建
  `GameEye` + `GameHand` + `LiveEnvironment` + 真实模型/账本/存储；要求
  `BuiltRun.assembly.provenance == request.config.provenance`，否则拒绝；日志写
  `data/logs/runs/<safe_run_id>.log`，失败帧写 `data/logs/failures/`。
- `live_context.py`：`ContextHand` 转发 `HandPort` 动作，并只在本回合 `use_instrument`
  回执 `SENT` 时登记道具证据；`LiveRoundContext.used_instrument_for()` 供适配器。
- `live_eye.py`：真实 `EyePort`（`sample_page`/`read_round`/`read_settlement`/
  `read_report`/`read_bid_amount`，见 `live_eye` 细节）；准备阶段编排由
  `LiveSetupController` 负责，眼睛不承担准备读取。完整回合采用“单次全图 HUD +
  预滚/顶中底/回顶采样 + 固定切片合并”，
  三页稳定抓屏只比较纯网格 ROI（`GRID_VIEW_BOX`，10×10/566×564），带快速页面/
  金额区域探针与 1.5s 回合观察缓存。网格 ROI 平均差 >0.75 时做 ±3px 无位移匹配，
  且仅在差异集中于强边缘 2px 带内（≥90% 能量、带外 MAD ≤0.20）时容忍已揭示
  轮廓的微光动画；1px 滚动/转场/白斑/换回合仍拒绝。不稳定时警告带
  `mean_abs_diff`/最小位移匹配/边缘带内差异能量/带外 MAD，并把最新一对 ROI
  裁切与指标 JSON 存到 `data/logs/failures`（P7 报告 §5.15）。
  抓屏/帧只接受恰好 1920×1080 客户区（不缩放/不裁剪；非该尺寸抓屏前失败）。
  用仪器确认前先等效果动画落地（`instrument_flow.py` 的 3.5s settle，防止初始
  HUD 仍是旧估价）。`天黑了` R2+ 的彩色名次药丸读取见 perception §11.2。
- **调试模式（仅 `--debug` 开启）**：桌面入口带 `--debug`（`python -m nte_auction --debug`
  或 exe 加 `--debug`）时，`ui.entry` 置进程级全局变量 `paths.DEBUG_MODE=True`，
  `RealRunSessionFactory` 据此把 `data/debug_grid` 传给 `GameEye`；**不带 `--debug`
  即关闭**，不写调试图。不再读取 `data/debug_mode` 标记文件，也不读
  `NTE_AUCTION_DEBUG` 环境变量。
  开启后每次回合/结算网格
  完成（无论对账是否通过）都会保存纯网格三页采样（每页 `GRID_VIEW_BOX` 10 行裁切）、
  25 行 `stitched.png`（`GRID_STITCHED_BOX` 566×1409）与 `meta.json`（`pages` 只含
  `index/role/sampled_rows/frame_id`，另含识别/对账）；保存失败只记日志，不影响运行。
  `meta.json` 的 `items[]` 始终同时带 `pos` / `display` 两个键，但两者**互斥**：
  只有一个非 `null`、另一个为 `null`。非空值为 `{"row": r, "col": c}`（0 基）：
  有轮廓时 `pos` 是占位左上角、`display=null`、`shape=[rows, cols]`；1×1 品质彩格时
  `pos=null`、`display` 是彩格所在格、`shape=null`（真实轮廓未知）。手动采样可用
  独立脚本 `scripts/grid_sample_debug.py`（直接调用
  `merge_grid_pages` 做固定切片直拼 566×1409，无偏移自检/numpy/重复识别；见 P7 报告
  §5.9）。
- 网格合并（2026-12-20 23:xx 简化）：`read_round`/`read_settlement` 调
  `merge_observed_grid(frames, system_estimate=..., buff=..., round_no=...)`（无
  `fixed_slices`/`layout` 参数）→ 固定切片 `grid.merge_grid_pages`：顶 R1–R8、中
  R9–R18、底 R19–R25 无重叠直拼 566×1409，仅此一条路径。**不做**中页自动对齐、
  coverage/重复页/空页拦截，**没有旧自动对齐 fallback**；小仓/空仓同样信任抓图。
  `GRID_VIEW_BOX`=566×564、`GRID_STITCHED_BOX`=566×1409；简化记录与小仓/空仓回归
  见 P7 报告 §5.9（旧 `fixed_slices`/`merge_fixed_grid_pages` 等 API 已删除）。
  2026-12-21 21:24 R1 修正了固定切片边界（顶页下边界 +2px、中页 -2px、底页 -1px，
  去 row17/18 接缝暗边），见 P7 报告 §5.14。
- `live_setup.py`：`LiveSetupController`（`SetupPreparationPort`）；真实会话
  工厂默认注入。它先完整 OCR 读一次主页，再以**单面板 + 固定小区域 rec-only
  只读轮询**完成准备：先补全当前组（即使当前是未录入的旧组，也先补全再切走）
  →重开面板→按六组导航滚到顶/底并核对目标组名→点目标行→用右侧前 5 行仪器
  指纹核对预览→点底部按钮（仅“购买并使用”才点确认）→回主页确认目标组。
  不再走“读一次开/关→做一步再开→再读再开/关”的多次开关；SENT/UNCERTAIN
  的补全/选组/购买只发一次，超时中止不重试；异常/停止会清理已开面板。
  `AutomationEngine`/`compose_engine` 必须注入 `setup_preparer`（真实会话工厂注入
  `LiveSetupController`），它是唯一准备入口；角色/资产/场地/目标组最后由中枢再校验。
- 仪器图鉴：`common/instrument_catalog.py` 加载
  `resources/database/instruments.json`；`domain.enums` 由它生成 6 组/20 仪器
  与顺序/费用属性，UI 下拉与策略校验自动使用。当前主页若是在清单外的旧组，
  实时准备只按其原始组名确认补全并切回官方目标组，绝不装备旧组。
- `live_platform.py` / `live_environment.py`：管理员/窗口/前景/1920×1080/OCR 预热预检；
  `selfcheck.py`：启动自检（数据目录、环境、图鉴/模型/资源、vendor 模板 227、
  OCR、历史库、离屏三标签 UI）；`entry.py --self-test [--self-test-output]`。
- `paths.py`：`ApplicationPaths.for_application()` 冻结态=exe 所在目录，开发态=CWD；
  `run_worker.start(request, assembly=...)` 透传实际装配并校验来源；`ui/entry.py`
  使用真实工厂，`MainWindow` 运行前聚焦游戏、运行时最小化、终态/失败恢复窗口。
- 测试：`tests/test_p7_live_session.py`、`test_p7_live_setup.py`（真实“超估流程”
  夹具回放 + 脚本化手/引擎接入）、`test_instrument_catalog.py`、
  `test_p7_live_platform.py`、`test_p7_paths_selfcheck.py`、
  `test_p7_ui_runtime.py` 等；实机证据与边界见
  [P7 实现报告](../../../docs/P7实现报告.md)。
