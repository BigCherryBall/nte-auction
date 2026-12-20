# nte-auction（异环《即刻落槌》竞拍辅助）

《异环》「即刻落槌」竞拍玩法的辅助工具。当前处于 **P1–P6 已验收、P7 实现与实机
调试进行中** 阶段：P1 模型/公共契约、P2 领域对象/中枢状态机/动作账本、P3 感知层
“眼睛”与真实适配器、P4 真实手、P5 SQLite 对局历史库、P6 PySide6 三标签桌面 UI
与运行宿主均已验收。P7 已接入真实 `EyePort`/`HandPort`、会话工厂、预检/自检、
日志与 UI 实机运行态，并完成区域的性能重构与多轮受控实机调试；**尚未完成整局
实机验收、源码冻结与最终 exe 重建**，当前 `dist/` 为旧构建。2026-12-20 18:xx
已按最新官方清单合入 **JSON 仪器图鉴（6 组/20 仪器/顺序/费用）**与**单面板
实时准备编排**（先补全当前组再切目标组、小区域 OCR 等待），合入后尚未实机
复测；打包按用户要求暂停，等代码调好后再重建。真实状态、证据与
边界以 [docs/P7实现报告.md](docs/P7实现报告.md) 为准。

## 当前完成部分

- **模块文档**
  - [src/nte_auction/models/README.md](src/nte_auction/models/README.md)：模型架构、框架/契约/配置、命名/类型/对象池/权重边界、后续模型与抽样似然约定
  - [src/nte_auction/models/valuation/single_cell_average/README.md](src/nte_auction/models/valuation/single_cell_average/README.md)：单格均价模型设计、公式、修正规则与参数
  - [src/nte_auction/models/bidding/README.md](src/nte_auction/models/bidding/README.md)：出价模型公共规范（共同要求、共享契约、`BiddingModel` 基类、预算/价值视图工具）
  - [src/nte_auction/models/bidding/simple_linear/README.md](src/nte_auction/models/bidding/simple_linear/README.md)：第一版 `simple_linear` 出价模型的算法、默认参数、示例与限制
  - [src/nte_auction/domain/README.md](src/nte_auction/domain/README.md)：只读领域对象、策略结果、动作回执与对局记录
  - [docs/P5实现报告.md](docs/P5实现报告.md)：P5 速览（契约、接口、P6/P7 用法、边界与模型快照契约）
  - [docs/P6实现报告.md](docs/P6实现报告.md)：P6 速览（桌面 UI、模型目录/溯源、运行宿主、历史页、测试与 P7 边界）
  - [docs/P7实现报告.md](docs/P7实现报告.md)：P7 速览（真实接线、实机调试、性能定位、bug1 仪器确认流程、打包与边界）
  - [src/nte_auction/app/README.md](src/nte_auction/app/README.md)：应用层：路径/模型目录/草稿映射/快照溯源/历史服务/AutoRunWorker/单实例锁
  - [src/nte_auction/ui/README.md](src/nte_auction/ui/README.md)：桌面 UI：三标签、自动拍卖表单与状态、对局数据页、主题/入口与测试
  - [src/nte_auction/automation/README.md](src/nte_auction/automation/README.md)：神经中枢分块、两级状态机、安全门、时间预算、动作账本与停止语义
  - [src/nte_auction/adapter/README.md](src/nte_auction/adapter/README.md)：同回合观测 → 估价/出价模型输入的纯装配器
  - [src/nte_auction/agent/README.md](src/nte_auction/agent/README.md)：P4 手：窗口/焦点/DPI 守卫、输入原语、固定页面动作、标定与实机边界
  - [src/nte_auction/common/README.md](src/nte_auction/common/README.md)：公共基础设施（资源/日志/调试）
  - [src/nte_auction/storage/README.md](src/nte_auction/storage/README.md)：SQLite 对局历史库：schema、编码、事务/保留、查询、溯源、边界
  - [src/nte_auction/perception/README.md](src/nte_auction/perception/README.md)：P3 感知层实现/只读观察/网格对账 + P4 读出补强与边界
