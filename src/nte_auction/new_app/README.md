# 新神经中枢（new_app）

> 状态：**阶段 3.1 + 3.2 + 3.3 已实现（2026-12-22）**：
> 3.1 为包骨架、真实只读视觉端口适配器与只读页面诊断；3.2 为只读业务观察层与手部
> 业务固定动作层；3.3 为独立动作账本/策略/状态机、完整流程引擎与会话/会话工厂兼容
> 层。3.4a 入口开关已实现：`python -m nte_auction --brain new` 显式启用新中枢，
> 默认仍 `old`（旧中枢可回退）；2026-12-22 已用该开关实机跑通连续两局主流程
> （准备→开始→局内使用仪器→采样→出价→结算→保存→回主页），换场/补全/购买/举报/
> 退出等分支尚待覆盖；旧神经中枢仍原样保留，待新中枢实机验收后彻底删除。
> 2026-12-22 后续：静态页面锚点已补齐（30/30 页 local+full，0 占位、0 `review_note`），
> 购买确认按用户确认的文案/同布局补入；尚未进行实机 `diagnose` 复核。
> 2026-12-22 晚：按用户确认取消 new_app 的双帧稳定门（整帧与网格 ROI 平均差比较），
> 业务观察改为单帧抓取；旧 `app/live_eye.py` 的旧稳定门原样保留、不改不导入。

相关文档：

- 界面状态机网络（静态页面图/观察器/解释器/执行器/导航服务）：[`../navigation/README.md`](../navigation/README.md)
- 新中枢路线计划：[`../../../docs/界面状态机网络阶段3计划（临时）.md`](../../../docs/界面状态机网络阶段3计划（临时）.md)
- 感知层：[`../perception/README.md`](../perception/README.md)
- 旧神经中枢（保持原样，待新中枢适配完成后彻底删除）：[`../automation/README.md`](../automation/README.md)

## 1. 边界（强制）

1. **所有新的神经中枢代码放在本目录 `src/nte_auction/new_app/`**；已有
   `src/nte_auction/navigation/` 作为静态页面网络底层继续独立复用，不视为旧神经中枢。
2. **绝不依赖、修改旧神经中枢或旧 `app`**：不导入旧 `app`/`automation` 流程与引擎、
   旧 `GameEye`/`LiveScreenObserver`/`GameHand`/`LiveSetupController` 等编排；旧中枢
   后续会在新中枢适配完成后**彻底删除**，新中枢不得留下对它的导入或运行期依赖。
   需要借鉴的旧逻辑（例如固定动作原子回执、面板按钮文本分类）已经/必须复制改写
   进 `new_app` 目录，而不是 import 旧模块。
3. **纯工具层可以复用**：`perception`（抓屏/OCR/HUD/快速区域/网格）、
   `agent.input`/`agent.window`/`agent.layout` 的底层守卫/输入原语/布局标定、
   `domain` 共享只读数据契约、`adapter.perception` 纯转换函数。注意当前
   `agent/__init__.py` 仍会再导出旧 `GameHand`；`new_app` 只导入上述纯子模块，
   清理旧中枢时应保留这些纯工具并去掉旧再导出。
4. 两套中枢代码并存；**不在旧中枢中加影子钩子或逐路径替换**。新中枢完整后只在
   入口处做新旧互斥切换测试，并保留切回旧版的退路。
5. 已完成用户确认的接口口径：
   - 回执类型：复用 `domain.actions.InputReceipt` / `DispatchStatus` / `ActionKind`
     纯共享数据契约；不调用旧手部实现；
   - 动作账本：**3.2 手部层只返回回执、不写账本**；3.3 新引擎在发送不可逆动作前
     统一落盘，使用独立的 `new_app` JSON 账本与独立文件，不改旧账本；
   - 停止语义：固定动作**开始前**检查一次停止；一旦开始按完整步骤原子执行完，
     不在步骤间插停止点；停止在后续等待/观测阶段生效；
   - 手部边界：只做**非页面跳转类业务固定动作**；页面跳转统一由 `navigation`
     的静态 `ActionSpec` 执行。

## 2. 当前文件职责

