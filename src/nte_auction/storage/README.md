# 对局数据持久化（SQLite）

> 状态：**P5 已完成并验收（2026-12-20）**。`src/nte_auction/storage/` 提供
> 版本化 SQLite 历史库：整局一次事务写入、10000 局保留、只读筛选/分页/详情与
> 真值藏品统计。P6 已接入只读对局数据页与模型/运行溯源装配；真实游戏/运行会话与
> 打包装配仍属 P7。运行期安全动作账本仍是独立的 JSON 文件（见
> [automation/README.md](../automation/README.md)），不属于历史库。

相关文档：
- [P5 实施摘要](../../../docs/P5实现报告.md)
- [实施计划 P5](../../../docs/系统实施计划评审稿.md)
- [领域记录与 RunProvenance](../domain/README.md)
- [模型参数快照契约](../models/snapshot.py)、[出价模型 README](../models/bidding/README.md)
- [运行期安全动作账本](../automation/README.md)

## 1. 入口与文件

```python
from pathlib import Path

from nte_auction.domain.records import GameRecord
from nte_auction.storage import (
    GameFilter, HistoryOutcome, IntRange, SqliteGameStore,
)

store = SqliteGameStore(Path("data/auction.sqlite3"))  # 默认路径见下
result = store.save_game(record)                       # SaveResult；不向调用方抛 IO 异常
assert result.ok
page = store.list_games(GameFilter(outcome=HistoryOutcome.NO_SALE), limit=50)
record_again = store.get_game(record.game_id)          # GameRecord | None
occurrences = store.item_occurrences()                 # 只来自最终真值网格
store.close()                                          # 也支持 with
```

| 文件 | 职责 |
|---|---|
| `store.py` | `SqliteGameStore`：连接/事务/锁/保留上限/公开写入与只读查询 |
| `migrations.py` | schema v1 DDL、`Migration`、`PRAGMA user_version` 事务迁移 |
| `writer.py` | `GameRecord →` 规范化行映射、行优先真值排序、10000 局淘汰 SQL |
| `reader.py` | 只读 SELECT：筛选/摘要/统计、完整 `GameRecord` 重建与坏数据校验 |
| `query.py` | 查询值对象：`GameFilter`、`IntRange`、`GameSummary`、`GamePage`、`ItemOccurrence` |
| `codecs.py` | 枚举 `.value`、UTC 微秒时间戳、文本参数编码、情报类型存储码 |
| `errors.py` | `StorageError` / `SchemaVersionError` / `StorageDataError` / `StorageClosedError` |
| `__init__.py` | 公开入口与常量 |

- 默认路径：`default_database_path() = Path.cwd() / "data" / "auction.sqlite3"`；
  数据库 **不进入包资源**。P7 打包后必须由应用装配入口把运行目录固定为 exe 所在
  目录，并把显式 `Path` 传给构造函数；测试一律传临时路径或 `Path(":memory:")`。
- 连接为 `WAL + synchronous=NORMAL`、`foreign_keys=ON`、`busy_timeout=5000ms`；
  一个 store 实例持有一个连接并用 `RLock` 串行化读写，**可由多个线程共同使用**；
  查询方法只发 SELECT，多语句查询包在同一读事务中。
- `SqliteGameStore.save_game(record)` 满足 P2 `GameStorePort`；`save_game` 不自动
  重试（重试次数由 `TimingConfig.save_max_attempts` 决定）。`get_game` 找不到返回
  `None`；坏数据/未知枚举抛 `StorageDataError`（带表/列/枚举上下文）。

## 2. Schema v1

版本唯一来源是 SQLite `PRAGMA user_version`（当前 `SCHEMA_VERSION = 1`）。
`user_version` 高于程序版本、或非空但版本为 0 的库在打开时被拒绝；迁移按版本
连续执行，每个版本的 DDL 与版本号写入在同一个 `BEGIN IMMEDIATE` 事务中，失败
整批回滚。

P5 尚未发布过旧数据库，v1 是首次交付基线（含本次审查后的整数/浮点编码定稿）；
不存在“修复前 v1”升级承诺。若本地留有 P5 实现过程中的临时库，直接删除重建。

### 2.1 表分组