- **规则与代码规范**
  - [docs/游戏规则.md](docs/游戏规则.md)
  - [docs/代码规范.md](docs/代码规范.md)
  - [docs/文档规范.md](docs/文档规范.md)
  - [docs/P4实现报告.md](docs/P4实现报告.md)：P4 速览（契约、接口、外层用法、边界）
- **模型框架** `src/nte_auction/models/`
  - 共用图鉴：`resources/models/catalog.json`（227 件，稳定 item_id）+ 不可变对象池 `CatalogView` / `JsonCatalog`，筛选统一走 `filter_collection(grid_item)`
  - 估价模型契约：`GridItem`（网格可见藏品，pos/display 使用 `GridPos`，shape 使用 `GridShape`）、`InfoObservation`、`EstimationModelInput` / `EstimationModelOutput`
  - 共享模型契约：`models/contracts.py` 的 `FieldBuff`、回合范围 `[1, 6]`、`ROUND_FACTORS`
  - 模型基类与配置：`ForwardModel`（仅 `forward`）、`BaseModel`（可配置估价接口）、`EstimationModel`、`PlaceholderEstimationModel` 及预制配置 `standard/conservative/aggressive`
  - 单格均价基线模型：`SingleCellAverageModel`（`models/valuation/single_cell_average/`）——独立权重表、特殊剥离、A_N/B_N、D/C_N/F1/F2 情报修正、确定性 MC 分布；预置权重资源 `resources/models/valuation/single_cell_average/weights.json`；总格数由公共 `estimate_total_cells` / `select_last_grid_item` 估算（`system_estimate=0` 表示未知）
  - 出价模型公共层：`models/bidding/`——共享契约、抽象基类 `BiddingModel`、通用 `BudgetRule` / `compute_budget`、`ValueView`；界面预算经 `BiddingModelInput.budget_rule` 传入，各模型放在 `models/bidding/<model_name>/`
  - 第一版出价模型 `simple_linear`：`SimpleLinearBiddingModel`（`models/bidding/simple_linear/`）——预算/特殊物品修正、天黑了固定比例、对手 H 三档场景、拿下/黏人/观望/自然装糖的候选评估、退出建议、只读 `SimpleLinearSettings`、异常兜底与 trace；只实现 `forward`
- **公共基础设施** `src/nte_auction/common/`
  - 资源定位（`importlib.resources`）
  - 日志：`get_logger` / `configure_logging` / JSON Lines
  - 调试轨迹：`DebugTrace` / `trace_scope` / JSONL 落盘
- **领域对象** `src/nte_auction/domain/`
  - 只读 `RunConfig`、`RunRequest`、`RoundObservation`、`SettlementObservation`、`InputReceipt`、`FinalBidPlan`、`RoundRecord`/`GameRecord`/`RunRecord` 等；全部构造期校验
- **神经中枢与适配器** `src/nte_auction/automation/`、`src/nte_auction/adapter/`
  - 两级显式状态机（会话/回合）；条件、道具、退出、出价安全门为无 IO 纯策略
  - 启动未决动作阻断、活跃回合阻断、停止语义、页面抖动/回合跳变/模型异常/保存失败处理
  - 独立 JSON 安全动作账本（`PLANNED → SENT/UNCERTAIN → CONFIRMED/FAILED`）与可注入时钟
  - `adapter.inputs` 由完整同回合观测装配 `EstimationModelInput` / `BiddingModelInput`，精确 `TotalCells` 优先、统一估算兜底