| 文件 | 职责 |
|---|---|
| `__init__.py` | 包级说明与公开导出 |
| `ports.py` | 新中枢最小端口：`MonotonicClockPort`、`StopPort`、`BusinessCapturePort` |
| `clock.py` | `SystemClock`：单调时钟 + 休眠（不依赖旧 `automation`） |
| `vision.py` | `LiveNavigationVision`：真实环境只读视觉适配器，实现局部视觉与全屏兜底两个导航端口（阶段 3.1） |
| `diagnose.py` | 阶段 3.1 只读页面诊断：`observe_once()`、`wait_for_target()` 与 CLI |
| `observer.py` | `LiveBusinessCapture` + `BusinessObserver`：新中枢只读业务观察层；单帧抓取（无稳定门）；系统价对账失败记 ERROR，并调用可选诊断落盘 |
| `grid_diagnostics.py` | `GridDiagnostics`：沿用旧中枢的网格调试图/失败诊断（三页原图、拼接图、meta JSON、失败 JSON；仅诊断，不影响识别） |
| `actions.py` | `FixedActionRun`：新中枢自己的固定动作原子序列与回执聚合 |
| `hand.py` | `BusinessHand`：新中枢手部业务固定动作层（复用纯输入工具/布局） |
| `stop.py` | `StopFlag`：线程安全停止标记（结构上满足 `StopPort`） |
| `budget.py` | `TimeBudget`：单调时钟回合截止预算 |
| `state.py` | 会话/回合两级显式状态机（迁移表独立复制改写） |
| `policies.py` | 纯策略：道具条件/分支、退出策略、玩家退出合并、最终出价安全门 |
| `ledger.py` | `NewAppActionLedger`：新中枢独立 JSON 安全动作账本（独立文件/状态机） |
| `setup.py` | `NewAppSetupController`：场地/仪器组/补全/预览/使用或购买准备编排 |
| `flow_types.py` / `flow_support.py` | 流程控制信号/回合证据收集器、导航/等待/回执/账本辅助 |
| `session_flow.py` / `round_flow.py` / `bid_flow.py` | 会话级、回合级与出价子流程 |
| `engine.py` | `NewAppEngine`：新中枢门面（RunSession 兼容的快照/事件/停止） |
| `session.py` | `NewAppRunSession`、`NewAppSessionFactory`、模型装配鸭子协议校验 |
| `paths.py` | `NewAppPaths`：独立账本/运行日志路径，以及 `failure_dir`（`data/logs/failures`）与 `grid_debug_dir`（`data/debug_grid`） |
| `environment.py` / `platform.py` | 新中枢只读预检、管理员权限检查与窗口聚焦工具 |
| `README.md` | 本文 |

## 3. 阶段 3.1：真实只读视觉适配器与页面诊断

`LiveNavigationVision` 结构上同时满足 `navigation.ports.NavigationLocalVisionPort`
与 `navigation.ports.NavigationFullReadVisionPort`：

- `capture_frame()`：`find_game_window()` + `capture_client(...)` 抓取单帧
  1920×1080 客户区画面；固定 `require_foreground=True`、
  `validate_current=CurrentWindowCheck.ALWAYS`；**不等待整帧稳定**；每次抓屏
  尝试令 `frame_id`/`batch_id` 同步递增；任何定位/抓屏失败均返回
  `CaptureOutcome.failure`；
- `ocr`：局部 rec-only 与全图解释共用的 `OcrReader`（默认 `RapidOcrReader`）；
- `read_screen(image)`：使用同一读取器的 `ReadOnlyInterpreter` 做全图 OCR/解释，
  返回 `ScreenRead`；仅作为 `PageNavigationInterpreter` 的显式
  `fallback_vision` 注入，供超时全图兜底使用。

只读页面诊断 CLI：

```powershell
$env:PYTHONPATH='src'
python -m nte_auction.new_app.diagnose
python -m nte_auction.new_app.diagnose --wait-for auction_home --timeout 10
```

单帧模式抓一帧只做局部锚点 rec-only；不提供全屏 OCR 诊断入口。
等待模式调用 `PageNavigationInterpreter`（正常只做局部轮询，超时经显式注入的
全屏兜底端口做一次兜底），到达目标页退出码 `0`，其余 `1`。该入口不注册停止信号，
使用 `Ctrl+C` 中断。

## 4. 阶段 3.2：只读业务观察层（`observer.py`）

### 4.1 `LiveBusinessCapture`

业务观察使用**单帧抓取**，不再连抓两帧比较稳定度：

- 每次逻辑抓屏只抓一帧；重新过窗口身份/前台/DPI/客户区守卫
  （`require_foreground=True`、`validate_current=ALWAYS`），保留抓屏前后窗口复核；
