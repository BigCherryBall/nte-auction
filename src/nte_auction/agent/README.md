# 手（`agent`）——P4 窗口守卫、输入原语与固定页面操作

> 状态：**P4 已完成并验收；P7 已追加实机所需的只读/辅助动作与 bug1 修正
> （2026-12-20，实机验收进行中）**。标定版本 `2026-12-20.p7.1`（见 `layout.py`），
> 针对当前游戏版本、**1920×1080 窗口化客户区**。P7 追加内容见 §10 与
> [P7 实现报告](../../../docs/P7实现报告.md)。
>
> 相关文档：[感知层](../perception/README.md)、[适配器](../adapter/README.md)、
> [神经中枢](../automation/README.md)、[代码规范](../../../docs/代码规范.md)、
> [P4 计划](../../../docs/系统实施计划评审稿.md)、
> [P4 实现报告](../../../docs/P4实现报告.md)。

## 1. 边界与目录

手只做三件事：**输入原语、窗口/焦点守卫、固定页面动作**。它不读屏、不判断游戏
效果、不等待页面变化、不决定重试；成功与否由中枢根据眼睛观测判断。本包含：

| 文件 | 职责 |
|---|---|
| `layout.py` | 标定版本、1920×1080 设计坐标、全部语义目标、滚动落点与输入参数上限 |
| `window.py` | 窗口/焦点/DPI/客户区守卫；Win32 只读后端；设计坐标→屏幕坐标换算 |
| `input.py` | 鼠标/滚轮/按键驱动、`GuardedInput` 原语、`ActionRun` 多步回执聚合 |
| `hand.py` | `GameHand`：实现 `automation.ports.HandPort` 的 14 个固定动作 + 网格滚动 |

`agent` **不导入** `perception`；它只依赖 `domain`/标准库/Win32。`GameHand` 返回
`domain.actions.InputReceipt`，不返回布尔“成功”。

## 2. 标定与坐标

- **设计坐标**为 1920×1080 客户区像素（`layout.DesignPoint`）。实际点击位置 =
  当前窗口客户区左上角 + 设计点；客户区必须与标定尺寸**完全相等**，不按比例缩放。
  窗口移动后每次原语仍使用新的客户区原点。
- 标定版本由 `CalibrationProfile.version` 携带，必须等于
`CALIBRATION_VERSION="2026-12-20.p4.2"`。任何目标/滚动落点/输入时机变化都要
  递增版本；旧版本配置会被 `WindowGuard` 以 `calibration_version_mismatch` 拒绝。
- 只支持当前验证过的窗口化 1920×1080；独占全屏、其它分辨率、系统缩放后的
  客户区、负屏幕坐标副屏均拒绝（负原点由后端直接报窗口不可用，不裁成 0）。
- 当前账户/游戏以管理员权限运行时，输入进程也必须是同级权限；普通权限下
  `SetCursorPos` 被 Windows 拒绝会返回 `InputDriverError(dispatched=False)`，不会
  “假装点击”。
- 所有坐标目标集中维护在 `layout.py`；流程代码里不散落坐标。主要目标：

| 目标 | 设计坐标 | 说明 |
|---|---:|---|
| 主页仪器组卡片 | `(1400,900)` | 未装备/已装备两种状态均在卡片内 |
| 选择会场 / 开始匹配 / 主页关闭 | `(1764,688)` / `(1660,994)` / `(1818,65)` | |
| 二级确认 / 取消 | `(1158,711)` / `(760,711)` | 补全、购买、开始匹配共用 |
| 仪器组底部按钮 | `(733,965)` | 使用 / 购买并使用 / 一键补全共用 |
| 回合「仪器」/「举报」/ ESC | `(403,1006)` / `(1345,94)` / `(46,62)` | |
| 局内仪器列表底部箭头 / 使用 | `(682,899)` / `(390,965)` | 第 6 行需先点箭头滚到底 |
| 出价 / 清空 / 确认出价 / 关闭 X | `(1741,1006)` / `(977,963)` / `(1320,958)` / `(1504,550)` | |
| 结算「跳过动画」/「退出(Ns)」 | `(1450,1001)` / `(1745,1002)` | |
| 网格上箭头 / 中轨道点 / 下箭头 | `(1888,218)` / `(1888,505)` / `(1888,768)` | 不用滚轮；详见 §6 |
| 地图「都市闲趣」/「即刻落槌」卡片 | `(110,1005)` / `(500,760)` | 从大世界主画面 M 打开地图 |

