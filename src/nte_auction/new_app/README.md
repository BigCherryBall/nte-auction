# 新神经中枢（new_app）

> 状态：**阶段 3.1 + 阶段 3.2 已实现（2026-12-22）**：
> 3.1 为 `new_app` 包骨架、真实只读视觉端口适配器与只读页面诊断入口；
> 3.2 为新中枢自己的只读业务观察层与手部业务固定动作层。
> 尚未实现新流程/引擎/会话、动作账本与桌面入口切换；**不接入旧神经中枢，不会
> 自动发送任何游戏输入**。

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
   需要借鉴的旧逻辑（例如固定动作原子回执、面板按钮文本分类、网格稳定性判据）
   已经/必须复制改写进 `new_app` 目录，而不是 import 旧模块。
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
| `vision.py` | `LiveNavigationVision`：真实环境只读 `NavigationVisionPort` 适配器（阶段 3.1） |
| `diagnose.py` | 阶段 3.1 只读页面诊断：`observe_once()`、`wait_for_target()` 与 CLI |
| `stability.py` | 稳定抓屏的纯图像判据：整帧平均绝对差、网格 ROI 轮廓微光容忍 |
| `observer.py` | `LiveBusinessCapture` + `BusinessObserver`：新中枢只读业务观察层 |
| `actions.py` | `FixedActionRun`：新中枢自己的固定动作原子序列与回执聚合 |
| `hand.py` | `BusinessHand`：新中枢手部业务固定动作层（复用纯输入工具/布局） |
| `README.md` | 本文 |

## 3. 阶段 3.1：真实只读视觉适配器与页面诊断

`LiveNavigationVision` 结构上满足 `navigation.ports.NavigationVisionPort`：

- `capture_frame()`：`find_game_window()` + `capture_client(...)` 抓取单帧
  1920×1080 客户区画面；固定 `require_foreground=True`、
  `validate_current=CurrentWindowCheck.ALWAYS`；**不等待整帧稳定**；每次抓屏
  尝试令 `frame_id`/`batch_id` 同步递增；任何定位/抓屏失败均返回
  `CaptureOutcome.failure`；
- `ocr`：局部 rec-only 与全图解释共用的 `OcrReader`（默认 `RapidOcrReader`）；
- `read_screen(image)`：使用同一读取器的 `ReadOnlyInterpreter` 做全图 OCR/解释，
  返回 `ScreenRead`，供 `PageNavigationInterpreter` 超时全图兜底。

只读页面诊断 CLI：

```powershell
$env:PYTHONPATH='src'
python -m nte_auction.new_app.diagnose
python -m nte_auction.new_app.diagnose --full
python -m nte_auction.new_app.diagnose --wait-for auction_home --timeout 10
```

单帧模式抓一帧做局部锚点 rec-only；`--full` 额外做全图 OCR/解释与 `observe_full`；
等待模式调用 `PageNavigationInterpreter`（正常只做局部轮询，超时一次全图兜底），
到达目标页退出码 `0`，其余 `1`。该入口不注册停止信号，使用 `Ctrl+C` 中断。

## 4. 阶段 3.2：只读业务观察层（`observer.py`）

### 4.1 `LiveBusinessCapture`

业务观察需要的**稳定抓屏**（与导航的单帧抓屏分开）：

- 每次逻辑抓屏连续抓两帧（同 `frame_id`/同 `batch_id`），每帧重新过窗口身份/
  前台/DPI/客户区守卫（`require_foreground=True`、`validate_current=ALWAYS`）；
- 间隔默认 0.15s；整帧比较逐通道平均绝对差 ≤0.75/255；
- 可传 `roi` 对网格区域做稳定判断，允许已揭示藏品轮廓微光（判据实现在
  `stability.py`，从已验证逻辑复制改写，不依赖旧 `app.live_eye`）；
