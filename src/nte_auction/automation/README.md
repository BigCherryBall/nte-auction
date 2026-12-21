# 神经中枢（automation）

> 状态：**P2 已完成并验收（2026-12-19）**。仅依赖注入端口，不依赖真实窗口、
> OCR 或 SQLite；用假眼睛/手/模型/时钟/存储已跑通全流程和故障分支。
> 后续阶段已补齐：P3 感知、P4 真实手、P5 SQLite 历史库、P6 桌面 UI 与单工作线程
> 宿主；P7 已接真实眼睛/手/会话并完成 DARK 历史、限次读失败等实机修正（实机
> 验收进行中，见 §10 与 [P7 实现报告](../../../docs/P7实现报告.md)）。

相关文档：

- 领域对象：[`../domain/README.md`](../domain/README.md)
- 模型契约：[`../models/README.md`](../models/README.md)
- 对局历史库（P5 已实现）：[`../storage/README.md`](../storage/README.md)
- 实施计划：[`../../../docs/系统实施计划评审稿.md`](../../../docs/系统实施计划评审稿.md)

## 1. 文件职责

中枢内部按“会话流程、回合编排、单个动作子流程、共享支撑、纯策略、安全账本”拆开，
`AutomationEngine` 只负责注入端口、驱动流程并统一收尾；流程块通过内部 mixin 组合，
不单独实例化。

| 文件 | 只负责 |
|---|---|
| `engine.py` | 对外门面 `AutomationEngine`：端口注入、`run()`、`request_stop()`、`snapshot()`、`events()`、`run_record()`、终态统一收尾 |
| `session_flow.py` | 启动安全、预检、确认拍卖主页、核对/修改场地与仪器组、补充仪器、角色只核对、开局、结算读取、整局一次保存、返回主页 |
| `round_flow.py` | 单回合编排：同步、道具分支选择、最终快照、估价、举报检查、出价模型、退出判定、组装 `RoundRecord` |
| `instrument_flow.py` | 道具使用子流程：意图落盘 → 发送一次 → 确认/不确定 → 记入本局已用 |
| `exit_flow.py` | 退出执行子流程：打开确认框 → 确认退出 → 等回安全页面；任何失败都不回落到出价 |
| `bid_flow.py` | 出价安全门 → 出价意图落盘 → 清空/输入/回读（可纠正重输）→ 提交一次 → 等待下一回合/结算确认 |
| `flow_support.py` | 有界等待、页面/回合观测、回执校验、尝试 ID、动作事件、账本异常转换、活跃回合标记 |
| `flow_types.py` | 流程内部控制信号、回合证据收集器 `_RoundAccumulator`、安全页面集合 |
| `policies/` | 无 IO 纯函数：条件、道具分支、退出、出价安全门、玩家退出状态合并 |
| `action_ledger.py` | `JsonActionLedger`：独立于历史库的运行期安全动作账本 |
| `state_machine.py` | `SessionStateMachine` / `RoundStateMachine` 的显式迁移表；未知迁移抛 `StateTransitionError` |
| `time_budget.py` | 单调时钟 `TimeBudget`、`SystemClock`、硬截止时间与可选步骤预算 |
| `ports.py` | 眼睛/手/环境/模型/存储/时钟/账本的 `Protocol` 定义 |
| `stop.py` | 线程安全 `StopToken` |

依赖方向：`engine → 流程块 → policies/ports → domain + models 公开契约`，反向不成立。
中枢只调用模型公开输入/输出，不导入 `simple_linear` 等模型内部实现。

## 2. 构造与端口

```python
request = RunRequest(run_id="run-0001", config=run_config)
engine = AutomationEngine(
    request,
    eye=eye, hand=hand, environment=environment,
    valuation=valuation, bidding=bidding, store=store,
    ledger=JsonActionLedger(Path("data/agent/action_ledger.json")),
    clock=SystemClock(), stop_token=StopToken(),
    setup_preparer=setup_preparer,  # 必需：SetupPreparationPort
)
outcome = engine.run()
```