## 3. 窗口、焦点、DPI 守卫（`WindowGuard`）

发送任何原语前都会调用 `WindowGuard.check()`；`ok=False` 时本次动作直接返回
`NOT_SENT`，驱动一次也不会被调用。检查项：

1. 标定版本与当前 `CALIBRATION_VERSION` 一致；
2. 进程具备 DPI 感知（首选 Per-Monitor V2；失败按 Windows 条件回退旧 API）；
3. 绑定进程的 HWND 存在、仍为可见的 `HTGame.exe` 顶层窗口（进程名不可读时才退回标题含“异环”）；
4. 窗口身份 `(HWND, PID)` 与绑定时一致；变化不会自动重绑，须显式 `bind_window()`；
5. 窗口未最小化、未隐藏、`GetForegroundWindow()==绑定HWND`；
6. 重新读取 `GetClientRect` + `ClientToScreen`，客户区尺寸必须等于标定值；原点
   不得为负、且客户区必须完整落在主屏内（`GetSystemMetrics` 检查，部分离屏拒绝）。

守卫**不激活窗口、不移动/恢复窗口、不发送输入**。自动绑定只发生在尚未绑定时
（优先前台且未最小化候选）；若绑定后游戏重启换了 HWND，返回 NOT_SENT，P7 需
在运行生命周期中重新 `hand.bind_window()`。`GuardCheck` 给出结构化 `GuardBlocker`
（`window_not_found` / `window_identity_changed` / `window_not_foreground` /
`window_minimized` / `client_size_mismatch` / `calibration_version_mismatch` /
`dpi_awareness_unavailable` / `window_query_failed` / `window_hidden`）。

每次点击/滚轮/按键前都重新检查；多步动作中前一步已发出后失焦，后续步骤不会再
发送，整条动作只能是 `UNCERTAIN`。**长滚轮按 ≤5 格一批发送**（约 125ms/批），
每批前重新过守卫：80 格菜单滚动中途失焦，不会把剩余 75 格继续发给新前台窗口。
单次 OS 调用与紧邻的守卫检查之间仍有极小 TOCTOU 窗口，未持有窗口线程/输入桌面
锁；这是已披露的残余风险（当前只在单线程使用）。

## 4. 输入原语与回执语义（`input.py`）

`Win32InputDriver`：`SetCursorPos` + `mouse_event` 的左右键、滚轮，`keybd_event`
按键；`GuardedInput` 负责守卫、坐标换算和异常归类：

- `NOT_SENT`：明确未发送任何输入（守卫拒绝、参数不合法、`SetCursorPos` 失败、
  驱动明确报告 `dispatched=False`）。
- `SENT`：本动作计划的所有原语都已发出；**不表示游戏接受或生效**。
- `UNCERTAIN`：部分输入已发出后失败、驱动抛异常但可能已发出、或结果无法判断。
- `InputReceipt.sent_at` 为首次发送的单调时钟读数；`NOT_SENT` 固定为 0；
  `round_no` 来自自动化 `attempt_id` 的 `-rN-aXXXX-` 约定（由中枢生成），或在
  独立使用时由 `set_round_context()` 提供；`target` 是语义对象/金额/仪器 ID。
- 滚轮在驱动内按批调用；若首格调用即抛异常也按“可能已发出”返回 `UNCERTAIN`，
  不会误报 `NOT_SENT`。动作内固定等待抛异常时，若此前已发出输入则聚合成
  `UNCERTAIN` 回执（不会丢回执或抛丢多步动作）。

`ActionRun` 把一条固定动作内的多个原语聚合为**一个** `InputReceipt`：