- **感知层“眼睛”** `src/nte_auction/perception/`、`src/nte_auction/adapter/perception.py`（P3）
  - 窗口定位 + 只读抓屏（前台守卫）、严格 1920×1080 客户区（不缩放/不裁剪；其他分辨率抓屏前/构造帧拒绝）、Frame 质量/帧号/批次/时间戳；
  - RapidOCR 全图 + 固定区域 rec-only；页面分类（首页/回合/结算/举报/退出确认/大世界）与 HUD 解析（buff、箱子、四玩家、历史/名次、余额、估价、倒计时、情报、结算值、举报等级）；
  - 顶/中/底三页**固定切片直拼**（R1–R8 / R9–R18 / R19–R25 → 566×1410，无自动对齐/覆盖/重复页/旧 fallback）、25×10 识别、`GridItem` 转换、与当前估价对账；当前回合三页 `EXACT` 165,996（17 件）、固定切片结算三页 `EXACT` 12,984,511（57 件，勾选徽章遮罩匹配，`verified=True`）、小仓 12 件 `EXACT` 30,936；
  - `adapter.perception` 严格校验同回合/完整/对账后组装领域观测与模型输入；`python -m nte_auction.perception.observe` 提供只读观察/回放 CLI（不输入）；
  - P4 补强：无仪器组主页不再误判为弹层、资产同行关联、`read_instrument_panel_hud`（可用仪器/已使用，失败 fail-closed）、`read_bid_amount_hud`（严格精确金额回读）、`RoundOverlay.INSTRUMENT_LIST`；`setup_observation_from_read` 支持“确认未装备仪器组”（group=None, available=()）并新增 `bid_amount_observation_from_read`；
  - 当前固定切片三页经真实 `single_cell_average` / `simple_linear` 成功重放（R1 天黑了，17 件，出价 716,374）；旧三页重放随旧对齐删除（历史）；
  - 详细口径、实机边界与已知限制见 [src/nte_auction/perception/README.md](src/nte_auction/perception/README.md)；
  - 第三方识别资源保留在 `src/nte_auction/perception/vendor/`（来源/许可元数据随原文件保留，说明见 [perception/README.md](src/nte_auction/perception/README.md)）
- **手** `src/nte_auction/agent/`（P4）
  - `GameHand` 实现 `automation.ports.HandPort` 全部 14 个固定动作：进入拍卖主页、选场地、选/补仪器组、开始匹配、使用指定仪器、举报开关、退出确认、出价清空/输入/提交、离开结算；另提供 `scroll_grid`（顶/中/底三页）与 `flush_grid_scrollbar`（采样前中→底→顶快速预滚，约 0.93s）；
  - 每次原语前 `WindowGuard` 复核前台、窗口/进程身份、客户区 1920×1080 与 DPI 感知；失焦/尺寸/版本/身份不符一律 `NOT_SENT`；多步动作中途失败整体 `UNCERTAIN`，没有任何自动重试；长滚轮按 ≤5 格一批、每批重守卫；`submit_bid`/`confirm_exit` 同回合一次性锁只点一次；
  - 网格采样按用户要求**不用滚轮**，直接点滚动条：预滚中→底→顶消首见动画 → 顶/中/底采样 → 顶收尾；顶/中/底滑块实测 0 / 8 / 15 行，稳定比较只看纯网格 ROI（`GRID_VIEW_BOX` 566×564）；合并按固定切片 R1–8/R9–18/R19–25 → 566×1410（无自动对齐/fallback）；局内第 6 行仪器先点列表底部箭头；调试模式/手动采样脚本与 23:xx 简化记录见 [P7实现报告](docs/P7实现报告.md) §5.8–§5.9；
  - 2026-12-20 人工监督实机验证：场地/仪器组切换、补全、使用仪器（含第 6 行“二格均价仪器”/“特殊品鉴仪器”）、出价 123456→提交、退出、结算离开、无仪器组读取；完整闭环与真实 `EyePort` 接线仍属 P7；
  - 详细标定表、回执/动作语义、实机证据与验收边界见 [src/nte_auction/agent/README.md](src/nte_auction/agent/README.md)；
