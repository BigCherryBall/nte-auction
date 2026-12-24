# 界面状态机网络（navigation）

> 状态：**阶段 0（基线冻结）+ 阶段 1（静态页面网络模型与只读观察）+
> 阶段 2（2.1 页面导航解释器、2.2 元动作执行器、2.3 静态导航服务）已实现**；
> 阶段 3.1~3.3 的新中枢骨架、只读视觉/业务观察、手部固定动作、独立账本、
> 流程引擎与会话工厂见 [`../new_app/README.md`](../new_app/README.md)；桌面
> 入口已提供显式 `--brain new` 开关（默认旧版），尚未实机。
> 2026-12-22：静态页面锚点已按实机截图与用户确认补齐（30/30 页均有 local+full，
> 0 占位锚点、0 `review_note` 边）；购买确认弹窗按用户确认文案/同布局补入，
> 尚待实机 `diagnose` 复核。
> 本目录是新增的 UI 页面状态层；**不替换旧神经中枢，不接入真实运行期流程**。
> 旧 `AutomationEngine`、`GameEye`、`GameHand`、动作账本与现有安全门语义保持原样。

相关文档：[界面状态机网络方案评估（临时）](../../../docs/界面状态机网络方案评估（临时）.md)、
[新神经中枢（new_app）](../new_app/README.md)、
[旧神经中枢](../automation/README.md)、[感知层](../perception/README.md)、
[真实手](../agent/README.md)。

## 1. 阶段 0：基线冻结

阶段 0 只做边界冻结，不改动旧流程：

- 旧会话/回合/退出/结算流程继续作为唯一运行路径；
- `GameHand` 固定动作、窗口守卫、`InputReceipt`、动作账本和停止语义不变；
- 现有三种重点跳转的旧路径位置记录如下（实际耗时在实机验收时记录）：
  1. 拍卖主页 → 游戏内第 1 回合：`automation/session_flow.py` 的 `_start_game`
     点击开始后进入 `_await_round_page(1, ...)`；
  2. 回合内强制退出 → 主界面：`automation/exit_flow.py` 的 `_exit_transaction`
     确认退出后等待 `_EXIT_CONFIRMED_PAGES`，随后由 `_navigate_to_home` 导航；
  3. 拍卖结算 → 主界面：`automation/session_flow.py` 的 `_play_game` 保存后
     `_navigate_to_home(allow_leave_settlement=True, ...)`。

本目录新增代码与旧中枢并行存在，不主动发动作、不写账本、不改变当前运行结果。

## 2. 阶段 1：模型与只读观察

### 2.1 文件职责

| 文件 | 职责 |
|---|---|
| `model.py` | 不可变模型：`PageId`、`PageActionId`、`PageAnchor`、局部/全图条件、`ClickAction`/`KeyAction`/`ScrollAction`/`PauseAction` 元动作、`ActionSpec`、`TransitionSpec`、`PageSpec`、`PageGraph`、`PageVisit` 及 `PageGraph.validate()` |
| `catalog.py` | 当前游戏版本的静态页面网络 `PAGE_GRAPH`：页面节点、锚点、静态跳转边与元动作封装列表 |
| `observer.py` | `PageNetworkObserver`：只读局部观察 `observe_local` 与全图 token 兜底观察 `observe_full` |
| `ports.py` | 导航运行小型端口：`NavigationLocalVisionPort`、`NavigationFullReadVisionPort`、`NavigationClockPort`、`NavigationStopPort` |
| `interpreter.py` | 阶段 2.1 页面导航解释器 `PageNavigationInterpreter` 与 `PageWaitResult` |
| `actions.py` | 阶段 2.2 元动作执行器 `PrimitiveActionExecutor` 与 `ActionExecutionResult` |
| `service.py` | 阶段 2.3 静态导航服务 `PageNavigationService`、`RouteResolution`、`NavigationResult` |
| `__init__.py` | 公开导出 |

### 2.2 设计边界

- **页面节点就是界面状态**：大世界、地图、都市闲趣、拍卖主页、主页各弹层、回合 1~6、各回合的出价输入层/仪器列表、举报、退出确认、结算各自是独立 `PageId`。
- **节点不保存业务数据**：金额、资产、场地、仪器组、回合数据、模型结果、账本等仍在旧流程/领域对象中；节点只保存锚点、跳转边和静态动作描述。
- **静态配置在导入时构建后不再修改**；`PageGraph.validate()` 检查：
  - 页面映射键与 `PageSpec.page_id` 一致；
  - 所有跳转/恢复目标存在；
  - `transition_id` 全局唯一；
  - 入口页面存在、至少有一个安全页面；
  - 带动作的跳转边目标不能仍是当前页面（动作列表完成后必须改变界面）；
  - 所有页面都能从入口页面沿跳转/恢复边到达。