| 分组 | 表 | 内容 |
|---|---|---|
| 对局 | `games` | `game_id/run_id/game_index`、UTC 完成/开始时间、`end_kind`、`result`、结算字段、派生的 `box/buff`、`catalog_schema_version`、稳定插入序号 `id` |
| 配置 | `game_config`、`config_rounds`、`config_policy_instruments`、`config_conditions`、`config_condition_shapes`、`config_condition_qualities`、`config_budget_adjustments` | 完整 `RunConfig`：场地/角色/仪器组、两个模型 ID 与 `valuation_config`、全部 `TimingConfig`、公共预算、6 回合退出阈值与 `InstrumentPolicy`（模式/主选/候补/条件/组合方式/全部条件字段） |
| 溯源 | `game_provenance`、`game_model_snapshots`、`game_model_parameters`、`game_model_parameter_items` | 可选 `RunConfig.provenance`：版本/摘要、估价与出价两个 `ModelSnapshot` 及有序类型化参数；无 provenance 时四表均无该局行 |
| 回合 | `game_rounds`、`round_condition_evaluations`、`round_condition_outcomes`、`round_actions`、`round_report_levels`、`round_report_newly_exited` | `RoundRecord` 全部字段：最终累计快照头、道具决策、估价、举报、出价、退出、最终计划与三类 `ActionRecord`；条件评估按 owner（`record`/`instrument`）分别保留 |
| 快照 | `round_grid_items`、`round_infos`、`round_info_qualities`、`round_players`、`round_player_histories` | 每回合累计网格（完整 `GridItem`）、8 类情报（含 `TierSetCount.qualities` 顺序）、4 名玩家与 6 槽累计出价/仪器历史 |
| 真值 | `game_items` | 正常结算局 `settlement.final_grid` 的完整 `GridItem`，`seq` 按位置行优先；`EXITED` 无行 |

- 所有子表经 `game_id`（或复合外键链）`REFERENCES ... ON DELETE CASCADE`；
  每个连接都显式 `PRAGMA foreign_keys = ON`。各子表主键以 `game_id` 开头，兼作
  级联/按局读取索引；`games` 另有完成时间/结果/场地/角色/模型/金额等筛选索引。
- 列表/摘要不加载大字段或逐局 N+1：`games LEFT JOIN game_config` 一次取当页；
  只读入口先检查每局都有 `game_config`，缺失时一致抛 `StorageDataError`（不隐藏坏局）；
  详情按局批量 SELECT 后重组。

### 2.2 编码与口径

- 枚举全部存稳定 `.value`（中文游戏名或英文状态，不存枚举名/序号）；读取用集中
  `enum` 校验，未知字符串 fail-closed。`NULL`、`UNKNOWN`、`0`、空串、空 tuple 各自原样保留。
- 时间：入参必须带时区，写端规范为 UTC 微秒 ISO 文本
  （`YYYY-MM-DDTHH:MM:SS.ffffff+00:00`），文本序=时间序；读回是 UTC aware
  `datetime`。无时区时间在保存时明确拒绝（`SaveResult(ok=False)`）。
- 整数：金额/计数为 INTEGER，**必须在 SQLite signed 64-bit 范围**
  （`MIN_SQLITE_INT=-(2**63)`..`MAX_SQLITE_INT=2**63-1`）；写入十进制文本绑定到
  INTEGER，进入前显式校验范围，越界 `save_game` 返回 `ok=False` 并回滚，不让
  SQLite 静默转 REAL 丢精度。`profit_loss`、`budget_offset`、特殊预算修正可以为负。
  查询 `IntRange` 的可选边界同样限制在该范围（越界 `ValueError`）。
- 浮点：`budget_ratio`、时间预算、`sent_at`、模型 FLOAT 参数、FLOAT_TUPLE 等
  全部以 **`float.hex()` 规范文本**存 TEXT 列，读端用 `float.fromhex()` 并校验
  规范表示原样还原（含 `-0.0`、次正规数、极端指数）；不依赖 SQLite 的 REAL
  十进制解析，因此读写完全等值、幂等重试比较不被浮点漂移误判。浮点列不参与
  SQL 范围筛选/排序。写入绑定参数统一为 `str | None`，读取逐列显式校验类型。
- 网格/真值保留 `pos`/`display`、`shape`、`item_id/value/quality/item_type` 全部
  字段及“轮廓已知↔pos 同现、display 仅轮廓未知”约束；**回合快照 grid 保持原始
  观测顺序**，**最终真值 `final_grid`/`game_items` 按位置锚点行优先排序**
  （known shape 用 `pos`，否则 `display`；同位置保持原相对顺序）。
  因此若传入的 `settlement.final_grid` 原本乱序，`get_game` 返回规范化顺序；
  幂等重试比较也先做同一规范化。