- 原整帧平均绝对差和网格 ROI 稳定判据已从 new_app 删除（不再有
  `stability.py`、`stable` 拒绝或 `roi` 稳定比较）；页面身份由 `navigation`
  状态机负责，业务字段由各就绪门/对账负责；
- 单帧通过窗口/前台/客户区守卫即视为已接受帧；为满足共享契约
  `FrameQuality.is_trustworthy`（`merge_observed_grid`、`quick_bid_amount` 等仍读
  `stable`），new_app 在内部把已接受单帧的 `stable` 置 True，**不再做像素稳定比较**；
- 定位/抓屏异常返回 `CaptureOutcome.failure`；
- `begin_batch()` 分配批次号，供网格顶/中/底三页共用同一 `batch_id`。

### 4.2 `BusinessObserver`

对外只读方法（失败返回 `None`，原因见 `last_error`，不向工作线程抛异常、不伪造
业务数据、不发送任何输入）：

| 方法 | 返回 | 说明 |
|---|---|---|
| `read_home()` | `HomeReading \| None` | 主页局部业务读取：当前组名/占位/开始匹配、场地、角色（`read_role=False` 时跳过角色）、资产（不做全屏 OCR；页面身份由导航已确认） |
| `read_panel_quick()` | `QuickPanelReading \| None` | 只抓单帧 + 小区域 read：面板标题、底部按钮、前 5 行预览仪器（不做全图 OCR） |
| `read_round_hud()` | `RoundHudReading \| None` | **P0-1b 前临时 legacy**：回合页完整 `ScreenRead` + `RoundHudObservation`（不滚动网格） |
| `read_settlement_hud()` | `SettlementHudReading \| None` | 结算页局部 HUD：框架 `Frame` + `SettlementHudObservation`（rec-only，不跳动画/不离开） |
| `read_report_hud()` | `ReportHudReading \| None` | **P0-1b 前临时 legacy**：举报界面完整 `ScreenRead` + `ReportHudObservation` |
| `read_report(round_read)` | `ReportObservation \| None` | **P0-1b 前临时 legacy**：读取举报页并用上一回合 `ScreenRead` 映射为领域观测 |
| `read_bid_amount()` | `BidAmountObservation \| None` | 只用局部快速区域金额回读；失败返回 `None` 由流程按超时轮询，不做全屏 OCR 兜底 |
| `capture_frame()` | `Frame \| None` | 取一帧已接受业务画面（单帧，不含 OCR） |
| `begin_batch()` / `capture_grid_frame(batch_id)` | `int` / `Frame \| None` | 网格三页同批抓单帧 |
| `merge_grid(frames, system_estimate=..., buff=..., round_no=...)` | `GridCaptureResult \| None` | 把同批次顶/中/底三帧合并为固定切片网格/对账结果 |

`PanelActionKind`：`REFILL`（补全）/`PURCHASE`（购买并使用）/`USE`（使用）/
`UNKNOWN`；由底部按钮文案按语义分类，不按价格/位置猜。

网格三页的**编排**（何时滚动、何时抓帧、失败重试）属于阶段 3.3 业务流程，不在本层
复制旧 `GameEye` 编排。流程按以下组合使用：

```python
batch_id = observer.begin_batch()
# hand.flush_grid_scrollbar(...)
# for target in (TOP, MIDDLE, BOTTOM):
#     hand.scroll_grid(..., target)
#     frame = observer.capture_grid_frame(batch_id)
# hand.scroll_grid(..., TOP)
grid = observer.merge_grid(
    frames, system_estimate=..., buff=..., round_no=...,
)
```

本层只读取业务字段；**页面身份与跳转判断统一由 `navigation` 负责**，业务数据
不写进页面节点。

## 5. 阶段 3.2：手部业务固定动作层（`hand.py` + `actions.py`）

`BusinessHand` 复用纯工具层 `GuardedInput`/`WindowGuard`/`Win32InputDriver` 与
`layout` 标定；固定动作编排、动作原子回执聚合 `FixedActionRun` 均在 `new_app`
内独立实现，不导入旧 `GameHand`/旧 `ActionRun`。

### 5.1 方法与动作边界