- 首步 `NOT_SENT` → 整条 `NOT_SENT`，后续步骤不执行；
- 已有至少一次输入发出后任一后续步骤失败/不确定 → 整条 `UNCERTAIN`，不谎报未发送；
- 已达到的输入不会重放；手没有任何自动重试循环。

驱动异常一律不吞：守卫查询异常返回 `NOT_SENT`（`window_query_failed`）；驱动未知
异常按 `UNCERTAIN` 处理，交还中枢。

## 5. 固定动作（`GameHand`）

构造函数：`GameHand(calibration=DEFAULT_CALIBRATION, guard=None, driver=None,
clock=None, instrument_group=None, initial_round=0)`。P7 应按 `RunConfig` 设置
`instrument_group`（或由 `select_instrument_group` 成功后自动更新）；否则
`use_instrument` / `refill_instruments` 会以 NOT_SENT 拒绝——它们不靠读屏猜当前组。
`bind_window(handle=None)` 为只读绑定；`set_round_context(n)` 用于不遵循自动
`attempt_id` 格式的直接调用。

| 方法 | 主要步骤 | 重要口径 |
|---|---|---|
| `open_auction_home` | `M` → 地图左下「都市闲趣」 → 菜单滚到底 → 「即刻落槌」 | **仅从大世界主画面（地图未打开）**；菜单用滚轮，网格不用 |
| `select_venue` | 「选择会场」→ 对应场按钮 | 选择后自动回主页，无二级确认 |
| `select_instrument_group` | 仪器卡片→弹层→定位目标组（初级泛用 +80 到顶；高级泛用 -80 再 +5；其余 -80 到底）→点组行→底部按钮→统一点确认 | 保留的完整盲操作兼容入口；实时准备改用下方分步动作，由眼睛逐段核对 |
| `refill_instruments` | 仪器卡片→当前组置顶弹层→「一键补全」→「确认」 | 前置条件：眼睛已确认当前组有已使用仪器；手不判断缺少 |
| `start_game` | 「开始匹配」→扣入场费「确认」 | 不等待匹配/加载；实际匹配实机约 15–30s |
| `use_instrument` | 「仪器」→ 当前组对应行→「使用」；第 6 行先点列表底部箭头 | 行的顺序=组枚举顺序；行的所有仪器只点一次，无自动重试 |
| `scroll_grid` | 顶/中/底三页定点（见 §6） | **不在 P2 `HandPort` 里**，P4 新增；P7 需接入采样编排 |
| `clear_bid_amount` | 首次：后面「出价」→「清空」；重试：只「清空」 | 面板状态仅用于避免在遮罩下重复点「出价」；效果仍由眼睛确认 |
| `enter_bid_amount` | 按数字键中心逐位点击 | 要求面板已处于“整条 clear SENT”确认的打开状态；正整数；最多当前标定 9 位；`target=str(amount)` |
| `submit_bid` | 点一次「确认出价」 | 要求面板已打开且本回合已成功输入正数金额（不接受只 clear 后盲提交）；发出后同回合锁死，不再提交/清空/输入 |
| `open_report` / `close_report` | 回合顶部「举报」/ 举报页右上 X | 3 行对手页实机验证 |
| `open_exit_confirm` / `confirm_exit` | 左上 ESC 图标 → 确认框「确认」 | 确认只一次；退出后不回落出价；实机确认框→回主页 |
| `leave_settlement` | 「跳过动画」→「退出(Ns)」 | 最终态下跳过已置灰，点击无副作用；之后进入加载，手不等待 |

说明：

- **出价面板状态**：`enter_bid_amount`/`submit_bid` 在面板状态不匹配时直接 NOT_SENT，
  不会盲点；**只有 `clear_bid_amount` 整条（打开+清空）`SENT` 才把面板记为已打开**：
  首击 `UNCERTAIN`、或打开后清空失败，均回到“未知/未打开”，后续 enter/submit
  继续被拒；`clear_bid_amount` 在已确认打开后重试只点清空，不再点遮罩后面的
  「出价」。若面板被外部关闭/切换，需由新的显式动作或重启运行恢复，手不会猜测。