- 真值只取 `settlement.final_grid`，不取末回合累计网格；`actual_value` 对应旧
  规划里的 warehouse_value。`winner_name` 等按 `SettlementObservation` 原样保存，
  不伪造角色/名次。不保存 `reason`/notes/模型自然语言理由、运行事件、截图。
- `box` / `buff` 是整局属性：`games` 上存各回合快照首个非 `None` 值供筛选；
  每回合原值原样留在 `game_rounds`。`venue` / `assistant` 筛选取 `RunConfig`
  （用户选择）；回合快照内观测值仍原样保存。

### 2.3 玩家出价/道具的可得性边界（重要）

历史库只保存 `GameRecord` 中**实际采集到的证据**，不补造“全员每回合矩阵”：

- `round_players` + `round_player_histories` 是每回合快照里 4 名玩家的**累计历史
  快照**（4×6 槽，含 0 占位），不是独立的逐回合权威结果。
- 普通局已完成回合的他人出价只能从后续回合快照回看；**最后一回合（含 R6/退出回合）
  的对手出价没有下一快照，`SettlementObservation` 也没有逐人出价 → 不存、不猜测**。
- `天黑了` 时 `bidding_history` 是名次（0..4）而非金额，库中原样保存为
  `bidding_value`；不得当作出价金额统计。本人每回合计划/动作在
  `final_bid_plan`、`round_actions` 中；DARK 的本人历史金额目前需由历回合计划推导。
- 他人 `instrument_history` 在真实适配器目前仅占位 0（并非“确认未使用”）；
  `used_instrument_this_round=None` 是未观测，不能解读为未使用。本人道具选择、
  跳过原因、动作回执与结果确认均原样保存。
- `BID_CONFIRMED` 仅表示该回合结束且不再重试，不等于游戏已确认该金额；
  成交/有效结果以结算字段为准。动作的 `dispatch_status / ledger_status /
  effect_confirmed` 保留，不用 `target` 文本推断金额。
- 若将来需要完整逐回合全员出价/道具矩阵，须先扩展 P2/P3/P7 的采集与领域记录，
  不属于 P5 存储层可独立补全的范围。

### 2.4 `EXITED` / `NO_SALE`

- `EXITED`：`games.end_kind='exited'`、`result`/`winner_name`/四项金额全 `NULL`、
  `game_items` 为空；最后一回合 `outcome='exited'`。退出的所有回合仍完整保存。
  它计入 10000 局保留与列表/筛选，但不提供真值、不参与真值藏品统计。
- `NO_SALE`：`end_kind='settled'`、`result='no_sale'`、`winner_name=''`（空串）、
  `deal_price=0`；有 `final_grid`，正常进入 `game_items` 与藏品统计。
- 仅正常结算局有真值；缺失/未知字段不用 0 或空真值伪装。

## 3. 写入、事务、幂等与 10000 局

- `save_game(record)` 一个事务内完成：写入 `games` → 配置 → provenance/模型快照 →
  全部回合及子表 → `game_items` → 按保留上限删除最旧局 → `COMMIT`。任一异常
  `ROLLBACK` 并返回 `SaveResult(ok=False, error=...)`，库内无半局、无孤儿，连接
  回到干净状态，调用方可安全重试。`save_game` 不会抛 SQLite/IO 异常。
- 同一 `game_id` 重试：若已有记录与**规范化后输入**完全相等（含时间同一时刻的
  不同时区表示），返回 `ok=True`，不重复插入、不重复淘汰；若内容不同则返回
  `ok=False` 并拒绝覆盖。该幂等保护使“首次已提交但回执丢失”的重试安全。
- 保留：默认 `MAX_RETAINED_GAMES = 10000`，构造参数 `retention_limit` 只能取
  `1..10000`（硬上限）；正常应用使用默认。按 `finished_at` 保留最新 N 局，
  同一完成时间以较大插入序号（后插入）优先；`EXITED` 与 `SETTLED` 都计入。
  新插入局若完成时间早于窗口内所有局，会“存完即被淘汰”并仍返回 `ok=True`。
  达到上限后新插入导致超限时只删应淘汰的旧局；插入与淘汰同事务。
- 打开已有库时若局数超过当前 `retention_limit`，按同一规则清理到上限。
- 删除 `games` 一行即级联清理全部子表；`PRAGMA foreign_key_check`/`integrity_check`
  在测试中校验为空/`ok`。