- `eye` 提供 `PageObservation`、完整 `RoundObservation`、`SettlementObservation`、
  `ReportObservation`、`BidAmountObservation`；缺失数据返回 `None` 或 `UNKNOWN`
  页面，中枢不会自行猜值。准备阶段由必需的 `setup_preparer` 返回
  `SetupPreparation(setup=SetupObservation, receipts=...)`，不通过眼睛读准备页。
- `hand` 只执行固定动作并返回 `InputReceipt`；`SENT` 只表示已发送，不是生效。
- `AutomationEngine` 是同步状态机核心，P2 不创建线程；P6 已在
  [`app/run_worker.py`](../app/run_worker.py) 的 `AutoRunWorker` 中把它放入单个
  工作线程（P7 注入真实会话）。
- `snapshot()` 是可合并的只读 `RunSnapshot`；`events()` 是带递增序号的 `RunEvent`。
  `game_records()` 返回已成功保存的局；`run_record()` 在终止后可取运行记录及未保存局。

## 3. 两级状态机

会话级：

```text
BOOT → PREFLIGHT → ENSURE_AUCTION_HOME → PREPARE_SETUP → START_GAME → IN_GAME
  IN_GAME ──正常结算──▶ SETTLEMENT ──▶ PERSIST_GAME ──▶ RETURN_HOME
  IN_GAME ──确认退出────▶ PERSIST_GAME ──▶ RETURN_HOME
  RETURN_HOME ──继续──▶ PREFLIGHT / ──停止/结束──▶ STOPPED / COMPLETED
```

`BOOT` 还允许进入 `BLOCKED`；任意未终止状态可进入 `FAILED`（实际只发生在清理与故障点）。
回合级：

```text
ROUND_SYNC → INSTRUMENT_DECIDE → [INSTRUMENT_APPLY] → COLLECT_FINAL → VALUATION
  → [REPORT_CHECK] → BIDDING → EXIT_GATE
       ├─ exit_decision=True  → EXIT_APPLY（随后结束对局，永不进入出价分支）
       └─ exit_decision=False → BID_PLAN → ENTER_AMOUNT → VERIFY_AMOUNT
                                → SUBMIT_BID → WAIT_RESULT → ROUND_SYNC（下一回合）
```

`WAIT_RESULT` 看到结算时由会话层进入 `SETTLEMENT`；看到退出确认完成时由会话层进入
`PERSIST_GAME`。状态机只接受迁移表中的边；不存在“退出后再回落到出价”的边。

## 4. 回合流程与策略口径

### 4.1 条件与道具

- `ROUND_SYNC` **只确认页面与回合号**，不读取完整网格/快照；条件道具判断前不会扫描
  当前回合网格。道具决策后统一在 `COLLECT_FINAL` 读取完整最终快照；若确认道具时
  已经拿到完整观测则直接复用。条件使用道具当前只依赖上一回合快照。
- **所有条件只看上一已完成回合的最终快照**；第一回合直接判为“不满足”，走候补分支；
  第二回合起没有启用条件时视为成立。
- 条件行：存在轮廓/存在品质（空多选=不限制）、箱子/场地（`None`=不限制）、
  系统估价大于/总格数大于（阈值 0=不限制，正阈值严格大于）。
  - 轮廓/品质只用已揭示的数据；未知轮廓的彩格不算匹配某个形状；
  - 箱子/场地缺失、系统估价 0、正阈值总格数缺失或矛盾时，该行不成立；
  - 总格数优先精确 `TotalCells` 情报，否则用公共 `estimate_total_cells`；
    多条精确 `TotalCells` 矛盾时不采用估算值，正阈值行保守不成立；
  - 组合支持“同时满足/任一满足”，禁用行不参与组合。
  - 启用但字段为空/0/None 的行是“无约束”的恒真行；在“任一满足”下它也会让整体
    成立，UI 默认不应把空行标记为启用。
- 每回合最多一件；按分支顺序取第一个**本局尚未使用**的仪器。已确认使用与账本中
  `SENT`/`UNCERTAIN` 的仪器都算已用；已明确 `NOT_SENT` 的仪器不算已用但本回合不重试。
- 发送道具时把本局已用仪器集合通过 `used_instruments` 传给手；游戏会把已用仪器
  从局内列表隐藏，手按剩余未用列表选行（2026-12-21 R3 实机修正，见 P7 报告 §5.12）。