- **节点层级**：`PageSpec.layer` 表示覆盖层级；弹层/确认框高于基础页面。同一最高层同时命中多个不同页面时观察结果返回 `None`（冲突 fail-closed）。
- **多结果跳转**：`TransitionSpec.targets` 是目标元组；例如第 N 回合提交出价后可能去第 N+1 回合或结算，退出确认/离开结算可能回大世界或拍卖主页。
- **识别点不臆造**：未人工确认的锚点不在代码里猜文字/区域，使用空条件锚点 + 统一批注 `【待人工核对】...`，由后续人工补充。

### 2.3 界面跳转动作：只允许元动作封装列表

`ActionSpec` 不再引用 `ActionKind`、`UiTarget` 字段或 `hand_method` 处理函数，只包含：

- `action_id: PageActionId`
- `description: str`
- `steps: tuple[PrimitiveAction, ...]`

`steps` 只允许四种具体对象：

| 元动作对象 | 含义 |
|---|---|
| `ClickAction(point)` | 点击指定 1920×1080 设计坐标 |
| `KeyAction(virtual_key)` | 按下/抬起指定虚拟键 |
| `ScrollAction(point, notches)` | 在指定坐标滚动指定格数 |
| `PauseAction(seconds)` | 停顿（仅节奏控制，不是输入元动作） |

约束：

1. 带动作的跳转边在 `steps` 全部执行完后才进入目标界面识别；`steps` 执行过程中不做页面识别。
2. 带动作的跳转边目标不能仍是当前页面（`PageGraph.validate()` 静态校验）。
3. `open_auction_home` 这类跨多界面的多步骤函数不进入页面网络，后续会被删除；界面跳转只使用上述元动作列表。
4. 提交出价、选择仪器、金额输入/回读等复杂操作属于中枢业务流程直接调用手部功能，**不是界面跳转动作**，不写入 `ActionSpec`。
5. 不能完全确定的跳转不强行猜动作：`action=None` + `review_note` 统一批注 `【待人工核对】...`。

### 2.4 当前登记的节点（阶段 1）

- 大世界链路：`GAME_MAIN_WORLD` → `GAME_MAIN_MAP` → `GAME_MAIN_CITY_LIFE` → `AUCTION_HOME`
- 主页：`AUCTION_HOME`、`HOME_VENUE_SELECT`、`HOME_INSTRUMENT_PANEL`、`HOME_REFILL_CONFIRM`、`HOME_PURCHASE_CONFIRM`、`HOME_START_CONFIRM`
- 回合：`AUCTION_ROUND_1` ~ `AUCTION_ROUND_6`，每回合各自的 `ROUND_N_BID_ENTRY`、`ROUND_N_INSTRUMENT_LIST`
- 其它：`REPORT`、`EXIT_CONFIRM`、`AUCTION_SETTLEMENT`

说明：

- `REPORT` / `EXIT_CONFIRM` 在不同回合中的画面锚点可能不含回合号，阶段 1 各保留一个共享节点；其返回回合的边以全部 6 个回合页作为可能目标，具体回合由流程上下文决定。
- 页面内操作（仪器组滚动、预览指纹核对、金额输入/回读、网格三页采样、结算动画跳过等）不是页面节点或页面跳转边，仍属于业务流程层。
- 2026-12-22 已按实机截图与用户确认补齐静态配置：30/30 页均有 local+full 锚点，0 占位、0 `review_note` 边。大世界用 `ESC`+`Enter`；地图用 `都市闲趣`+`异象委托`；都市闲趣局部用 `都市闲趣`、全图兜底用 `都市闲趣`+`大亨计划激励金`；会场/开始/补全/购买确认与举报/退出确认/局内仪器列表均补了局部锚点。会场选择页右上角 X 返回主页改为显式点击边；6 条 `round_N_instrument_list_to_round` 为点击仪器列表右上角 X 返回当前回合的显式点击边；另加 6 条 `round_N_instrument_list_use_result` 纯等待边（`action=None`），流程点击「使用」后仪器列表自动关闭，再用该边等待并确认返回当前回合页。购买确认弹窗（`是否确认购买此仪器组合？…费用无法退回`）按用户确认的原文与同布局补入，尚无历史截图回放，待实机复核。