- **跨进程“已结束但未落库”恢复**：按用户决定不做 outbox/恢复账本；进程在保存前
  崩溃只会损失该局历史记录，可接受。P2 仍保证同进程保存持续失败时 `SAVE_FAILED`、
  不开始下一局并保留 `unsaved_game`；运行期安全动作账本独立保留用于防重复动作。

## 4. 运行溯源与模型参数快照

`RunConfig` 新增可选 `provenance: RunProvenance | None = None`；
`GameRecord.config` 随之携带，P2 中枢与旧测试无需改构造即可传旧配置，P6/P7 负责
在装配实际模型后填入。`None` 表示**明确未采集**，不得用默认参数/当前版本猜测
填充。给定 provenance 时，`RunConfig` 校验其模型 ID/估价配置名与配置一致；
`bidding_model_id="simple_linear"` 还要求 `bidding_model.config_name == ""`
（该模型无命名预设）。

`domain/provenance.py` 的 `RunProvenance` 字段（全部必需）：

| 字段 | 含义 |
|---|---|
| `app_version` | 应用版本 |
| `catalog_schema_version` / `catalog_digest` | 图鉴 schema 版本与内容摘要（写入 `games.catalog_schema_version`，读时校验一致） |
| `weights_digest` | 当前估价模型权重内容的版本/摘要；须等于 `valuation_model` 快照中的 `weights_digest`（SHA-256），`RunConfig` 校验 |
| `calibration_version` | 校准版本（当前估价配置 `prior.calibration_version`）；若快照含同名字符串参数，`RunConfig` 校验一致（`single_cell_average` 必含） |
| `layout_version` | UI/标定布局版本（当前 P4 `CALIBRATION_VERSION`） |
| `valuation_model` / `bidding_model` | 两个 `ModelSnapshot`（模型 ID、配置名、有序类型化参数） |

模型快照公共契约见 [models/snapshot.py](../models/snapshot.py)：
`ModelParameter` 支持 INT / FLOAT / BOOL / STRING / INT_TUPLE / FLOAT_TUPLE，
惰性字段必须保持默认，名称不重复，参数顺序保留；`ModelSnapshot(model_id,
config_name, parameters)`。**P5 已修改两个模型契约**：

- **出价模型**：
`BiddingModel.config_snapshot()` 为抽象只读接口；`SimpleLinearBiddingModel`
从实际 `_settings` 逐项输出全部 11 个参数（`model_id="simple_linear"`,
`config_name=""`；预算不属于私有参数）。P6/P7 应在装配模型后立即调用它。
- **估价模型**：`EstimationModel.config_snapshot()` 为抽象只读接口；
  `PlaceholderEstimationModel` 输出激活配置（6 项）；`SingleCellAverageModel`
  输出激活配置 + 实际 `SingleCellAverageParameters`（`explicit_special_item_ids`
  升序 INT_TUPLE、`inference_rules.{i}.*` 四项逐条展开）+ 权重 SHA-256
  `weights_digest`/`weights_count`（默认 1 条规则共 19 项；详见
  [single_cell_average/README.md](../models/valuation/single_cell_average/README.md)
  §4“参数快照”与 [models/README.md](../models/README.md)）。无激活配置时与
  `forward` 一致抛 `ConfigError`，不返回空快照。

P5 负责**定义/保存/还原**上述快照；P6/P7 装配真实模型后调用两个
`config_snapshot()`，并用 `WeightTable.digest_sha256()` 复算顶层
`weights_digest`。未完成装配的旧 P2 记录 `provenance=None`；P5 不会把“未采集”
伪装成完整回放。`provenance=None` 时 `games.catalog_schema_version`
只写当前程序常量（不能据此判断已采集；必须看 `config.provenance`）。

## 5. 只读查询 API

### 5.1 筛选与分页

```python
from datetime import datetime, timezone
from nte_auction.storage import GameFilter, HistoryOutcome, IntRange

query = GameFilter(
    finished_from=datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc),
    finished_to=datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc),
    venue=Venue.CORAL, assistant=AssistantRole.HANIYA,
    box=BoxType.CORAL_MECHANICAL, buff=FieldBuff.GOLD_DOUBLE,
    valuation_model_id="single_cell_average", valuation_config="standard",
    bidding_model_id="simple_linear",
    outcome=HistoryOutcome.OTHER_WON,
    deal_price=IntRange.between(1_000_000, 3_000_000),
    actual_value=IntRange.at_least(1_000_000),
    profit_loss=IntRange.between(-200_000, 0),
)
page = store.list_games(query, limit=50, offset=0)
```