- 发送道具前会再次确认仍在当前回合页面；若页面已切到下一回合/结算，不创建意图、
  不发送道具，并按回合序列异常停止。
- 第 6 回合：`RunConfig` 校验强制 `policies[5]` 为 `NONE`；纯函数和引擎也会再次拒绝。
- 时间预算不足以覆盖“道具最坏耗时 + 出价保留时间”时跳过可选道具，仍继续出价。
- 条件证据（逐行结果、分支、选中的道具/跳过原因）进入 `RoundRecord`。

### 4.2 估价 / 举报 / 出价模型

- 用**同一回合最终快照**分别构造 `EstimationModelInput` 与 `BiddingModelInput`；
  举报回来只合并退出状态，不换网格/估价输入。
- 估价可靠性：`OK`、`DEGRADED` 允许继续（`DEGRADED` 发警告）；
  `CONTRADICTORY`、`NOT_IMPLEMENTED` 不出价并失败。
- 举报检查默认关闭、且受时间预算约束（不够则跳过）。打开举报 → 读等级 → 关闭 →
  确认回到同一回合，之后才构造出价输入。只对非自己玩家应用“等级 0 = 已退出”，
  并按“曾出价 0 / 观察到已退出 / 举报等级 0”三者取 OR；中枢还会按局记住已判退出
  的玩家索引，后续回合即使举报跳过或未再读到等级 0，也保持已退出。
- 出价模型 `FALLBACK` 意图允许执行但标记警告；模型抛异常或输出不合法则失败、不出价。

### 4.3 退出

- 唯一判定来自 `policies.exit.decide_exit`：
  - `NEVER` 恒不退出，即使 `suggest_exit=True`；
  - `MODEL_SUGGESTION` 直接采用 `suggest_exit`；
  - `THRESHOLD_PER_ROUND` 用 `system_estimate < 当回合阈值`（严格小于）；
    阈值 0 或 `system_estimate==0` 都不触发，且忽略模型建议。
- `exit_decision=True` 时只进入 `EXIT_APPLY`：确认仍在当前回合 → 打开退出确认框 →
  落盘确认退出意图 → 确认一次 → 等回大世界/拍卖主页 → 保存 `EXITED`。
  任何失败都按 `EXIT_NOT_CONFIRMED` 等失败/未决处理，**不会转去出价**。
- 退出局保存已有回合快照/决策/动作，但没有结算、没有真值网格；不伪造收益。

### 4.4 最终出价安全门

`policies.bid_gate.plan_final_bid` 的检查顺序：
`回合一致 → 本回合未尝试 → 模型原值合法 → 资产足够 → 时间充足`。

- 原值大于已确认资产时显式截断为资产，并在 `FinalBidPlan` 记录
  `original_bid` / `final_bid` / `clamped_by_assets=True`；
- 原值非法、资产为 0、回合不一致、重复提交或剩余时间不足：`allowed=False`，不创建意图；
- `PREPARE_BID_INTENT` 在清空/输入金额之前先写 `SUBMIT_BID` 的 `PLANNED` 账本项；
- 清空 → 输入 → 另一帧回读金额；不一致可清空重输，最多
  `amount_entry_max_attempts` 次；仍不一致/回读超时则中止，不提交；
- 回读一致后再次过停止检查与时间检查，才调用一次 `submit_bid`；
- `submit_bid` 的 `NOT_SENT` 明确不发第二次；`SENT`/`UNCERTAIN` 后只等待
  下一回合（必须是 `N+1`）或结算来确认“回合已结束、不再重试”，绝不自动重发。
  P2 的这条证据**不独立校验本人出价记录/名次**，不能证明具体金额已被游戏接受；
  P3/P4 应以下一回合历史或结算记录交叉确认后再收紧 `CONFIRMED` 的语义。
- 回合号跳变/倒退、超时未确认：记为 `UNCERTAIN` 未决，失败收尾，保留账本阻断重启。

## 5. 安全动作账本、启动阻断与停止

### 5.1 账本

