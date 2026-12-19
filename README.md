# nte-auction（异环《即刻落槌》竞拍辅助）

《异环》「即刻落槌」竞拍玩法的辅助工具。当前处于 **P1–P3 已完成** 阶段：
P1 模型/公共契约修订、P2 领域对象/中枢状态机/动作账本、P3 感知层“眼睛”与真实适配器
均已完成；P3 已用旧截图和当前版本 28 张截图完成离线回放、三页网格对账与真实模型输入
重放，等待验收。下一步为 P4 真实手（输入）与页面操作。

## 当前完成部分

- **模块文档**
  - [src/nte_auction/models/README.md](src/nte_auction/models/README.md)：模型架构、框架/契约/配置、命名/类型/对象池/权重边界、后续模型与抽样似然约定
  - [src/nte_auction/models/valuation/single_cell_average/README.md](src/nte_auction/models/valuation/single_cell_average/README.md)：单格均价模型设计、公式、修正规则与参数
  - [src/nte_auction/models/bidding/README.md](src/nte_auction/models/bidding/README.md)：出价模型公共规范（共同要求、共享契约、`BiddingModel` 基类、预算/价值视图工具）
  - [src/nte_auction/models/bidding/simple_linear/README.md](src/nte_auction/models/bidding/simple_linear/README.md)：第一版 `simple_linear` 出价模型的算法、默认参数、示例与限制
  - [src/nte_auction/domain/README.md](src/nte_auction/domain/README.md)：只读领域对象、策略结果、动作回执与对局记录
  - [src/nte_auction/automation/README.md](src/nte_auction/automation/README.md)：神经中枢分块、两级状态机、安全门、时间预算、动作账本与停止语义
  - [src/nte_auction/adapter/README.md](src/nte_auction/adapter/README.md)：同回合观测 → 估价/出价模型输入的纯装配器
  - [src/nte_auction/common/README.md](src/nte_auction/common/README.md)：公共基础设施（资源/日志/调试）
  - [src/nte_auction/storage/README.md](src/nte_auction/storage/README.md)：对局数据持久化（SQLite，规划中）
  - [src/nte_auction/perception/README.md](src/nte_auction/perception/README.md)：感知层规划、第三方识别资源与许可说明
- **规则与代码规范**
  - [docs/游戏规则.md](docs/游戏规则.md)
  - [docs/代码规范.md](docs/代码规范.md)
  - [docs/文档规范.md](docs/文档规范.md)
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
  - 窗口定位 + 只读抓屏（前台守卫）、1920×1080 cover 归一化与双向坐标映射、Frame 质量/帧号/批次/时间戳；
  - RapidOCR 全图 + 固定区域 rec-only；页面分类（首页/回合/结算/举报/退出确认/大世界）与 HUD 解析（buff、箱子、四玩家、历史/名次、余额、估价、倒计时、情报、结算值、举报等级）；
  - 顶/中/底三页网格对齐、覆盖检查、25×10 重建、`GridItem` 转换、与当前估价对账；旧三页/当前版本新三页均 `EXACT`（108,307 / 165,996）；结算全揭盲三页如实 `MISMATCH`、`verified=False`（不作出价真值）；
  - `adapter.perception` 严格校验同回合/完整/对账后组装领域观测与模型输入；`python -m nte_auction.perception.observe` 提供只读观察/回放 CLI（不输入）；
  - 只读旧三页与新三页经真实 `single_cell_average` / `simple_linear` 成功重放（R1 天黑了，出价 716,374）；
  - 详细口径、实机边界与已知限制见 [src/nte_auction/perception/README.md](src/nte_auction/perception/README.md)；
- **预留模块**：`agent/`（手）、`ui/`、`storage/`（SQLite 历史库）
  - 第三方识别资源保留在 `src/nte_auction/perception/vendor/`（来源与许可见 [src/nte_auction/perception/README.md](src/nte_auction/perception/README.md)）

## 目录结构

```text
src/nte_auction/
├─ common/                 公共基础设施（资源、日志、调试）
├─ domain/                 只读领域类型：配置、观测、回执、策略结果、对局记录、枚举
├─ models/
│  ├─ base.py              模型泛型抽象基类
│  ├─ contracts.py         模型共享契约（FieldBuff、回合范围、回合系数）
│  ├─ geometry.py          25×10 网格几何常量/类型
│  ├─ catalog.py           共用图鉴对象池接口与 JSON 加载器
│  ├─ valuation/           估价模型契约、配置、接口、占位实现与单格均价模型实现
│  └─ bidding/             出价模型公共层（共享契约/抽象基类/预算/价值视图）
│     └─ simple_linear/    第一版 simple_linear 出价模型（设置/对手预判/选择/退出/兜底）
├─ perception/             眼睛：frame/window/capture/ocr/page/hud/grid/observe + vendor
├─ agent/                  手（占位）
├─ ui/                     UI（占位）
├─ adapter/                同回合观测 → 模型输入纯装配器 + P3 感知安全适配
├─ automation/             神经中枢：状态机、纯策略、安全账本、时间预算、端口
├─ storage/                对局数据持久化设计（SQLite，规划中）
└─ resources/
   ├─ database/            原始图鉴/技能/仪器文本资料
   └─ models/              共用图鉴 JSON 与估价模型配置
```

## 测试

```bash
PYTHONPATH=src python3 -m unittest tests.test_framework tests.test_single_cell_average tests.test_bidding tests.test_bidding_simple_linear tests.test_automation_engine tests.test_automation_policies tests.test_action_ledger tests.test_adapter_inputs tests.test_automation_integration tests.test_perception_frames tests.test_perception_hud tests.test_perception_grid tests.test_perception_adapter tests.test_perception_live_guard tests.test_perception_replay tests.test_perception_cli -q
```

共 **368 项测试**：P1 模型/框架 69 + P2 94 + P3 205（帧/坐标 48、OCR/HUD 65、
网格/对账 33、感知适配器 33、实时抓屏守卫 12、真实夹具回放 11、CLI 3）。默认
套件跳过 2 项（当前未打开游戏窗口的实机定位测试；需显式开启的全量 35 张 OCR
页面分类）。设置
`NTE_PERCEPTION_FULL_REPLAY=1` 可再跑全部 28 张当前版本 + 7 张旧截图分类回放
（约 108 秒）。测试不依赖游戏必须运行或 SQLite。

## 规则与规范

- [docs/游戏规则.md](docs/游戏规则.md)
- [docs/代码规范.md](docs/代码规范.md)
- [docs/文档规范.md](docs/文档规范.md)

## 下一步

1. P4：手与页面固定动作（窗口守卫、金额回读、退出/举报、场地/仪器组/补仪器、准确的网格滚动三页采集）；
2. P5：SQLite 对局历史库（局末一次保存、最近 10000 局、查询入口）；
3. P6：桌面 UI；P7：端口连线、实机单步/短跑验收、PyInstaller 打包；
4. 真实数据积累后回填先验/权重与出价模型校准。