- **对局历史库** `src/nte_auction/storage/`（P5）
  - `SqliteGameStore` 实现 `GameStorePort.save_game(GameRecord) -> SaveResult`；`PRAGMA user_version` 管理 schema v1 与事务迁移，打开时拒绝更高版本或非空无版本库；默认 `data/auction.sqlite3`；
  - 整局记录、完整 `RunConfig`（含 6 回合策略/条件/预算/时序）、每回合累计快照、8 类情报、玩家 6 槽历史、条件/举报/退出/出价决策、三类动作与回执、最终真值网格、结算与可选 `RunProvenance` 全部规范化落库；不保存模型文字理由/运行事件/截图；
  - 每局一个 `BEGIN IMMEDIATE` 事务（含淘汰与全部子表），异常整批回滚；`save_game` 不抛 IO 异常、不内部重试；同 `game_id` 同内容（含未排序真值与同时刻时区表示）幂等成功，异内容拒绝覆盖；全部子表外键级联；
  - 默认按 `finished_at` 保留最新 **10000 局**（`retention_limit` 只能 1..10000）；并列按插入序；`EXITED` 也计入上限但不存真值；`NO_SALE` 有真值；
  - 只读查询：`GameFilter`（起止时间、场地/角色/箱/buff、估价/出价模型与估价配置、胜负/退出、成交价/实际价值/收益闭区间）、`list_games` 分页、`count_games`、`get_game` 完整等值详情、`item_occurrences`（仅真值网格、重复计次、排除 `item_id=0`）；读事务快照保证 total/当页/详情一致；
  - 运行溯源：`RunConfig.provenance`（可选 `RunProvenance`）保存应用/图鉴/权重/校准/布局版本与两个 `ModelSnapshot`；出价模型契约新增只读 `config_snapshot()`，`simple_linear` 从实际设置输出全部 11 个参数；未装配/未提供时明确为“未采集”，不伪造默认值；
  - 边界：P5 交付时无 UI/真实装配/P7 路径与版本采集；P6 已接入对局数据页与模型/溯源装配，真实 Eye/Hand、整局运行与打包仍属 P7。最后一回合对手出价、DARK 对手金额、他人逐回合道具当前上游不可得，不补造；跨进程未落库崩溃按用户决定不设 outbox，只损失当前一局。详细 schema、API 与边界见 [src/nte_auction/storage/README.md](src/nte_auction/storage/README.md) 与 [docs/P5实现报告.md](docs/P5实现报告.md)；
- **桌面 UI 与应用层** `src/nte_auction/ui/`、`src/nte_auction/app/`（P6）
  - PySide6 6.12 三标签桌面端；**2026-12-20 按用户反馈重做 UI**（紧凑、无滚轮调值、无模型私有参数界面）：**主界面**为欢迎标题 + 单行就绪摘要（就绪 pill、估价/出价模型名、图鉴数与两个入口）；**自动拍卖**为紧凑配置 + 状态条；**对局数据**为紧凑四行筛选 + 分页列表 + 面向用户的摘要详情 + 真值藏品统计；
  - 自动拍卖表单：基础三字段/模型与配置档/预算修正与六项特别预算/退出策略与 R1~R6 阈值/举报开关/R1~R5 道具/最多连续局数与一次性确认均压紧同排；**原“出价模型高级参数”（11 项，含“天黑了”R1~R6 百分比）整块从界面移除**，`collect_draft` 固定取所选目录模型的 `default_settings`（后端配置能力按用户指示后续再删）；按重发的原提示词恢复 **? 帮助图标**（估价/出价模型、使用道具、总格数、举报逃跑判定、出价修正值与系数、特别关注藏品预算）和**所选模型只读介绍**；其余旧长帮助/口径/检查清单/更新说明全部删除；
  - **全局滚轮**：`ui/wheel_guard.py` 拦截数值框、下拉、日期与标签栏（含其内部编辑器）的滚轮并转发给所在滚动区；滚动时不会改值，表格/详情滚动与键盘/程序性设置不受影响；
  - R1~R5 道具页（**无 R6 道具页**，R6 恒 `no_instrument`）：有序勾选/顺序号/上移下移/取消重选排最后；直接使用/条件使用/候补；最多 3 条条件（6 类条件、完整 25 形状、6 品质、箱子/buff、0=不设限、不限制互斥）与 ALL/ANY；仪器组变更清理失效道具并提示；未选道具时方式置灰、只条件模式显示条件区；运行中锁表单；开始防重复、停止在安全检查点生效；
  - 应用层：`ModelCatalog`/`assemble_models` 从**实际模型**生成快照与 `RunProvenance`（应用/图鉴 schema+规范摘要/权重摘要/校准/布局版本；`provenance=None` 明确未采集）；`build_run_config` 把草稿映射为不可变 `RunConfig` 并聚合字段级中文错误；`AutoRunWorker` 单 daemon 工作线程 + `poll()` 增量事件/终态，run_id 隔离、停止/重启/异常/关闭有测试；运行中关闭窗口会请求安全停止并在终态后自动关闭；Windows 命名互斥量单实例锁；
  - 对局数据页：本地自然日→UTC aware 闭区间、全筛选/负收益/空 vs 0 校验、分页保持已提交筛选；**详情改为用户摘要**（结果、购买方、成交/实际价值/收益/奖励金、对局设置显示名、关键回合表、最终真值藏品），删除 `RunConfig` 明细、`RunProvenance`/参数快照、原始快照/动作回执/英文枚举/口径注脚；EXITED 只说明退出且不伪造结算/真值；同筛选跨页真值统计、空态/错态/坏库不崩溃、HTML 转义；列表/详情只读；
  - P6 原 **236 项测试**为历史计数（见 [P6实现报告](docs/P6实现报告.md)）；UI 重做后的测试/验证见 [P7实现报告](docs/P7实现报告.md) §5.5 与 §6；