`JsonActionLedger` 是独立的 JSON 文件（默认放运行目录 `data/`），原子写入、UTF-8；
不是对局历史库。只把真正不可撤销的动作记为未决项：

- `USE_INSTRUMENT`（仪器 ID）；
- `SUBMIT_BID`（最终金额、模型原值）；
- `CONFIRM_EXIT`（确认退出）。

顺序：`PLANNED`（发前落盘）→ 手回执后 `SENT`/`UNCERTAIN`/`FAILED` → 眼睛确认后
`CONFIRMED`，或无法判断时 `UNCERTAIN`。手调用异常但可能已发送时一律按 `UNCERTAIN`
处理。`PLANNED`/`SENT`/`UNCERTAIN` 是未决；`CONFIRMED`/`FAILED` 不是。

同一局同一回合同一种动作在账本层拒绝重复登记；加上引擎状态机的线性迁移，
出价、用仪器、确认退出都不可能自动执行第二次。

### 5.2 启动安全（BOOT）

1. 有未决动作且 `confirm_pending_clear=False`：立即 `BLOCKED / PENDING_ACTIONS_BLOCKED`，
   不观察页面、不发送输入。
2. 用户显式 `confirm_pending_clear=True` 后：先观察当前页面；只有安全的
   `AUCTION_HOME`/`GAME_MAIN` 才允许把未决项标为 `RESOLVED_BY_USER` 并清理旧活跃标记；
   若页面仍是回合/结算/举报/退出确认等活跃页面，`BLOCKED / ACTIVE_ROUND_BLOCKED`。
3. 没有未决动作时也必须看当前页面：任何活跃页面一律阻断（不依赖内存或账本）；
   在安全页面才清理旧 `active_game` 标记并开始新运行。

`confirm_pending_clear` 是一次性的显式用户确认，不能由重试自动置真。

### 5.3 停止语义

- `request_stop()` 只设置停止信号；中枢在“下一个安全检查点”（新动作之前）停止。
- 回合进行中停止：不自动 ESC、不确认退出、不保存未完成局；保留 `active_game`
  标记，页面保持现状。重启后若仍是活跃页面，`BOOT` 继续阻断。
- 已发出仪器：先等本回合使用确认（最多 `action_timeout`），确认/超时后不再开始后续
  步骤；未确认保留 `UNCERTAIN`。
- 已发出出价：继续等待下一回合/结算或结果超时。看到下一回合确认后停止（本局未保存，
  标记保留）；看到结算则先保存并回主页，再 `STOPPED`；超时则失败并保留未决账本。
- 已决定退出但还没点退出：直接停止，**不自动 ESC**；已经打开退出确认框但尚未确认时
  停止，**不自动确认**，停在确认框。
- 已确认退出或已进入正常结算：保存/回主页属于收尾，完成后再停止；不会因为停止丢掉
  已结束的对局。
- 一旦**确认举报页已打开**，会先关闭并确认回到同一回合，再在后续检查点停止；
  若打开确认超时、关闭动作异常或返回未确认，按 `REPORT_CHECK_FAILED` 收尾，不冒险
  继续出价；页面可能留在举报/其他状态，重启 `BOOT` 会阻断并需人工处理。
- 停止前已写入但尚未提交的出价 `PLANNED` 会明确改为 `FAILED`（未发送），不留下假未决。

状态结果：`STOPPED` 的 `RunEndReason` 区分 `USER_STOPPED`（安全页面/已收尾）与
`USER_STOPPED_ACTIVE_ROUND`（活跃回合未保存）；`BLOCKED` 与 `FAILED` 分开表示
“安全阻断”与“运行失败”。

## 6. 保存、返回主页与下一局

- 对局结束（正常结算或退出确认）后，组装完整 `GameRecord`，**只调用一次**
  `store.save_game(record)`；失败按 `timing.save_max_attempts` 重试。
- 全部失败：`FAILED / SAVE_FAILED`，不开始下一局；记录保存在
  `RunRecord.unsaved_game`，`active_game` 标记保留。
- 保存成功后清理该局账本动作与活跃标记；返回主页（必要时离开结算页，或从大世界
  重新打开拍卖主页），再判断停止/局数上限/下一局。