- **同回合一次性锁**：`submit_bid` 在 `SENT`/`UNCERTAIN` 后把本回合记入已提交集合，
  之后同回合的 clear/enter/submit 一律 NOT_SENT；`confirm_exit` 发出成功后同回合
  再次 open/confirm 退出也被拒。`start_game` 已发出（SENT/UNCERTAIN）即按新一局
  清空这些锁。跨实例/
  进程重启仍依赖中枢的持久化账本，不能把手的实例内锁当作跨进程保证。
- **统一确认点击**：`select_instrument_group` 对所有组都会在底部按钮后点一次
  `DIALOG_CONFIRM` 位置；拥有次数时无弹窗，该点位于主页空白区（实机验证无副
  作用）；购买/补全有二级确认时用于确认。**购买路径未实际扣款下单验证**（用户
  已确认购买同样有二级确认，且布局与已验证的补全确认框一致）。
- **P7 实时编制的分步动作**（2026-12-20 合入，见 §10）：
  `scroll_instrument_group_list`（左侧组列表 ±1..80 格，点 (250,650)）→
  `select_instrument_group_row`（只点已核对组行，仅预览）→
  `activate_instrument_group(group, needs_purchase=...)`（点底部；**只在
  needs_purchase=True 时点确认**）；以及 `refill_instruments_in_open_panel`
  （面板已开时只点「一键补全→确认」）。它们不单独重试，实际页面状态由
  `app/live_setup.py` 的稳定抓屏/小区域 OCR 确认。
- **输入时机**为实机测得的固定短等待（约 0.4–1.7s），手不轮询页面；页面动画较慢
  时由中枢重观察，不应让手自动重试不可撤销动作。

## 6. 网格三页：直接点滚动条，成功覆盖 0 / 8 / 15 行

用户明确要求**不要用滚轮**（滑动格数受动画/丢格影响）。回合网格右侧滚动条实机
几何：轨道上箭头 `y=215..222`，下箭头 `y=764..771`，滑块高 `222`，滑块顶可从
`226` 移到 `542`（范围 316px）。点击轨道会把**滑块中心**对齐到点击 y。三页
采用达芙计算器已验证的覆盖：顶页 1–10 行、中页 9–18 行、底页 16–25 行
（相邻分别重叠 2 / 3 行；0 / 8 / 15 行偏移）：

| `GridScrollTarget` | 操作 | 实机滑块顶 | 对应行偏移 |
|---|---|---:|---:|
| `TOP` | 点顶部箭头 `(1888,218)` | 226 | 0（1–10 行） |
| `MIDDLE` | 先顶部箭头，再点轨道中点 `(1888,505)` | 395 | ≈8（9–18 行） |
| `BOTTOM` | 点底部箭头 `(1888,768)` | 542 | 15（16–25 行） |

P3 夹具的“网格-中”是 10 行偏移，本实现中页取 8 行（参考达芙计算器）；`merge_grid_pages`
接受任意偏移并通过重叠对齐与覆盖校验，不依赖中页必须为 10。**网格采样不使用滚轮**；
滚轮原语仅用于列表/菜单滚动（`open_auction_home`、仪器组列表、都市闲趣菜单），
其格数已在实机验证；列表滚动仍属半确定性输入，下一帧由眼睛确认。

## 7. 实机单步验证（2026-12-20，人工监督、管理器权限测试桥）

全程游戏窗口在前台，单步动作之间可中止；没有发生输入重试。证据在 `data/p4_bridge/`
（运行期证据，不入库）：

- **无仪器组主页**：真实画面（`tests/fixtures/p4_extra/拍卖主界面-无仪器组.png`）
  经 P4 读出 `AUCTION_HOME / 海贝场 / 小吱 / group=None / absent_confirmed=True /
  资产 221,846,547 / issues=()`。
- **补全**：`refill_instruments` 在部分使用的“高级泛用仪器组”上打开置顶弹层
  → 一键补全 → 确认 → 回主页，动作回执 SENT、主页读屏正常且资产发生变化。
  该次**没有**紧接着调用 `read_setup`/`read_instrument_panel_hud` 核对弹层是否
  全部补满（不把资产变化当作“已补满”的独立证据）；随后继续切组/开局未报错。
