# 领域对象（domain）

> 状态：P2 已完成（2026-12-19）；P5 增补 `RunProvenance`、P6 已由应用层填充快照/溯源；
> P7（2026-12-20）仪器枚举改为由 `resources/database/instruments.json` 生成。
> 只包含冻结值对象、枚举和轻量校验；不依赖
> `automation`/`adapter`/`perception`/`agent`/`ui`，不做运行期 IO 或流程决策
> （仅 `enums.py` 导入时由包内 JSON 图鉴生成仪器枚举）。

相关文档：[神经中枢](../automation/README.md)、
[模型契约](../models/README.md)、
[实施计划](../../../docs/系统实施计划评审稿.md)。

## 1. 文件与职责

| 文件 | 内容 |
|---|---|
| `enums.py` | 页面 `PageKind`、会场 `Venue`、由 JSON 目录生成的 20 种仪器 `InstrumentId` / 6 个仪器组 `InstrumentGroup`（含顺序、费用属性）、货箱 `BoxType`、退出/条件/分支/回执/账本/运行/回合状态、`RunEndReason` 等 |
| `config.py` | `TimingConfig`、`ConditionRule`、`InstrumentPolicy` 及工厂、`RunConfig`、`RunRequest` |
| `observations.py` | `PageObservation`、`SetupObservation`、`RoundObservation`、`ReportObservation`、`BidAmountObservation`、`SettlementObservation`、`PreflightReport`、`SaveResult` |
| `actions.py` | `InputReceipt`、`ActionRecord`、`ActionLedgerEntry`、`ActiveGameMarker` |
| `decisions.py` | 条件/道具/退出/最终出价计划，`ValuationRecord`、`BiddingRecord`、`ReportCheckRecord` |
| `provenance.py` | `RunProvenance`：可选运行溯源（实际模型参数快照 `ModelSnapshot`、版本/摘要），P5 落库 |
| `records.py` | `RunSnapshot`、`RunEvent`、`RunOutcome`、`RoundRecord`、`GameRecord`、`RunRecord` |

`domain` 允许引用模型公开只读契约：`GridItem`、`InfoObservation`、`FieldBuff`、
`Player`、`AssistantRole`、`BudgetRule`、`ValueDistribution`、`Reliability`、
`BiddingIntent`。不引用具体估价/出价模型实现。

## 2. 约束与约定

- domain 的数据类均为 `@dataclass(frozen=True, slots=True)`，构造时做运行时校验；
  输入非法即 `ValueError`。嵌套的 `BudgetRule` 来自模型公共层，其映射字段用
  `MappingProxyType` 保持只读。
- 值类型字段（`int`/`float`/`bool`）不使用 `None` 作缺失值；引用类型（枚举、对象、
  字符串、容器）才允许 `T | None`。
- 枚举值是可持久化/可比较的稳定字符串（多为中文游戏名或英文状态值）；
  历史库/账本不存 Python 枚举隐式编号。
- `RoundObservation` 是**同一回合的完整累计快照**；模型输入是“观测→模型输入”的适配结果，
  不在 domain 里完成。
- `RoundObservation.buff/box` 允许缺失；缺失时不伪造 `FieldBuff.STANDARD`。正式构造
  模型输入前，估价器/出价器要求 `buff` 已读；条件判断按“缺失则该行不成立”处理。
- `system_estimate == 0` 沿用公共契约表示“未读到”；不参与阈值退出/正阈值条件。
- `RunConfig` 是不可变快照，内含预算规则、每回合道具策略（长度 6，R6 必须 `NONE`）、
  退出策略、6 回合阈值、举报开关、最小资产、可选的 `max_games`（0=不限）与
  `TimingConfig`。`RunRequest` 额外带 `run_id` 与一次性的 `confirm_pending_clear`。
- P5 给 `RunConfig` 增加末尾可选字段 `provenance: RunProvenance | None = None`。
  非 `None` 时必须是 `RunProvenance`，且 `valuation_model.model_id` /
  `valuation_model.config_name` / `bidding_model.model_id` 分别等于
  `valuation_model_id` / `valuation_config` / `bidding_model_id`；
  `bidding_model_id="simple_linear"` 时 `bidding_model.config_name` 必须为空串；
  `valuation_model` 若含 STRING 参数 `weights_digest`/`calibration_version`，必须与
  顶层同名字段一致（当前 `single_cell_average` 两参数都必须存在）；`None` 表示
  **明确未采集**（旧 P2 配置兼容），不得用默认模型参数或猜测版本伪造。
- `RunProvenance`（`provenance.py`）字段全部必需且非空：`app_version`、
  `catalog_schema_version`（>=1）、`catalog_digest`、`weights_digest`、
  `calibration_version`、`layout_version`、`valuation_model: ModelSnapshot`、
  `bidding_model: ModelSnapshot`。`ModelSnapshot`/`ModelParameter` 来自
  `models.snapshot`：模型 ID、配置名、有序类型化参数（INT/FLOAT/BOOL/STRING/
  INT_TUPLE/FLOAT_TUPLE）；P5 保存/还原，P6 已在 `app/assembly.py` 从实际模型与
  资源填充（P7 接线沿用同一组模型）。
  两个模型均有只读 `config_snapshot()`：出价模型取 `BiddingModel` 实际设置
  （simple_linear 11 项），估价模型取 `EstimationModel` 实际配置/参数/权重摘要
  （单格均价默认 19 项，`WeightTable.digest_sha256()`）。详见
  [storage/README.md](../storage/README.md) §4 与
  [models/README.md](../models/README.md)。