- **P6 边界（历史，已由 P7 部分接线）**：P6 交付时真实 `EyePort`/`HandPort`、会话工厂、动作账本与游戏未接线；P7 已接入（见下一条与 [P7实现报告](docs/P7实现报告.md)）。P6 未暴露的 `required_min_assets` 在 P7 仍未暴露；`max_games` 已在 P7 自动拍卖页暴露（默认 1）；`TimingConfig` 仍未暴露。估价私有规则/权重不做通用表单编辑（配置档 + 完整快照）；历史页无导出/排序/时区选择/异步查询；单实例仅当前 Windows 用户会话。详见 [app/README.md](src/nte_auction/app/README.md)、[ui/README.md](src/nte_auction/ui/README.md) 与 [P6实现报告](docs/P6实现报告.md)；
  - **P7（进行中，未验收）**：真实 `GameEye`/`GameHand`/`RealRunSessionFactory`、环境预检与启动自检、运行日志/失败帧、单实例/停止语义、UI 实机运行态、打包脚本与离线校验已实现；感知补强：结算勾选徽章遮罩 EXACT、R2 历史 K/M 缩写/0/合法小出价 1、天黑了 R2+ 彩色名次药丸、结算可选胜者帮手、仪器实际卡片核对；性能：快速区域探针（页面约 95ms、金额回读约 61ms）、三页网格只抓屏+模板合并（约 1.15s）、回合页单次全图 OCR 与 1.5s 观察缓存，game4 无道具 R1 从页面确认到提交约 18.5s（旧 game2 约 51.3s）。**最新合入**：`resources/database/instruments.json` 成为唯一仪器图鉴（6 组/20 仪器/组内顺序/费用/说明，枚举/UI/策略/打包自动跟随；删除旧 `仪器.txt`）；`LiveSetupController` + `SetupPreparationPort` 接入真实会话，单面板按“先补全当前组→重载/滚动→目标组名+右侧前 5 行仪器指纹核对→使用/仅购买时确认→回主页确认”准备，含稳定抓屏 + 小区域 OCR 只读轮询与延迟等待；**2026-12-20 19:xx 按用户反馈重做 UI**（见上）；**21:45 修复 R1 5 件组用仪器被顶部归零点击误关窗**（仅 6 件组回顶，3/5 件组不点滚动条列），至尊组 `超级鉴定仪器` 已实机验证成功（P7 报告 §5.7）；**22:05 修复 R2 天黑了彩色名次药丸造成的 `history_complete=False` 阻塞，并查实 R1 网格 mismatch 是仪器揭示动画前后 HUD 基准/三页状态错位而非网格识别；新增用道具后动画等待、网格预滚/回顶采样、纯网格 ROI 稳定判据、`data/debug_mode` 拼接图落盘与 `scripts/grid_sample_debug.py` 手动采样脚本**（§5.8）；**23:1x 按用户 5 次脚本实测反馈，把固定切片（R1–8/R9–18/R19–25 → 566×1410）、信任抓图（小仓/空仓不因重复/空页中止）同步进生产 `grid.py`/`live_eye.py`**；**23:xx 进一步简化：删除自动中页对齐、coverage/重复页/空页拦截、固定优先+旧 fallback、单页诊断、`FrameTransform`/cover 归一化与 `--content-rect`，只保留严格 1920×1080 与固定切片直拼（`merge_grid_pages` 为唯一入口，见 §5.9）；新增 `test_p7_fixed_grid.py`**。**生产同步后的完整自动化实机复测、UI 重做后实机复测尚未进行；旧 exe 未重建**；实机此前已跑到 R1 出价提交、R2 流程与结算读取，**尚无成功保存整局记录**，R2+ 完整流程、退出/补全/多局、最终 exe 与自检待完成。详见 [P7实现报告](docs/P7实现报告.md)；