- **选场地**：`select_venue(真珠场)` 后主页读回 `当前：真珠场`，无错误。
- **选仪器组**：`select_instrument_group(高级泛用→高级品鉴)` 后主页读回
  `高级品鉴仪器组`；再次由生产手切回 `高级泛用仪器组` 后开新局。
- **网格三页**：生产 `scroll_grid` 的 TOP / MIDDLE / BOTTOM 三张 1920×1080 截图中
  滑块顶分别实测 226 / 395 / 542，即 0 / 8.0 / 15.0 行；覆盖 0/8/15。
- **用仪器**：
  - **生产 `use_instrument` 实机成功**：高级泛用 R1 `大型尺寸仪器`（第 2 行，非默认）
    → 中央日志出现“大型尺寸仪器”；高级泛用 R1 `二格均价仪器`（第 6 行，先点列表底部
    箭头）→ 日志出现 **“二格均价仪器”**（实机 UI 用中文“二”，UI→枚举映射同时
    兼容“2格” OCR 变体）；
  - **同一 GuardedInput 手工坐标探针**：高级品鉴 R1 第 6 行“特殊品鉴仪器”与更早
    的大型品鉴（第 1 行）用逐步点击验证，未走生产 `use_instrument` 方法；其余行
    与组的映射由布局表 + 离线序列测试覆盖。
- **出价**：`clear_bid_amount` → `enter_bid_amount(123456)` → 面板精确显示
  `123,456`（绿色缩写 `123.46K` 只是辅助）；`submit_bid` 后底部「出价」变为
  `123.46K`、无第二层确认；未再调用提交；该局随后进入结算（超时/其他玩家流程）。
- **退出**：生产手 `open_exit_confirm → confirm_exit` 从回合页打开“确认退出”并
  回到拍卖主页；`report` 开关与退出确认坐标在更早的实机单步中同样核对。
- **结算离开**：生产手 `leave_settlement` 从结算页（先跳过动画）→ 退出 → 约 20s
  加载后回到 `AUCTION_HOME`（截图/读屏均确认）。
- **从大世界进入主页**：较早的实机单步按 `M → 都市闲趣 → 滚到底 → 即刻落槌`
  成功；P4 生产 `open_auction_home` 使用同一坐标序列（见 `layout.py`），并且
  M 键与各点击/滚动坐标已由测试桥分步验证；**没有单独实机调用生产
  `open_auction_home` 跑完整段**。**未在一次运行里把所有动作串联成自动整局**。

## 8. 验收边界与 P7 待接线（必须明说）

1. **真实 `EyePort`/`HandPort` 还没有装配**：P4 交付的是 `GameHand`、感知读出和
   适配器辅助函数；`automation` 的引擎测试仍用假眼睛/假手。`GameHand` 本身不
   读屏，`perception.observe` CLI 也不驱动手。完整闭环、日志/截图关联与运行线程
   属于 P7。
2. **准备页可用仪器读取仍需 P7 编排**：P4 已提供 `read_instrument_panel_hud`（仅
   完整面板才给 `available_instrument_ids`；逐行 OCR 与徽标像素交叉核验，面板组
   需由标题+右侧行共同确认，不完整/滚动后失配 fail-closed），并让
   `setup_observation_from_read` 接受“确认未装备”(group=None, available=()) 及
   “完整面板确认全部已使用”(group=已装备, instrument_panel=完整面板, available=())；
   但 P2 `_prepare_setup` 仍先调用 `EyePort.read_setup()` 再决定 select/refill。
   真实眼睛若要获得“已装备组的可用仪器”，必须在 P7 增加“打开/关闭仪器弹层并
   读取”的编排（手现有 `select_instrument_group`/`refill_instruments` 是完整动作，
   不能仅用作无副作用观察）。在没有该接线前，不能声称真实引擎能自动判断缺件。