| 类别 | 方法 | 前置/说明 |
|---|---|---|
| 仪器组列表 | `scroll_instrument_group_list(attempt_id, notches)` | 仪器组弹层已打开；只滚左侧列表（-80..-1 / 1..80） |
| 仪器组列表 | `preview_instrument_group(attempt_id, group)` | 列表已定位；点击目标组卡片只预览 |
| 局内仪器 | `use_instrument_in_open_list(attempt_id, instrument_id, round_no=..., used_instruments=...)` | 局内仪器列表已打开；内部按剩余列表定位行/必要时点滚动条/点「使用」 |
| 出价 | `clear_bid_amount(attempt_id, round_no=...)` | 出价输入层已打开；只点「清空」 |
| 出价 | `enter_bid_amount(attempt_id, amount, round_no=...)` | 出价输入层已打开；按数字键盘输入 |
| 出价 | `submit_bid(attempt_id, amount, round_no=...)` | 出价输入层已打开；点击「确认出价」；提交后页面结果由流程经 `navigation` 等待 |
| 网格 | `scroll_grid(attempt_id, target, round_no=...)` | 回合页；点击滚动条定位顶/中/底 |
| 网格 | `flush_grid_scrollbar(attempt_id, round_no=...)` | 回合页；中→底→顶快速预滚消首见动画 |
| 结算 | `skip_settlement_animation(attempt_id, round_no=0)` | 结算页；只点「跳过动画」，不点退出 |

所有方法返回 `domain.actions.InputReceipt`。参数非法、未配置仪器组、不属于当前组
或停止请求已触发时返回 `NOT_SENT`（不发送任何输入）；固定动作一旦开始按完整
步骤原子执行，前序已发/可能已发后后续失败返回 `UNCERTAIN`；绝不自动重试。
`FixedActionRun` 使用 `_has_started` 标记而不是 `sent_at==0` 判断首次发送，避免
假时钟下 0 时刻发送歧义。

### 5.2 页面跳转走 `navigation`（不在手部层）

以下操作由 `navigation` 的静态边 `ActionSpec` 执行，不提供手部多步骤函数：

- 大世界→拍卖主页（`open_auction_home` 类函数禁止恢复）；
- 选择会场、开始匹配、打开/关闭仪器组弹层、补全/购买/使用决定后的页面切换；
- 打开/关闭出价输入层、打开/关闭局内仪器列表、打开/关闭举报、退出确认/取消、
  离开结算；
- 提交出价/使用仪器后的页面结果等待：业务流程调用对应手部动作后，使用
  `navigation` 的纯等待边（`round_N_bid_entry_submit` /
  `round_N_instrument_list_use_result`）等待并确认目标页面，不手工改当前页。

### 5.3 停止、回执与账本

- 固定动作开始前检查一次 `StopPort.is_requested()`；已停止返回 `NOT_SENT`，
  零输入；停止检查异常同样拒绝发送；
- 一旦开始不插停止点；停止请求在后续等待/观测阶段生效；
- 本层**不写动作账本**。阶段 3.3 新引擎在提交出价、确认退出、使用仪器等不可逆
  动作发送前先落盘独立的 `new_app` 账本（`PLANNED → SENT/UNCERTAIN → CONFIRMED`，
  含未决阻断/用户核对语义），具体账本结构在 3.3 实现时独立定义，不改旧账本格式/
  文件。`UNCERTAIN` 表示可能已发送，按“可能已生效”处理，绝不当作未发送重试。

## 6. 阶段 3.3：新中枢引擎、账本与会话工厂

### 6.1 独立动作账本（`ledger.py`）

`NewAppActionLedger` 使用独立文件 `data/new_app/action_ledger.json`（`NewAppPaths`），
不读写旧 `data/agent/action_ledger.json`，不导入旧 `automation.action_ledger`。
状态语义与既有安全口径一致：`PLANNED → SENT/UNCERTAIN/FAILED → CONFIRMED`，启动
读到未决动作须用户确认（`confirm_pending_clear`）且当前在安全页面；活跃对局标记
独立记录。提交出价、确认退出、使用仪器等不可逆动作均先 `plan` 落盘再发送；手返回
`NOT_SENT`/失败标记 `FAILED`，`SENT`/`UNCERTAIN` 按回执落账，眼睛确认后
`CONFIRMED`，未确认的已发动作保持 `UNCERTAIN` 未决阻断，绝不自动重发。

### 6.2 引擎流程（`engine.py` + `session_flow.py` / `round_flow.py` / `bid_flow.py`）

- **启动安全**：检查新账本未决动作/活跃标记；用 `PageNavigationInterpreter` 只读
  确认当前为 `PAGE_GRAPH.safe_pages` 四页之一（大世界/地图/都市闲趣/拍卖主页）；
  活跃回合/弹窗阻断；