- `max_games=0` 表示不限；测试可设正数作为额外保护。每局开始前重新预检并核对
  场地/角色/仪器组/补充仪器。
- 保存中不因停止信号中断收尾；对局在保存前不会进行下一局或写历史库。

## 7. 已采用、需要知悉的实现口径

1. `BiddingModelInput.high_value_item_ids` 由适配器取**全部已确认身份**的 `item_id`
   （含重复次数），不按价值阈值筛选；公共预算只对配置里列出的 `item_id` 生效。
2. 举报等级 0 只对非自己玩家生效；“自己已退出”仍会由历史 0/屏幕/等级 0 的 OR
   检测出来，并在构造出价之前作为 `SELF_ALREADY_EXITED` 阻止继续。
3. `Reliability.DEGRADED` 允许继续但记警告；`CONTRADICTORY`/`NOT_IMPLEMENTED` 阻止出价。
4. 停止发生在正常结算/退出确认之后时，仍会完成“保存 + 返回主页”收尾，再报告停止；
   不会把已结束的局留成未保存。
5. `start_game`、场地/仪器组选择、补充仪器、导航、举报开关不进入未决动作账本；
   它们靠页面状态、当前回合确认和有限重试保护；真正不可撤销的三类动作见 §5.1。
   若点击“开始游戏”后在落盘活跃标记前立即崩溃且页面仍显示主页，当前 P2 只能依赖
   页面与预检判断，这是后续 P4/P5 可加固的边界。
6. 跨进程重启后的“保存失败未落库局”恢复**不做**：P2 只保证同一进程内失败后不下
   一局并保留 `unsaved_game`；P5 历史库已实现整局事务、回滚与幂等重试，但按用户
   决定不增加待保存 outbox/启动恢复（进程在保存前崩溃只损失当前一局历史数据）。
7. 出价资产上限只使用本回合最终快照里的已确认 `assets`；P4 若发现输入框可输入上限
   更小，应再提供该显式上限，不能交给游戏自动截断。
8. `RunConfig` 是运行开始时的不可变快照；运行中 UI 修改表单不应改变它。
9. P2 的 `RunConfig` 固化模型 ID、估价配置名、公共预算、策略与时间参数；模型
   实例仍由端口注入；私有参数表单/模型目录已在 P6 的 `app`/`ui` 实现。P5 已为 `RunConfig` 增加
   可选 `provenance: RunProvenance | None`（实际模型参数快照 `ModelSnapshot` +
   应用/图鉴/权重/校准/布局版本）；出价模型契约新增 `config_snapshot()`，
   `simple_linear` 已实现 11 个实际设置项的快照。P6 已在 `app/assembly.py` 用实际
   模型快照与版本装配 provenance；未填时历史库明确标“未采集”，不伪造默认值。P2
   引擎原样携带 `RunConfig`，无需改流程。
10. `RunRequest.run_id` 应每次启动时唯一；`game_id = "{run_id}-g{序号:02d}"`，
    `attempt_id` 也包含 `run_id`。若 UI 复用旧 `run_id`，账本和记录会产生同 ID 冲突，
    因此应用层应每次生成新的 run_id。
11. **出价 `CONFIRMED` / `RoundOutcome.BID_CONFIRMED` 的证据边界**：P2 只看页面已到
    下一回合或结算，含义是“回合结束且不再重试”，不是“已核对本人出价记录并证明
    出价成功”。P3/P4 若拿到玩家历史/名次/结算明细，应在提交后补一次独立确认，
    再把该状态作为“出价已生效”的证据。

## 8. 测试

2026-12-21 按 [测试规范](../../../docs/测试规范.md) 清理：P2 离线脚本化/纯策略/动作账本/
观测装配器单测（`test_automation_engine`、`test_automation_policies`、`test_action_ledger`、
`test_adapter_inputs`、`test_automation_integration`，清理前共 162 项）已删除。
当前保留的自动化相关回归均为 P7 实机问题/真实接线用例：

```powershell
$env:PYTHONPATH='src'
.\.venv\Scripts\python.exe -m unittest `
  tests.test_p7_automation tests.test_p7_bug1_setup_order `
  tests.test_p7_read_failfast tests.test_p7_live_session -q
```