3. **`read_bid_amount` 已有感知/适配函数，但未接入真实 EyePort**：
   `read_bid_amount_hud` + `bid_amount_observation_from_read` 严格拒绝畸形/多候选，
   空输入=>amount=0；P7 需要用它们的返回替换假眼睛的 readback。
4. **`used_instrument_this_round`**：仍不能从局内日志可靠区分“本回合/以往回合”；
   P3 适配器已预留显式参数，P7 应从本回合 `use_instrument` 回执/计划回传，不从
   画面猜。P4 手未自动回写该字段。
5. **天黑了 R2+ 本人实际金额**：P2 `round_flow` 仍没有 `own_bidding_history` 的
   真实生产者；P4 手只负责提交金额，不修 P2 的 DARK 接线，P7 前会安全失败
   `BIDDING_FAILED`。不得把它说成可端到端运行。
6. **时间预算**：实机匹配约 15–30s（最快约 15s，多次约 22–30s）；结算退出后加载
   超过 10s（本机约 15–20s 回主页）。P2 默认 `observation_timeout_seconds=5.0`、
   `action_timeout_seconds=4.0` 只适合假 IO；P7 必须给匹配/加载独立的更长观察
   预算或优化等待，不能直接套默认值就宣称可自动整局。
7. **实机覆盖范围**：生产 `use_instrument` 实机验证第 2 行（大型尺寸）与高级泛用
   第 6 行（二格均价）；第 1 行与高级品鉴第 6 行由手工坐标探针验证；第 3–5 行由
   同一布局表/离线测试覆盖，未逐行实机点击。生产 `select_instrument_group` 实机
   验证 高级泛用↔高级品鉴；SUPER_APPRAISAL/SUPREME 的生产选组未实机跑。购买路径
   仅做布局/流程实现与用户说明核对，**未实际付款购买**。
   **同局后续回合**的局内仪器列表（已用行是否仍占原行、是否置灰/置顶/隐藏）未实机
   核对；P4 的 `use_instrument` 仍按当前组固定顺序定位未使用仪器，自动化不应选择
   已用仪器。若后续版本把已用行隐藏/重排，P7 必须在真实多回合中复核并在不能确认
   时拒绝点击（当前标定版本仅覆盖已验证的单回合使用场景）。
   `open_report/close_report` 的坐标在早期实机单步验证；生产 `GameHand` 的完整
   报告往返未再单独跑一轮（同一 `GuardedInput` 点击路径和离线测试覆盖）。
8. **全量实机回放不是自动整局**：P4 只完成人工监督下的单步/短序列验证；不声称
   长时间循环、异常恢复、停止语义已由真实游戏验证。单次实机中曾在“打开模式”
   期间因模块缓存/流程准备不足失败，但未发生重复点击或重复提交；后续重跑通过。
9. **其他限制**：单线程、不恢复鼠标位置；不处理聊天输入框抢占按键；不支持多屏
   负坐标、部分离屏窗口、全屏/非 1080p；`sleep` 固定等待是启发式；`GameHand` 的
   打开面板、一次性锁与出价状态只在同一实例内维护，跨实例/重启需重新通过眼睛
   确认页面并按安全账本处理。`enter_bid_amount` 的标定上限是 **9 位数字**；
   实机“可输入范围”等于该回合资产（示例 `0~221,854,249`），不是静态金额上限；
   P2 已把报价截断到当回合资产。若资产达到 10 位，手会安全返回 `NOT_SENT`
   （不会送错），P7/未来标定需扩展该位数上限。
10. **网格滚动条几何依赖当前 UI**：改用点击后中页为 8 行偏移（P3 夹具是 10 行），
    旧/新夹具仍可由 `merge_grid_pages` 处理；若后续 UI 改变滑块尺寸，必须重新
    标定并递增 `CALIBRATION_VERSION`。
11. **P7 需防中枢重试选组导致重复购买/消耗**：`session_flow` 在
    `select_instrument_group` 回执非 NOT_SENT 但眼睛未确认改选时，会在剩余次数内
    再次调用选组；而选组/购买不在 P2 安全账本内。手的 UNCERTAIN 意味着可能已经
    选中/购买，P7 不能把它当成“可安全重试的幂等导航”；购买路径必须有独立的
    确认/幂等保护。