- `RunConfig` 会校验策略使用的仪器属于所选仪器组；`InstrumentPolicy` 条件最多 3 条；
  `ConditionRule` 按类型拒绝无关字段；`TimingConfig.bid_reserve_seconds` 必须小于
  每回合预算。
- **仪器清单唯一数据源是 JSON**（[`common/instrument_catalog.py`](../common/instrument_catalog.py)
  加载 [`resources/database/instruments.json`](../resources/database/instruments.json)）：
  `InstrumentId`/`InstrumentGroup` 成员、`.value`、`.instruments` 顺序与
  `INSTRUMENT_COSTS` 都在导入时由目录生成并校验。只支持官方 6 组/20 仪器；
  组内顺序用于局内仪器行定位，不能重排。改清单/费用/顺序只改 JSON，不要在
  domain 再手写一份；`tests/test_instrument_catalog.py` 锁定当前官方内容。

## 3. 关键对象速查

### 3.1 观测（observations）

`PageObservation(page, round_no=0, stable, foreground, window_ok)`：
页面类型独立于回合号。`AUCTION_ROUND` 必须带 `1..6` 回合号；`is_trustworthy`
要求稳定、窗口正常且在前台。

`RoundObservation`：

```text
round_no, venue, assistant, box, buff,
players: tuple[Player, ...] (恰好 4 人、恰好 1 名自己),
grid: tuple[GridItem, ...], infos: tuple[InfoObservation, ...],
system_estimate, assets, used_instrument_this_round: InstrumentId | None
```

`SetupObservation` 是拍卖主页的场地/角色/仪器组/可用仪器/资产观测；
`instrument_group=None` 表示已确认当前**未装备**仪器组（主页“请选择仪器组合”
占位；不是读取失败），此时 `available_instrument_ids` 必须为空。主界面上的
“选择会场/仪器组弹层”等真实确认框仍需被识别为对应弹层，不能当正常准备页。
`SettlementObservation` 含 `GameResult`（自己赢/他人赢/流拍）、胜者、成交价、
实际价值、收益、奖励金、最终真值网格；`ReportObservation` 的等级 0 表示已退出；
`BidAmountObservation` 是金额回读的页面/回合/金额/质量。

### 3.2 动作与账本（actions）

`InputReceipt(attempt_id, action, target, round_no, dispatch_status, sent_at, error)`：
`NOT_SENT` 明确没发；`SENT` 只代表已发送；`UNCERTAIN` 按可能已生效处理。
`sent_at` 为单调时钟秒。`ActionRecord` 再关联可选 `ledger_status` 与
`effect_confirmed`。

`ActionLedgerEntry` 含 `run_id/game_id/round_no/attempt_id/kind/target`、可选
`instrument_id`、出价 `amount/original_amount` 与状态时间；`ActiveGameMarker`
表示尚未正常结束/保存的对局，用于跨进程提示。

### 3.3 决策与记录（decisions / records）

- `ConditionOutcome` / `ConditionEvaluation`：逐条条件结果、组合方式、采用的总格数
  是否精确、是否整体满足；R1 (`previous_round=0`) 只能不满足。
- `InstrumentDecision`：模式、选中分支、选中仪器或 `InstrumentSkipReason`；
  R6 选中仪器会在构造时被拒绝。
- `ExitDecision`：`requested` 与 `ExitDecisionReason` 各自校验一致。
- `FinalBidPlan`：`original_bid`、`assets`、`final_bid`、`allowed`、
  `clamped_by_assets`、`rejection`；允许时 `final_bid == min(原值, 资产)`。
- `ValuationRecord` / `BiddingRecord`：持久化用结构化摘要，**不含**模型自然语言
  `reason`。`RoundRecord` 串起最终快照、条件/道具证据、估价、举报、出价/退出动作、
  安全门结果与 `RoundOutcome (BID_CONFIRMED/EXITED)`。
- `GameRecord`：`run_id/game_id/game_index/config/started_at/finished_at/end_kind/
  result/rounds/settlement`；正常结算每回合为 `BID_CONFIRMED`，退出局最后回合为
  `EXITED` 且无 `settlement/result`，没有真值网格。`config` 携带可选的
  `RunProvenance`，因此 P5 历史库的完整往返包含运行溯源。
- `RunRecord`：一次运行的汇总，包含已保存 `games` 与可选 `unsaved_game`；
  `RunSnapshot` 给 UI；`RunEvent` 有递增序号与状态；`RunOutcome` 是 `run()` 返回值。

这些记录是后续 P5 历史库的数据来源；P5 的 SQLite 映射/存放不在 domain 中。