## 目录结构

```text
src/nte_auction/
├─ common/                 公共基础设施（资源、日志、调试）
├─ domain/                 只读领域类型：配置、观测、回执、策略结果、对局记录、枚举
│  └─ provenance.py         运行溯源 RunProvenance（模型快照/版本，P5）
├─ models/
│  ├─ base.py              模型泛型抽象基类
│  ├─ contracts.py         模型共享契约（FieldBuff、回合范围、回合系数）
│  ├─ snapshot.py          模型只读参数快照 ModelParameter/ModelSnapshot
│  ├─ geometry.py          25×10 网格几何常量/类型
│  ├─ catalog.py           共用图鉴对象池接口与 JSON 加载器
│  ├─ valuation/           估价模型契约、配置、接口、占位实现与单格均价模型实现
│  └─ bidding/             出价模型公共层（共享契约/抽象基类/预算/价值视图）
│     └─ simple_linear/    第一版 simple_linear 出价模型（设置/对手预判/选择/退出/兜底）
├─ perception/             眼睛：frame/window/capture/ocr/page/hud/grid/observe + vendor
├─ agent/                  手：layout/window/input/hand（P4 输入、窗口守卫与固定动作）
├─ app/                    P6 应用层：路径/模型目录/草稿映射/快照溯源/历史服务/运行宿主/单实例
├─ ui/                     P6 桌面 UI：三标签、自动拍卖页、对局数据页、主题/入口
├─ adapter/                同回合观测 → 模型输入纯装配器 + P3/P4 感知安全适配
├─ automation/             神经中枢：状态机、纯策略、安全账本、时间预算、端口
├─ storage/                SQLite 对局历史库（schema/迁移、写入、只读查询、溯源）
└─ resources/
   ├─ database/            图鉴 SQLite、仪器图鉴 instruments.json（唯一数据源）、技能/藏品文本资料
   └─ models/              共用图鉴 JSON 与估价模型配置
```

## 测试

```bash
PYTHONPATH=src python3 -m unittest tests.test_framework tests.test_single_cell_average tests.test_bidding tests.test_model_snapshot tests.test_valuation_snapshot tests.test_bidding_simple_linear tests.test_automation_engine tests.test_automation_policies tests.test_action_ledger tests.test_adapter_inputs tests.test_automation_integration tests.test_perception_frames tests.test_perception_hud tests.test_perception_grid tests.test_perception_adapter tests.test_perception_live_guard tests.test_perception_replay tests.test_perception_cli tests.test_agent_guard tests.test_agent_hand tests.test_perception_p4 tests.test_storage_store tests.test_storage_query tests.test_storage_provenance tests.test_storage_stress tests.test_storage_integration tests.test_app_model_catalog tests.test_app_config_builder tests.test_app_runner tests.test_app_single_instance tests.test_app_bootstrap tests.test_app_history tests.test_ui_home tests.test_ui_auto_page tests.test_ui_history tests.test_ui_shell tests.test_ui_wheel_guard tests.test_ui_layout_contract -q
```