### 2.5 只读观察接口

```python
from nte_auction.navigation import PAGE_GRAPH, PageNetworkObserver

observer = PageNetworkObserver(PAGE_GRAPH)
# 局部快速观察：只对锚点区域做 rec-only OCR；不要求整帧 stable，但要求窗口有效且前台
visit = observer.observe_local(frame, ocr)
# 超时/诊断全图观察：复用现有 ScreenRead.tokens，不重新 OCR
visit_full = observer.observe_full(screen_read)
```

返回 `PageVisit(page_id, anchor_id, mode, evidence)` 或 `None`。占位锚点没有识别条件，不会参与匹配。阶段 1 不把它接入 `GameEye` / `AutomationEngine`。

### 2.6 阶段 2.1：页面导航解释器

`interpreter.py` 提供 `PageNavigationInterpreter`：只做“等待目标页面到达 + 超时
全图兜底观察”，**不发送任何输入、不执行跳转动作或恢复动作、不接入旧运行路径**。

通过小型端口注入只读依赖：

| 端口 | 要求 | 说明 |
|---|---|---|
| `NavigationLocalVisionPort` | `capture_frame() -> CaptureOutcome`、`ocr -> OcrReader` | 单次抓屏 + 局部锚点 rec-only 的正常轮询能力 |
| `NavigationFullReadVisionPort` | `read_screen(image) -> ScreenRead` | 全图 OCR 能力；只通过 `fallback_vision` 注入，仅供超时兜底使用 |
| `NavigationClockPort` | `monotonic()`、`sleep(seconds)` | 现有 `ClockPort`/`SystemClock` 结构上满足 |
| `NavigationStopPort` | `is_requested()` | 现有 `StopToken` 结构上满足；可传 `None` 表示不检查停止 |

等待语义：

1. **正常轮询**：每轮只抓单帧并调用 `observe_local()` 局部锚点 rec-only；未命中
   或抓屏被拒继续下一轮。不要求整帧 `stable`，未命中不触发全图 OCR，也不调用
   `GameEye.sample_page()` 的稳定门/全图回退。
2. **超时兜底**：到达 `timeout_seconds` 后做一次全图兜底：抓单帧 → 通过显式注入的
   `fallback_vision.read_screen()` 得到 `ScreenRead` → `observe_full()`；未注入
   fallback 端口时超时显式返回 `ERROR`。占位锚点自然不参与匹配。不执行恢复动作。
3. **停止检查**：轮询、抓屏、OCR 及兜底关键点检查停止信号；请求停止后返回
   `STOPPED`，不继续后续观察。

`PageWaitResult`：

- `status`：`REACHED`（到达目标集合中的页面）、`TIMEOUT_KNOWN_PAGE`（超时兜底
  识别到其它已知页）、`TIMEOUT_UNKNOWN`（超时兜底无法识别/占位页）、`STOPPED`、
  `ERROR`（抓屏/OCR 异常或非法返回）；
- `visit`：对应的 `PageVisit`（`visit.mode` 区分 LOCAL/FULL）；
- `targets`、`elapsed_seconds`、`poll_count`、`error`。

使用示例（仅接口示意，依赖由调用方注入）：

```python
from nte_auction.navigation import PageId, PageNavigationInterpreter, PageNetworkObserver

interpreter = PageNavigationInterpreter(
    vision=vision,                 # NavigationLocalVisionPort
    fallback_vision=vision,        # NavigationFullReadVisionPort，仅超时兜底使用
    clock=clock,
    stop=stop_token,
    observer=PageNetworkObserver(),
)
result = interpreter.wait_for(
    (PageId.AUCTION_ROUND_2, PageId.AUCTION_SETTLEMENT),
    timeout_seconds=90.0,
)
if result.reached and result.visit is not None:
    ...
```

### 2.7 阶段 2.2：元动作执行器

`actions.py` 提供 `PrimitiveActionExecutor`：只执行 `ActionSpec.steps` 中的
`ClickAction` / `KeyAction` / `ScrollAction` / `PauseAction`，不包含出价、仪器
选择等复杂业务操作，也不修改旧 `GameHand`。

- 输入原语全部经现有 `GuardedInput` 发送：每次点击/按键前重新经过窗口身份/前台/
  DPI/客户区尺寸守卫；长滚动仍由 `GuardedInput` 分批重查守卫；
- 不自动重试；第一步明确未发送则整条结果为 `NOT_SENT`；前序输入已发送/可能发出
  后后续步骤失败，整条结果标记为 `UNCERTAIN`，不谎报未发送；