- 时间筛选支持 `started_from/started_to/finished_from/finished_to`，均**含端点**、
  要求 aware `datetime`（P6 负责本地时间→UTC）；完成时间为默认排序/保留口径。
- 枚举/模型单值等值筛选；`None` 表示不限制。`box/buff=None` 不能筛“未识别”。
- `IntRange` 为闭区间，`at_least/at_most/between/all`；`profit_loss` 可为负。
  金额范围只命中正常结算局（退出局 NULL 不匹配任何区间，包括 `at_most`）。
- `outcome`：`SELF_WON / OTHER_WON / NO_SALE / EXITED`；`GameSummary` 另提供
  `is_complete`、`end_kind`、`result` 与可选 `settlement`（退出局为 `None`）。
- 默认按 `finished_at DESC, id DESC`；`limit` 1..500（默认 100），`offset>=0`；
  `GamePage.total` 为同条件总数。多语句查询在同一读事务快照中，分页不重不漏；
  `count_games(query)` 可单独取总数。`total` 与当页来自该次快照；另一次调用可能
  因并发新保存而变化，这是正常语义。

### 5.2 摘要、详情与统计

- `GameSummary`：`game_id/run_id/game_index`、UTC `started_at/finished_at`、
  `venue/assistant/box/buff`、模型 ID 与估价配置名、`outcome`、`settlement`
  （`GameSettlement`：result/winner_name/deal_price/actual_value/profit_loss/bonus）、
  `round_count`。列表不加载回合大对象。
- `get_game(game_id)`：重建完整、等值（真值网格按规范排序）的 `GameRecord`，含
  全部配置/回合/快照/决策/动作/结算/provenance；结构化回放直接用此接口。
- `item_occurrences(query=None) -> tuple[ItemOccurrence, ...]`：只从 `game_items`
  统计，`occurrence_count` 重复出现逐次计，`game_count` 为涉及局数，排除
  `item_id=0`；`NO_SALE` 真值计入、`EXITED` 无贡献；可叠加同 `GameFilter`。
  该接口为后续权重校准/藏品统计预留，**没有**用观测网格或 0 占位统计。
- 只读接口不写库：仅 SELECT/读事务；`get_game` 缺失返回 `None`，空 `game_id` 抛
  `ValueError`；查询参数非法抛 `ValueError`；SQLite 查询错误包装为 `StorageError`；
  数据无法还原抛 `StorageDataError`（不会静默跳过缺行/未知枚举）。

## 6. 版本、错误与失败语义

- `SchemaVersionError`：迁移失败（原版本/DDL 回滚保留）、`user_version` 高于程序、
  非空但无版本标记的库；构造 `SqliteGameStore` 时同步报错，不覆盖未知库。
- `StorageDataError`：行缺失、顺序号不连续、未知枚举、分组字段半空、父行缺失、
  参数类型/值列矛盾、模型快照角色不齐、provenance 与 games 版本不一致等；
  读取 fail-closed，列表读摘要字段失败同样报错。
- `StorageClosedError`：关闭后的 `list_games/count_games/get_game/item_occurrences`；
  关闭后 `save_game` 返回 `SaveResult(ok=False)`。`close()` 幂等，支持 `with`。
- `save_game`：非 `GameRecord`、无时区时间、SQLite/触发器失败等返回
  `SaveResult(ok=False, error=...)`，事务回滚；不自动重试。正常成功才 `ok=True`。
- 耐久性：连接为 `WAL + synchronous=NORMAL`，进程崩溃可恢复/回滚；掉电或 OS
  崩溃可能回退最近已提交事务（不会损坏库或产生半局）。跨进程未落库恢复按用户
  决定不做（见 §3）。

## 7. 测试

```powershell
$env:PYTHONPATH='src'
.\.venv\Scripts\python.exe -m unittest `
  tests.test_storage_store tests.test_storage_query tests.test_storage_provenance `
  tests.test_storage_stress tests.test_storage_integration `
  tests.test_model_snapshot tests.test_valuation_snapshot tests.test_bidding `
  tests.test_bidding_simple_linear -q
```