- **预检/回主页**：`NewAppEnvironment` 只读预检；`_navigate_to_home` 通过
  `navigation.navigate/execute_transition` 回拍卖主页（大世界→地图→都市闲趣→主页
  多跳静态路径；从地图/都市闲趣启动则走对应较短路径）；
- **准备**：`NewAppSetupController` 按 `game_index` 区分首局与连续对局；两种情况
  都先局部读取主页资产/场地/当前仪器信息，按配置场地校验资产
  （海贝场无要求、珊瑚场 >1,000,000、珍珠场 >5,000,000），再按需通过
  `home_to_venue_select` + 会场边切换场地。首局额外做简单角色名校验，再执行
  3 分支仪器校验（面板“一键补全”先补全当前组；当前组是目标组时不再重开面板，
  否则重开面板选目标组；非补全时按当前组是否目标组关闭面板或选目标组）；
  连续对局跳过角色读取/校验，只区分“一键补全→补全当前组”和“非补全且当前组
  不是目标组→选择目标组（使用/购买）”。列表滚动/点击组预览走 `BusinessHand`，
  预览行指纹核对通过后按按钮语义走 `instrument_panel_to_home_use_group` 或
  `instrument_panel_to_purchase_confirm` + `purchase_confirm_to_home`；
- **开局**：`home_to_start_confirm` → 写活跃对局标记 → `start_confirm_to_round_1`；
- **回合**：导航确认回合页 → 道具决策/使用（先落账本、导航打开仪器列表、
  `BusinessHand.use_instrument_in_open_list`、`round_N_instrument_list_use_result`
  纯等待边确认自动关闭返回、观察确认）→ 完整 HUD/三页网格 →
  估价 → 可选举报（`round_N_to_report` / `report_to_round_close`）→ 出价模型 →
  退出策略/出价安全门；
- **出价**：出价意图先 `PLANNED` → `round_N_to_bid_entry` 打开出价层 →
  `BusinessHand.clear_bid_amount`/`enter_bid_amount` 输入 → `BusinessObserver`
  精确回读 → `submit_bid` 一次 → `round_N_bid_entry_submit` 纯等待边确认下一回合/
  结算；
- **退出**：`round_N_to_exit_confirm` → 停止检查 → `CONFIRM_EXIT` 先落账本 →
  `exit_confirm_to_safe_confirm` 确认并确认安全页；不回落出价；
- **结算/保存**：读取结算 HUD；必需字段未齐时**每次结算最多尝试一次**
  `BusinessHand.skip_settlement_animation`（`SENT`/`UNCERTAIN` 或未发送后都不再
  重复点击，后续只重读 HUD）+ 三页网格 + 自身昵称组装 `SettlementObservation` →
  构建 `GameRecord` → 保存 → `settlement_leave_to_safe` 离开结算并回主页。
- 所有快照/事件/记录使用既有 `domain` 契约（`RunSnapshot`/`RunEvent`/`RunOutcome`/
  `RunRecord`/`GameRecord`/`RoundRecord`），UI 可直接消费。

### 6.3 会话与入口兼容（`session.py`）

- `NewAppRunSession` 实现 `run()/snapshot()/events()/request_stop()`（线程安全只读
  快照/事件），可在会话结束后写独立运行日志；
- `NewAppSessionFactory(paths=NewAppPaths, store=..., ...)` 按 `RunRequest` +
  模型装配构造会话；`assembly` 只按鸭子协议读取 `valuation_model`/`bidding_model`/
  `valuation_snapshot`/`bidding_snapshot`/`provenance`，不导入旧 `app.assembly`；
- 入口切换（阶段 3.4a，2026-12-22 已实现）：`ui/entry.py` 支持 `--brain old|new`，
  未传时默认 `old`；显式 `new` 时延迟导入并只构造 `NewAppSessionFactory`
  （`paths=NewAppPaths.for_data_dir(旧 paths.data_dir)`，`store=services.store`），
  聚焦工具也切到 `new_app.platform.prepare_game_for_run`；`old` 仍使用
  `RealRunSessionFactory`。同一进程只构造一个工厂/worker，运行失败不自动回退，
  切换后端需重启；启动日志带 `backend=`。非法/缺失/重复 `--brain` 参数退出码 2。
- `platform.py` 提供新中枢自己的管理员检查/窗口聚焦工具 `prepare_game_for_run`，
  已供 `--brain new` 入口分支使用。

### 6.4 对账日志、出价模型日志与 debug 诊断（2026-12-22）