- 动作列表作为一个固定跳转动作原子执行：**开始前**检查停止请求（若已停止返回
  `STOPPED`/`NOT_SENT`，不发送任何输入）；一旦开始按列表顺序执行完成，不在步骤
  间插入停止点（与旧手固定动作一致），停止请求随后在等待目标页阶段立即生效；
- `ActionExecutionResult` 字段：`action_id`、可选 `transition_id`、`status`
  （`COMPLETED`/`STOPPED`/`FAILED`）、`dispatch_status`（`SENT`/`NOT_SENT`/
  `UNCERTAIN`）、失败步骤下标 `step_index`、首次发送时间 `sent_at`、`error`。

### 2.8 阶段 2.3：静态导航服务

`service.py` 提供 `PageNavigationService`，组合解释器与元动作执行器，按不可变
`PageGraph` 查边并执行；不依赖旧 `AutomationEngine`。

**路由查询 `resolve_route(current_page, targets)`：**

- 直连边优先：查找当前页 `next_pages` 中 `targets` 与请求目标集合相同的边；
- 仅有一条候选时：若该边带任何非空 `review_note`（无论是否带动作）返回
  `PENDING_REVIEW`；否则返回 `FOUND`（`action=None` + 空 `review_note` 为纯等待
  边）；
- 多条直接候选（如会场选择页多条返回主页的边）返回 `AMBIGUOUS` 并附候选，
  流程层需用 `execute_transition(transition_id)` 显式选边；
- 无直连边且目标是单个页面时，只查找经过“单一确定目标边”的唯一简单路径；
  多条路径返回 `AMBIGUOUS`，无路径返回 `NO_PATH`；多目标集合不做自动多跳；
- 多跳规划不使用 `recovery_edges`；路径中任一边带 `review_note` 时在规划阶段
  返回 `PENDING_REVIEW`，不会先执行前面的动作。

**执行入口：**

- `execute_transition(transition_id)`：执行显式选定的静态边；
- `navigate(current_page, targets)`：调用 `resolve_route`，仅在 `FOUND` 时按
  顺序执行路径（歧义/待核对/无路均不发送动作）；
- 有动作边先完整执行 `ActionSpec.steps`：`ACTION_FAILED` 或 `STOPPED` 时不再
  等待；完成后等待该边全部可能结果页 `TransitionSpec.targets`；
- `action=None` 且无 `review_note` 的边只调用解释器等待结果页，不发送输入。

`NavigationResult.status`：`REACHED`、`PENDING_REVIEW`、`AMBIGUOUS`、`NO_PATH`、
`ACTION_FAILED`、`WAIT_FAILED`（具体超时/识别/异常原因见 `wait_result`）、
`STOPPED`。`NavigationResult` 同时携带 `route`、
`completed_transition_ids`、当前/失败或最后一条 `transition`、`action_result`、
`wait_result`、`candidates`、`error`。

```python
service = PageNavigationService(interpreter=interpreter, executor=executor)
result = service.navigate(PageId.AUCTION_HOME, (PageId.HOME_INSTRUMENT_PANEL,))
if result.reached:
    ...
```

### 2.9 当前限制（留给后续阶段）

1. 桌面入口已提供互斥开关（`--brain new`；默认仍旧版）；阶段 2 接口与真实环境视觉
   适配器已由 `new_app` 会话工厂构造并调用，但尚未实机运行；
2. 超时后只做一次全图兜底识别并返回结果，尚未接入恢复边/恢复动作与重试/时间
   预算（留待阶段 4）；
3. 静态锚点已按实机截图补齐并用真实截图回放（14 个主场景局部/全图均命中）；
   购买确认弹窗仅有用户确认文案/布局、尚无截图回放，其余页面仍需 Win10 实机
   `diagnose` 逐页复核；启动安全已统一为 `PAGE_GRAPH.safe_pages` 四页（大世界/
   地图/都市闲趣/拍卖主页），地图/都市闲趣启动后由 `_navigate_to_home` 沿静态
   路径自动回拍卖主页；
4. 多结果边需按完整目标集合或显式 `transition_id` 选择；多跳只支持唯一确定
   路径，歧义交回流程层；
5. 真实环境只读视觉适配器已在阶段 3.1 的 `new_app/vision.py` 提供，并由新中枢
   会话工厂使用；旧 `GameEye`/`AutomationEngine` 仍未被接入；