2026-12-20 实测：P5 存储专项 **71 项**（核心 34、查询 23、溯源 11、压力/并发 2、
P2 集成 1）通过；模型快照契约新增 **58 项**（`test_model_snapshot` 32 +
`test_bidding` 2 + `test_bidding_simple_linear` 4 + `test_valuation_snapshot` 20），
相关旧测试全部通过。覆盖：
- 完整富记录往返（6 回合、全 8 类情报、全部动作状态、条件/道具/退出/举报、
  负收益/负预算、全部真值/快照顺序、枚举稳定字符串）；R1/R2 退出、NO_SALE、
  无 provenance 旧记录与 6 种模型参数类型/空 tuple/空串/负值。
- 事务失败注入（最后子表 `game_items` 触发器）、全库行数不变、重试成功；
  保留淘汰阶段的 `games BEFORE DELETE` 触发器失败也整体回滚；幂等重复保存
  （含 +08:00 同时刻、未排序真值、极端浮点）、同 ID 异内容拒绝、无时区拒绝。
- 整数 signed 64-bit 边界原值往返、±越界明确失败无行残留；200 个极端/随机有限
  double（含 `-0.0`、次正规数、`1.797e308`）按 hex 位级往返并可原样幂等重试。
- 9999/10000/10001 边界与 10005 次**完整形状**（2 回合全字段、209 行/局）保存压力：
  按完成时间保留 10000；
  `finished_at` 并列用插入序；旧时间即存即淘汰；淘汰局所有子表 0 行、保留局完整、
  `foreign_key_check` 空、`integrity_check=ok`；第 10001 次写入及 1 万局下列表/
  条件筛选/详情/统计均在预算内（本机 300 次基准外推 10005 次约 18 秒、库约
  170 MB；压力测试总时长约 20 秒；断言上限：插入 <90 秒、列表/筛选/统计
  <2 秒、详情 <1 秒）。最小 44 行模板另用于并发快照测试。
- 查询每个字段/组合、时间微秒/偏移时区/闭区间、金额负数与端点、NULL/EXITED 排除、
  分页/排序/总数一致、真值重复与 unknown 排除、只读不改行；坏枚举/缺行/多余字段
  fail-closed（含缺 `game_config` 的坏局不被列表静默隐藏）；多线程 4 写 + 1 读者
  分页快照一致。
- P2 `AutomationEngine` 真实产出的 `GameRecord` 通过真实 store 落库并等值读回。
- 迁移：新库→v1、重开 no-op、高版本/非空无版本（含仅视图）拒绝、迁移中段失败
  全回滚、连续版本校验；schema 外键 `ON DELETE CASCADE` 全子表验证。

完整 P1–P5 套件计数/耗时见根 [README](../../../README.md)。

## 8. 已知边界与 P6/P7 进度

1. **UI 已由 P6 接入**：筛选表单、中文标签、本地自然日→UTC、错误/空状态展示、
   分页与详情在 [`ui/history_page.py`](../ui/history_page.py) /
   [`ui/presenters.py`](../ui/presenters.py) 实现；P5 只提供只读查询与结构化详情。
2. **装配职责已由 P6 落地**：[`app/model_catalog.py`](../app/model_catalog.py) 与
   [`app/assembly.py`](../app/assembly.py) 构造实际模型、调用 `config_snapshot()`，
   提供应用/图鉴/权重/校准/布局版本并放入 `RunConfig.provenance`；未装配记录仍为
   `provenance=None`（“未采集”）。P7 注入真实会话时应沿用与 provenance 一致的
   模型与参数。
3. **实际路径/打包**：默认数据库在 CWD 下 `data/`；P7 打包后要固定到 exe 所在目录
   并传显式路径，确保资源目录只读而运行数据可写。
4. **跨进程未落库恢复**：按用户决定不做 outbox，崩溃仅损失当前未保存一局；
   运行期未决动作仍由独立安全账本防重复。P2 同进程保存失败阻断下一局。
5. **数据源边界**：最后一回合对手出价、DARK 对手金额、他人逐回合道具、逐人结算
   名次等当前上游不可得（见 §2.3），存储不猜值；逐位重放完整 `BiddingModelInput`
   仍需 P7 采集/驱动状态固化。
6. **并发语义**：单进程多线程通过同一连接 + 锁串行化，读可能短暂等待正在提交的
   写；不提供长读不阻塞写、多进程同时写或只读连接池。WAL 为后续跨连接只读预留。
7. 未实施：导出/备份/导入、压缩/加密、keyset 分页、更多统计聚合、C2 权重校准；
   这些不阻塞 P5 核心验收。
