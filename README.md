# nte-auction（异环《即刻落槌》竞拍辅助）

《异环》「即刻落槌」竞拍玩法的辅助工具。当前处于 **新模型框架 + 单格均价估价 + 第一版出价模型阶段**：
旧模型/感知/应用代码已清理；Phase A 框架调优、Phase B 单格均价模型与第一版出价模型已完成，下一步为 Phase C 对局数据库与真实数据校准。

## 当前完成部分

- **模块文档**
  - [src/nte_auction/models/README.md](src/nte_auction/models/README.md)：模型架构、框架/契约/配置、命名/类型/对象池/权重边界、后续模型与抽样似然约定
  - [src/nte_auction/models/valuation/single_cell_average/README.md](src/nte_auction/models/valuation/single_cell_average/README.md)：单格均价模型设计、公式、修正规则与参数
  - [src/nte_auction/models/bidding/README.md](src/nte_auction/models/bidding/README.md)：出价模型公共规范（共同要求、共享契约、`BiddingModel` 基类、预算/价值视图工具）
  - [src/nte_auction/models/bidding/simple_linear/README.md](src/nte_auction/models/bidding/simple_linear/README.md)：第一版 `simple_linear` 出价模型的算法、默认参数、示例与限制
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
  - 单格均价基线模型：`SingleCellAverageModel`（`models/valuation/single_cell_average/`）——独立权重表、特殊剥离、A_N/B_N、D/C_N/F1/F2 情报修正、确定性 MC 分布；预置权重资源 `resources/models/valuation/single_cell_average/weights.json`
  - 出价模型公共层：`models/bidding/`——共享契约、抽象基类 `BiddingModel`、通用 `BudgetRule` / `compute_budget`、`ValueView`；各模型放在 `models/bidding/<model_name>/`
  - 第一版出价模型 `simple_linear`：`SimpleLinearBiddingModel`（`models/bidding/simple_linear/`）——预算/特殊物品修正、天黑了固定比例、对手 H 三档场景、拿下/黏人/观望/自然装糖的候选评估、退出建议、只读 `SimpleLinearSettings`、异常兜底与 trace；只实现 `forward`
- **公共基础设施** `src/nte_auction/common/`
  - 资源定位（`importlib.resources`）
  - 日志：`get_logger` / `configure_logging` / JSON Lines
  - 调试轨迹：`DebugTrace` / `trace_scope` / JSONL 落盘
- **预留模块**：`perception/`（眼睛）、`agent/`（手）、`ui/`、`adapter/`
  - 第三方识别资源保留在 `src/nte_auction/perception/vendor/`（来源与许可见 [src/nte_auction/perception/README.md](src/nte_auction/perception/README.md)）

## 目录结构

```text
src/nte_auction/
├─ common/                 公共基础设施（资源、日志、调试）
├─ models/
│  ├─ base.py              模型泛型抽象基类
│  ├─ contracts.py         模型共享契约（FieldBuff、回合范围、回合系数）
│  ├─ geometry.py          25×10 网格几何常量/类型
│  ├─ catalog.py           共用图鉴对象池接口与 JSON 加载器
│  ├─ valuation/           估价模型契约、配置、接口、占位实现与单格均价模型实现
│  └─ bidding/             出价模型公共层（共享契约/抽象基类/预算/价值视图）
│     └─ simple_linear/    第一版 simple_linear 出价模型（设置/对手预判/选择/退出/兜底）
├─ perception/             眼睛（占位；vendor 资源保留）
├─ agent/                  手（占位）
├─ ui/                     UI（占位）
├─ adapter/                感知/记录 ↔ 模型输入适配（占位）
├─ storage/                对局数据持久化设计（SQLite，规划中）
└─ resources/
   ├─ database/            原始图鉴/技能/仪器文本资料
   └─ models/              共用图鉴 JSON 与估价模型配置
```

## 测试

```bash
PYTHONPATH=src python3 -m unittest tests.test_framework tests.test_single_cell_average tests.test_bidding tests.test_bidding_simple_linear -q
```

## 规则与规范

- [docs/游戏规则.md](docs/游戏规则.md)
- [docs/代码规范.md](docs/代码规范.md)
- [docs/文档规范.md](docs/文档规范.md)

## 下一步

1. Phase C：实现 SQLite 对局数据库与真实数据采集/统计（至少 50 局：场地、箱子、场地 buff、每回合技能/道具后的网格完整图、结算网格图）；
2. 回填先验/权重校准与回测（包括出价模型的对手 H 场景先验、开局比例、黏人/退出阈值）；
3. 实现「结构化贝叶斯拆分 + 条件推断」真实估价模型；
4. 重建眼睛、手、UI（出价模型第一版已就绪，后续按数据校准）。