6. 静态配置的图形化核对脚本见 §2.10。

### 2.10 静态配置截图标记脚本（`scripts/mark_page_network.py`）

离线核对/微调工具：首次运行从 `PAGE_GRAPH` 导出每个界面的可编辑微调数据，
再按微调数据把局部判定/局部排除区域和点击/滚轮动作点画到 1920×1080 截图上；
`--apply` 通过校验后把修改后的坐标写回正式代码常量。不读游戏、不发输入。

```powershell
# 全测：截图目录下放 1.png ~ 30.png，输出 <目录>/mark/1-mark.png ~ 30-mark.png
python scripts\mark_page_network.py <截图目录>
python scripts\mark_page_network.py <截图目录> --full

# 单测 / 选测：只处理指定编号（其他编号缺失不报错）
python scripts\mark_page_network.py <截图目录> --single 4
python scripts\mark_page_network.py <截图目录> --only 4,10,30

# 手工改完 mark/tune/ 下的坐标后重新出图；--reset-tune 丢弃修改重新从正式代码导出
python scripts\mark_page_network.py <截图目录> --single 4
python scripts\mark_page_network.py <截图目录> --single 4 --reset-tune

# 把微调数据应用到正式代码（写回 catalog/quick_probe/layout 中的坐标常量）
python scripts\mark_page_network.py <截图目录> --apply
python scripts\mark_page_network.py <截图目录> --apply --single 4

# 查看编号顺序；可用 --font 指定中文字体（默认自动查找）
python scripts\mark_page_network.py --list-order
python scripts\mark_page_network.py <截图目录> --font C:\Windows\Fonts\msyh.ttc
```

**微调数据文件（每个界面独立、判定与动作分开）：**

- `mark/tune/<编号>/anchors.json`：界面判定（标点）区域，字段 `x0/y0/x1/y1`
  （1920×1080 像素，左上含右下不含）；`usages` 里的 `box_kind` 为
  `condition`（局部判定）或 `exclusion`（局部排除）。
- `mark/tune/<编号>/actions.json`：点击/滚轮动作点，字段 `x/y`；滚轮项另有
  `notches`。判定区域与动作点分文件存放，互不混在一起。
- 每项带 `source_ref`，指向正式代码常量（如
  `quick_probe.HOME_START_QUICK_REGION`、`catalog._WORLD_ESC_QUICK_REGION`、
  `layout.UiTarget.HOME_SELECT_VENUE`、`layout._CITY_LIFE_SCROLL_DOWN_NOTCHES`）。
  多个界面可能共享同一 `source_ref`（例如回合页头、确认/取消按钮、回合操作按钮）；
  `--apply` 会校验所有选中微调文件：与正式代码当前值相同的旧副本不算冲突，
  只有出现多个不同修改值才拒绝应用；应用成功后会把所有 tune 文件中同一
  `source_ref` 的坐标同步为新值。`mark/tune/README.txt` 内置同样说明。

标记含义：红色实线框=局部判定 `OcrRegion` 实际截取范围（框与截取等大）；
橙色虚线框=局部排除范围；绿色十字=点击点；黄色菱形=滚轮点；标签同时显示
`source_ref`；按键/停顿/全图兜底条件/纯等待边列在图内说明中。`mark/order.txt`
同时记录顺序：

| 编号 | PageId | 编号 | PageId | 编号 | PageId |
|---|---|---|---|---|---|
| 1 | `game_main_world` | 11 | `round_1_bid_entry` | 21 | `round_4_instrument_list` |
| 2 | `game_main_map` | 12 | `round_1_instrument_list` | 22 | `auction_round_5` |
| 3 | `game_main_city_life` | 13 | `auction_round_2` | 23 | `round_5_bid_entry` |
| 4 | `auction_home` | 14 | `round_2_bid_entry` | 24 | `round_5_instrument_list` |
| 5 | `home_venue_select` | 15 | `round_2_instrument_list` | 25 | `auction_round_6` |
| 6 | `home_instrument_panel` | 16 | `auction_round_3` | 26 | `round_6_bid_entry` |
| 7 | `home_refill_confirm` | 17 | `round_3_bid_entry` | 27 | `round_6_instrument_list` |
| 8 | `home_purchase_confirm` | 18 | `round_3_instrument_list` | 28 | `report` |
| 9 | `home_start_confirm` | 19 | `auction_round_4` | 29 | `exit_confirm` |
| 10 | `auction_round_1` | 20 | `round_4_bid_entry` | 30 | `auction_settlement` |