- **对账失败 Error**：`BusinessObserver.merge_grid()` 在 `not grid.verified or not
  grid.complete` 时记一条 `ERROR` 到 logger `nte_auction.new_app.observer`（进入
  `data/logs/app.log`），内容含 `tag`/回合/`verified`/`complete`/`status`/`system_estimate`/
  `lower_bound`/`delta`/`issues`/`detail`。每次采样合并各记一条；`merge_grid` 合并异常
  也记 `ERROR`。日志不改变返回值或放行判断。
- **出价模型返回 Info**：`round_flow._bid()` 在收到合法 `BiddingModelOutput` 后记一条
  `INFO` 到 `nte_auction.new_app.round_flow`，格式为
  `第 N 回合出价模型返回：系统估价=...，估价模型估价=...，出价模型出价=...`；
  字段分别取回合快照 `system_estimate`、`valuation_output.price_estimate` 与
  `BiddingModelOutput.bid_decision`。
- **debug 模式**：`--brain new --debug` 会把 `debug=True` 传入
  `NewAppSessionFactory`；每次网格合并写
  `data/debug_grid/<run_id>-new_app-<tag>-rN-<UTC时间>/`：
  `01_top_grid.png`/`02_middle_grid.png`/`03_bottom_grid.png`（566×564 可视窗）、
  `stitched.png`（566×1409）、`meta.json`（页/帧/对账/条目结构沿用旧中枢）。
- **对账失败诊断**：无论是否 `--debug`，对账未通过时也写
  `data/logs/failures/<run_id>-new_app-<tag>-rN.json` + `-p1/p2/p3.png` +
  HUD 帧 `<run_id>-new_app-f<frame_id>-<tag>.png`；JSON 字段与旧中枢一致
  （`tag`/`round_no`/`system_estimate`/`buff`/`complete`/`verified`/`issues`/
  `reconciliation`/`items`）。`new_app` 标识用于区分旧中枢 `-eye-` 产物；保存异常
  只记日志、不影响流程。
- **加倍局对账折中放行**（2026-12-22；临时折中，搞清官方计算机制后可能回退或调整）：
  仅对 `GOLD_DOUBLE` / `PURPLE_DOUBLE`
  的**回合观测**生效。要求 `grid.complete=True` 且无 conversion issue、无不可计价项、
  对账为 `MISMATCH`（`verified` 仍为 False），并严格满足
  `system_estimate < lower_bound < 2 * system_estimate`；满足时按自算下界继续、
  **不重新采样**，并在事件流记一条 WARNING（保留原 ERROR/诊断落盘）。
  该折中用于官方当前估价少算未揭盲彩色轮廓加倍的场景；`lower_bound ≥ 2×系统估价`、
  非加倍局、转换问题、不可计价项和**结算**仍走严格对账，不在此例外内。
  `GridCaptureResult.conversion_issues` 单独保留转换问题，避免把低置信/形状冲突
  混入让步条件。

## 7. 当前已知限制（留给阶段 3.4+）

1. 入口开关已实现（默认旧版，显式 `--brain new`）；2026-12-22 已实机跑通主流程两局，
   但换场/补全/购买/举报/退出/停止/异常等分支尚待覆盖；旧账本已清理，新账本首次运行
   创建；跨账本只读 guard 尚未写进入口；
2. 静态页面配置已补齐锚点（30/30 页 local+full，0 占位、0 `review_note`；会场关闭
   为点击 X 的显式边，6 条仪器列表返回为点击列表右上角 X 的显式边，“使用”后自动
   关闭回当前回合由 `round_N_instrument_list_use_result` 纯等待边确认；购买确认按
   用户确认文案/同布局补入）。14 个主场景真实截图回放局部/全图均命中；购买确认尚无截图回放，所有
   锚点仍需 Win10 实机 `diagnose` 逐页复核；启动安全已接受 `PAGE_GRAPH.safe_pages`
   全四页，地图/都市闲趣启动会自动导航回拍卖主页；
3. 旧中枢仍原样保留；新中枢验收彻底完成后才会删除旧中枢/旧手部多步骤函数；
4. `BusinessObserver` 的主页/仪器面板/出价金额/结算已改为局部 rec-only；回合 HUD
   与举报 HUD 在 P0-1b 前暂由 `legacy_fullscreen.py` 全屏读取，禁止新增调用，待
   P0-1b 补齐局部行区域标定后删除；
5. 网格三页滚动/抓帧编排在引擎流程组合；`merge_grid` 只接受同批次三帧已接受画面
   （窗口/前台/客户区可靠，但不再做双帧稳定比较）。