- 不稳定时仍返回 `CaptureOutcome.success` 但 `quality.stable=False` 与 notes，
  由 `BusinessObserver` 拒绝使用；定位/抓屏异常返回 `CaptureOutcome.failure`；
- `begin_batch()` 分配批次号，供网格顶/中/底三页共用同一 `batch_id`。

### 4.2 `BusinessObserver`

对外只读方法（失败返回 `None`，原因见 `last_error`，不向工作线程抛异常、不伪造
业务数据、不发送任何输入）：

| 方法 | 返回 | 说明 |
|---|---|---|
| `read_home()` | `HomeReading \| None` | 主页完整 HUD（场地/角色/组/资产/overlay）+ 快捷区域当前组名/占位/开始匹配文案 |
| `read_instrument_panel()` | `PanelReading \| None` | 仪器组弹层完整读取：`InstrumentPanelObservation` + 底部按钮文案与 `PanelActionKind` |
| `read_panel_quick()` | `QuickPanelReading \| None` | 只抓稳定画面 + 小区域 read：面板标题、底部按钮、前 5 行预览仪器（不做全图 OCR） |
| `read_round_hud()` | `RoundHudReading \| None` | 回合页完整 `ScreenRead` + `RoundHudObservation`（不滚动网格） |
| `read_settlement_hud()` | `SettlementHudReading \| None` | 结算页完整 `ScreenRead` + `SettlementHudObservation`（不跳动画/不离开） |
| `read_report_hud()` | `ReportHudReading \| None` | 举报界面完整 `ScreenRead` + `ReportHudObservation` |
| `read_report(round_read)` | `ReportObservation \| None` | 读取举报页并用上一回合 `ScreenRead` 映射为领域观测 |
| `read_bid_amount()` | `BidAmountObservation \| None` | 先用稳定帧做快速区域金额回读，失败再同帧完整 OCR 兜底；只返回严格精确金额/合法空输入 |
| `capture_stable_frame(roi=None)` | `Frame \| None` | 取一帧可信稳定画面（不含 OCR） |
| `begin_batch()` / `capture_grid_frame(batch_id, roi=...)` | `int` / `Frame \| None` | 网格三页同批抓帧 |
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
#     frame = observer.capture_grid_frame(batch_id, roi=GRID_VIEW_BOX)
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
  `navigation` 的纯等待边（如 `round_N_bid_entry_submit`）或后续阶段补齐的边等待。

### 5.3 停止、回执与账本

- 固定动作开始前检查一次 `StopPort.is_requested()`；已停止返回 `NOT_SENT`，
  零输入；停止检查异常同样拒绝发送；
- 一旦开始不插停止点；停止请求在后续等待/观测阶段生效；
- 本层**不写动作账本**。阶段 3.3 新引擎在提交出价、确认退出、使用仪器等不可逆
  动作发送前先落盘独立的 `new_app` 账本（`PLANNED → SENT/UNCERTAIN → CONFIRMED`，
  含未决阻断/用户核对语义），具体账本结构在 3.3 实现时独立定义，不改旧账本格式/
  文件。`UNCERTAIN` 表示可能已发送，按“可能已生效”处理，绝不当作未发送重试。

## 6. 当前已知限制（留给阶段 3.3+）

1. 3.2 没有业务流程/引擎/会话/入口切换，也没有 `new_app` 动作账本；真实 Win10
   输入尚未接线测试；
2. 静态页面配置中 5 个占位锚点、7 条待核对边、若干仅全图/缺失局部锚点仍待人工
   补齐；不由代码猜测；
3. `BusinessObserver` 的全图读取依赖完整稳定抓屏与全图 OCR，耗时仍较高；快速
   路径（面板/金额）已优先走小区域 rec-only；
4. 网格三页的滚动/抓帧编排在 3.3 流程中组合；`merge_grid` 只接受同批次三帧且
   质量可信的稳定帧；
5. 所有真实发送前还需 3.3 引擎先完成新 `new_app` 账本与安全门接线。