默认 P1–P6 套件共 **850 项测试通过**（P1–P5 原有 614 + P6 新增 236；194.7 秒）。
**P7 后全量（UI 重做前历史记录，2026-12-20 18:21）**：
`PYTHONPATH=src QT_QPA_PLATFORM=offscreen .venv\Scripts\python.exe -B -m unittest discover -s tests -p "test_*.py" -q`
→ **1017 项：1016 通过、4 跳过、1 失败（331.379 秒）**。唯一失败是旧
`dist/妮夏宝贝.exe` 的静态校验：旧归档缺少新 `instruments.json`（用户要求暂停
打包后的预期旧构建差异；源码/离线测试本身通过）。P7 新增覆盖包括真实接线/
路径自检/UI 运行态/打包静态校验/快速探针/真实回合与结算夹具/bug1 顺序/限次失败/
JSON 仪器图鉴/单面板实时准备等；跳过项为需显式开启的旧版全量 OCR 回放与实机
exe 自检。此前 bug1 回归为 994 项通过、skipped=5（见 P7 报告 §6）。
**2026-12-20 UI 重做（含 20:22 按原提示词补正）后**：UI 六个模块 **128 项 OK**（25.5 秒；含滚轮、紧凑布局、
帮助图标/模型只读介绍、历史摘要/转义、无旧长文案）；应用/自检/P7 runtime **130 项 OK**（15.5 秒）。全量
`unittest discover` 在本机被游戏高负载拖慢，两次运行 >17 分钟未结束且无失败输出，本轮
未完成，不作全量通过结论；游戏空闲后应按全量命令补跑（详见 [P7 实现报告](docs/P7实现报告.md) §6）。
**2026-12-20 23:xx 严格 1080p 与固定切片简化后定向回归（本次实测）**：网格 34 项（`test_perception_grid` 29 + `test_p7_fixed_grid` 5）、`test_p7_settlement_grid` 11 项、`test_perception_replay` 9 项（skip 1）、`test_p7_live_eye` 22 项、`test_p7_live_setup` 14 项、`test_perception_frames` 45 项、`test_perception_cli` 3 项均通过；未重跑全量 discover，未重新实机复测，旧 exe 未重建（见 [P7实现报告](docs/P7实现报告.md) §5.9）。
P4 计数：agent 守卫/手 58 + P4 感知/适配 59；P5 存储 71 = 核心 34 + 查询 23 +
溯源 11 + 压力/并发 2 + P2 引擎真实集成 1。P6 计数：应用层 123 + UI 113（见上
与 [P6实现报告](docs/P6实现报告.md)）。运行 `skipped=1`（需显式开启的全量 35 张
OCR 页面分类）；若游戏未运行则再多跳过实机定位用例。设置
`NTE_PERCEPTION_FULL_REPLAY=1` 可再跑全部 28 张当前版本 + 7 张旧截图分类回放
（约 110 秒）。测试不依赖游戏必须运行；SQLite 全部使用临时库/内存库，不触碰
运行目录历史数据。UI 测试全部使用 `QT_QPA_PLATFORM=offscreen`，无需真实游戏
（见 [ui/README.md](src/nte_auction/ui/README.md)）。

## 规则与规范

- [docs/游戏规则.md](docs/游戏规则.md)
- [docs/代码规范.md](docs/代码规范.md)
- [docs/文档规范.md](docs/文档规范.md)

## 下一步

1. **P7 实机收尾（按用户测试指导思想）**：先对最新合入做单点/主页准备实测
   （测什么+正常现象先告知用户；当前主页 `超级估值仪器组` 未开局），再走完整流程；
   遇 Bug 先定向复现/修复/单点验证。顺序：准备阶段单点 → 开始匹配 → R1 用仪器/
   采集/估价/出价/提交 → R2+ 多回合（含“天黑了”）→ 结算保存/离开 → 退出阈值局 →
   自动补全 → 连续多局/长时运行；
2. **打包按用户指示暂停**：等代码调好/确认后再通知 packager 执行 `--clean` 重建、
   静态校验、单次隐藏 `--self-test`（事先提醒 UAC/SmartScreen），更新 SHA/大小/证据；
3. 最终全量回归、独立审查、更新根/模块 README 与 P7 报告、git 提交并提交验收；
4. 真实数据积累后回填先验/权重与出价模型校准。