12. **审查后修复的实机边界**：加入逐行徽标像素校验、组标题+行共同确认、长滚
    分批守卫、出价一次性锁等修复后，重跑了全量离线测试与真实夹具读取；**没有
    再重跑一轮完整实机单步**（游戏仍可再由人工监督复测）。这不影响已记录的
    实机正常路径证据，但像素/组分辨新逻辑的实机覆盖仅来自本轮真实截图夹具。

## 9. 测试

离线测试不依赖游戏窗口/真实鼠标；全部用假后端/假时钟/记录型驱动：

```powershell
$env:PYTHONPATH='src'
.\.venv\Scripts\python.exe -m unittest tests.test_agent_guard tests.test_agent_hand -v
```

- `tests/test_agent_guard.py`：守卫阻断（失焦、尺寸、DPI、最小化、版本、身份变化、
  窗口消失、查询异常）、结构化 blockers、两步动作中途失焦/驱动明确未发出/驱动
  不确定、窗口移动后新原点、无自动重试。
- `tests/test_agent_hand.py`：所有固定动作的精确原语序列、第 6 行预滚动、出价状态
  与重试、无效金额/未开面板拒绝、提交一次且后再调用被拒、结算/退出、网格三页
  滚动条落点、attempt_id 回合解析与显式上下文。
- 当前共 **58 项**；与 P1–P3 及 P4 感知 59 项一起，P1–P4 全量 **485 项**；
  最终计数与日志见验收汇报。

## 10. P7 追加动作与 bug1 修正（2026-12-20，实机验收进行中）

- **只读仪器组检查**（P7 眼睛用）：`open_instrument_panel`（只点开）、
  `preview_instrument_group`（滚到组行仅预览，不点底部按钮）、
  `scroll_instrument_panel`（±1..80 格）、`close_instrument_panel`、
  `skip_settlement_animation`（只跳一次结算动画，不退出）。新增
  `ROUND_INSTRUMENT_LIST_SCROLL_TOP=(682,223)`。
- **用仪器前列表归零**（game3 后修正）：局内仪器列表可能记住上次滚动位置
  （P4 曾为第 6 行滚到底），固定第 2 行坐标会命中滚动后的第 3 行（大型尺寸
  被误选为大型鉴定）。`use_instrument` 选前 5 行前先点顶部箭头归零，再点行；
  第 6 行仍点底部箭头。屏幕实际使用的仪器另由 `perception.round_instrument_cards`
  核对（`GameEye.read_round` 登记与屏幕卡片不一致即 fail-closed）。
- **bug1 开局仪器确认**：`open_instrument_panel` 只打开不选择；中枢根据
  “一键补全”决定先 `refill_instruments`（允许补全主页当前旧组）再
  `select_instrument_group`；`refill_instruments` 不再要求缺失仪器属于配置
  目标组（实际组由眼睛/中枢确认），仍只做一次“一键补全→确认”。
- `use_instrument` 仍不自动重试；P4 的“同局后续回合已用行是否重排”边界仍
  由 P7 实机多回合核对。
- **最新 6 组/20 仪器导航（2026-12-20 18:xx 合入）**：`instrument_group_navigation`
  是唯一滚动+行点表：`GENERAL_BASIC` 滚到顶 +80 点 (200,300)；`GENERAL_ADVANCED`
  滚到底 -80 再上滚 +5 点 (200,300)；`APPRAISAL_ADVANCED`/`SUPER_APPRAISAL`/
  `SUPER_VALUATION`/`SUPREME` 滚到底 -80 后分别点 (200,300)/(200,440)/
  (200,636)/(200,790)。`select_instrument_group` 与 `preview_instrument_group`
  已改用该表；旧 `group_scroll_plan` 仅保留兼容。局内点选行继续严格按
  `InstrumentGroup.instruments` 的 JSON 顺序；高级泛用/高级品鉴第 6 行先滚到底，
  前 5 行先点顶部箭头归零。最新合入尚未实机复测点击落点。