- `test_p7_automation`（16 项）：DARK 本人实际出价历史、选组/补全防重复购买与 fail-closed；
- `test_p7_bug1_setup_order`（2 项）：bug1 仪器确认顺序（先补全当前组再切目标组）；
- `test_p7_read_failfast`（2 项）：回合/结算读失败限次中止，防重复采样；
- `test_p7_live_session`（11 项）：真实会话装配、`BuiltRun.assembly` 透传与运行日志。

清理前计数与覆盖明细见 [待删除测试清单](../../../docs/待删除测试清单.md)。

## 9. 已知限制（P2 交付时；后续阶段进度见根 README）

- P2 交付时尚无真实感知、真实输入、UI、SQLite 历史库；P3/P4/P5/P6 已分别补齐
  感知、手、历史库与桌面 UI/宿主。P2 的适配器只接受完整同回合观测（现状不变）。
- 无真实游戏倒计时读数接入：P2 用 `TimingConfig` 的每回合预算与动作超时作为硬截止；
  P3 若要使用游戏倒计时，应把它转换为单调时钟 deadline 后交给同一预算机制。
- 未被测试覆盖的物理场景（窗口被其他窗口遮挡、弹窗、结算页翻页、举报按钮定位、
  实际补仪器点击流程）必须等 P3/P4 的真实接口和当前版本截图再补。
- 停止请求跨线程的时序只在状态机检查点生效；P6 已将引擎放入 `AutoRunWorker` 单
  工作线程并以 `poll()` 转发只读状态/事件，真实会话注入与实机运行时序仍属 P7。

## 10. P7 实机接线后的流程修正（2026-12-20，实机验收进行中）

- **真实会话的 `SetupPreparationPort`（2026-12-20 18:xx 合入）**：
  `AutomationEngine` **必须**注入 `setup_preparer`（真实工厂注入
  `app.live_setup.LiveSetupController`）；`_prepare_setup` 直接调用
  `prepare(config, checkpoint=...)`：编排器负责单面板“读主页→补全当前组→切官方
  目标组→回主页确认”，返回最终 `SetupObservation` 与语义动作回执（选场地/补全/
  预览/选组）。中枢统一记录回执，再校验角色、最小资产、会场、目标组和全部仪器
  可用；错误立即 `SETUP_FAILED`，不重试已 SENT/UNCERTAIN 的动作。
- **bug1 开局仪器确认顺序**（`LiveSetupController`）：真实准备打开仪器栏一次按
  “一键补全”分类；有组且出现“一键补全”（情况2）时，**先补全页面当前组**（即使
  它不是配置目标组），确认后若当前组≠目标组再走分步导航/预览/使用或购买；情况1
  直接选目标组；情况3 完整且同组直接进入 `START_GAME`，不同组才换。补全/购买/
  选组回执 SENT/UNCERTAIN/NOT_SENT 未确认即中止、不重复购买。
- **DARK R2+ 本人历史**（`round_flow`）：从已完成回合的最终出价计划与动作
  证据生成 `own_bidding_history`；缺证据/未确认/记录乱序 fail-closed。
- **实时准备不重试**：补全/购买/选组动作只发一次，任何未确认失败即中止；旧通用
  准备循环的 `NOT_SENT` 重试语义已随旧路径删除。`setup_max_attempts` 现仅用于
  `_navigate_to_home` 的主页导航等待重试。
- **防重复三页采样**：`_await_round_observation` 连续 2 次完整读失败即
  `OBSERVATION_TIMEOUT` 中止；`_read_settlement` 连续 2 次失败同中止；不再
  为一个结构性对账问题循环滚动 5 次。真实眼睛另有“回合就绪门”（HUD 未齐/
  估价 0 不先滚动三页）与 1.5s 回合观察缓存。
- **结算先跳过动画**：真实眼睛在结算必需字段未齐时最多点一次“跳过动画”，
  再采三页；胜者帮手等可选展示字段告警不阻止保存（仍要求三页完整 + EXACT）。
- **报告检查**：P7 默认关闭；开启时按预算跳过/读取，不牺牲出价保留时间。
