# 手（`agent`）——P4 窗口守卫、输入原语与固定页面操作

> 状态：**P4 已完成并验收；P7 已追加实机所需的只读/辅助动作与 bug1 修正
> （2026-12-20，实机验收进行中）**。2026-12-21 按设计评审将出价/退出动作简化为
> **无状态固定动作**（手不维护面板/回合/一次性锁，前置条件与重试由中枢+眼睛+
> 持久化账本负责；见 §5）。2026-12-21 同时删除旧准备路径遗留的
> `select_instrument_group`/`refill_instruments`/`preview_instrument_group`/
> `scroll_instrument_panel` 及对应旧测试；§7 中这些动作名仅作历史记录。标定版本
> `2026-12-20.p7.1`（见 `layout.py`），
> 针对当前游戏版本、**1920×1080 窗口化客户区**。P7 追加内容见 §10 与
> [P7 实现报告](../../../docs/P7实现报告.md)。
>
> 相关文档：[感知层](../perception/README.md)、[适配器](../adapter/README.md)、
> [神经中枢](../automation/README.md)、[代码规范](../../../docs/代码规范.md)、
> [P4 计划](../../../docs/系统实施计划评审稿.md)、
> [P4 实现报告](../../../docs/P4实现报告.md)。

## 1. 边界与目录

手只做三件事：**输入原语、窗口/焦点守卫、固定页面动作**。它不读屏、不判断游戏
效果、不等待页面变化、不决定重试，也不维护页面/回合/出价面板状态；前置条件与
成功与否由中枢根据眼睛观测与动作账本判断。本包含：

| 文件 | 职责 |
|---|---|
| `layout.py` | 标定版本、1920×1080 设计坐标、全部语义目标、滚动落点与输入参数上限 |
| `window.py` | 窗口/焦点/DPI/客户区守卫；Win32 只读后端；设计坐标→屏幕坐标换算 |
| `input.py` | 鼠标/滚轮/按键驱动、`GuardedInput` 原语、`ActionRun` 多步回执聚合 |
| `hand.py` | `GameHand`：实现 `automation.ports.HandPort` 的 12 个固定动作 + 网格/仪器分步动作 |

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
| 局内仪器列表顶部/底部箭头 / 使用 | `(681,246)` / `(682,899)` / `(390,965)` | 仅 6 件组有滚动条；3/5 件组无滚动条，绝不点这一列（会关闭弹窗） |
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
  `round_no` 来自自动化 `attempt_id` 的 `-rN-aXXXX-` 约定（由中枢生成）；
  不符合该格式时记为 0（局外/未知），手不维护隐式回合上下文；`target` 是语义
  对象/金额/仪器 ID。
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
clock=None, instrument_group=None)`。P7 按 `RunConfig` 在构造时设置
`instrument_group`；`activate_instrument_group` 在回执 `SENT` 后更新它，供
`use_instrument` 按组定位局内仪器行。未配置当前组或仪器不属于当前组时
`use_instrument` 以 NOT_SENT 拒绝——手不靠读屏猜当前组。
`bind_window(handle=None)` 为只读绑定。`GameHand` 不接收或记忆回合上下文；
回执 `round_no` 由 `attempt_id` 的 `-rN-aXXXX-` 格式解析，解析不到记 0。

| 方法 | 主要步骤 | 重要口径 |
|---|---|---|
| `open_auction_home` | `M` → 地图左下「都市闲趣」 → 菜单滚到底 → 「即刻落槌」 | **仅从大世界主画面（地图未打开）**；菜单用滚轮，网格不用 |
| `select_venue` | 「选择会场」→ 对应场按钮 | 选择后自动回主页，无二级确认 |
| `open_instrument_panel` | 主页点仪器卡片打开弹层 | 只打开；是否可用/补全由 `LiveSetupController` 核对 |
| `scroll_instrument_group_list` | 左侧组列表滚动 ±1..80 格，落点 `(250,650)` | 实时准备分步导航；只动左侧列表 |
| `select_instrument_group_row` | 预览已定位的组行 | 只点已核对目标行；不点底部按钮/不确认 |
| `activate_instrument_group` | 点底部「使用/购买并使用」；仅 `needs_purchase=True` 点确认 | `needs_purchase` 由眼睛读到文案决定；SENT 后更新 `_instrument_group` |
| `refill_instruments_in_open_panel` | 面板已开且底部是「一键补全」时→补全→确认 | 不再点卡片；调用方先确认按钮存在 |
| `close_instrument_panel` | 点弹层右上角关闭 | 只读核对/失败清理用 |
| `start_game` | 「开始匹配」→扣入场费「确认」 | 不等待匹配/加载；实际匹配实机约 15–30s |
| `use_instrument` | 「仪器」→ 当前组**剩余未用列表**对应行→「使用」；已用仪器会从列表消失，按 `used_instruments` 扣减后重算行号；剩余 6 行且点第 6 行先点底部箭头、剩余 6 行点前 5 行先点顶部箭头；剩余≤5 行时直接点行 | 剩余行顺序=组枚举顺序去掉已用仪器；无滚动条的组/剩余≤5 行绝不点滚动条列，否则会关闭弹窗；无自动重试 |
| `scroll_grid` | 顶/中/底三页定点（见 §6） | **不在 P2 `HandPort` 里**，P4 新增；P7 需接入采样编排 |
| `flush_grid_scrollbar` | 快速点条轨中部 `(1888,505)` → 下箭头 `(1888,768)` → 上箭头 `(1888,218)` | 网格三连采样前的预滚，约 0.93s 内完成；只消掉首见藏品过场动画，不抓图、不判定 |
| `clear_bid_amount` | `open_panel=True`：后面「出价」→「清空」；`open_panel=False`：只「清空」 | 是否先打开输入层由中枢通过显式参数传入；手不记忆面板状态，效果由眼睛确认 |
| `enter_bid_amount` | 按数字键中心逐位点击 | 正整数；最多当前标定 9 位；`target=str(amount)`；不检查面板状态，前置条件由中枢/眼睛保证 |
| `submit_bid` | 点一次「确认出价」 | `amount` 仅作回执 target；不检查面板/金额/重复状态，只调用一次由中枢流程与持久化账本保证 |
| `open_report` / `close_report` | 回合顶部「举报」/ 举报页右上 X | 3 行对手页实机验证 |
| `open_exit_confirm` / `confirm_exit` | 左上 ESC 图标 → 确认框「确认」 | 无状态固定动作；确认只一次由中枢流程/账本保证；退出后不回落出价；实机确认框→回主页 |
| `leave_settlement` | 「跳过动画」→「退出(Ns)」 | 最终态下跳过已置灰，点击无副作用；之后进入加载，手不等待 |

说明：

- **出价无隐式状态**：`clear_bid_amount(..., open_panel=...)` 由中枢按尝试次数
  显式传入是否先点「出价」：首次 `open_panel=True`（出价→清空），金额回读不一致
  重试时 `open_panel=False`（只清空，避免在遮罩下重复点「出价」）。`enter_bid_amount`
  与 `submit_bid` 不再因面板状态、已输入金额或“本回合已提交”而拒绝；金额核对、
  重试与否、不可撤销动作只调用一次，由中枢 `bid_flow`/`exit_flow`、持久化
  `ActionLedger` 与眼睛回读负责。
- **退出无隐式状态**：`open_exit_confirm`/`confirm_exit` 只做固定点击，不维护
  “本回合已确认退出”集合；重复保护由中枢 `exit_flow`（确认框确认、`CONFIRM_EXIT`
  先落账本再只调用一次、失败不重试）负责。
- **确认点击已按需要分支**：实时准备只在 `activate_instrument_group(needs_purchase=True)`
  时点 `DIALOG_CONFIRM`；旧的完整盲操作入口 `select_instrument_group` 及其无条件
  确认点击已于 2026-12-21 删除。**购买路径未实际扣款下单验证**（用户已确认购买
  同样有二级确认，且布局与已验证的补全确认框一致）。
- **P7 实时编制的分步动作**（2026-12-20 合入，见 §10）：
  `scroll_instrument_group_list`（左侧组列表 ±1..80 格，点 (250,650)）→
  `select_instrument_group_row`（只点已核对组行，仅预览）→
  `activate_instrument_group(group, needs_purchase=...)`（点底部；**只在
  needs_purchase=True 时点确认**）；以及 `refill_instruments_in_open_panel`
  （面板已开时只点「一键补全→确认」）。它们不单独重试，实际页面状态由
  `app/live_setup.py` 的稳定抓屏/小区域 OCR 确认。
- **输入时机**为实机测得的固定短等待（约 0.4–1.7s），手不轮询页面；页面动画较慢
  时由中枢重观察，不应让手自动重试不可撤销动作。

## 6. 网格三页：预滚消动画 → 顶/中/底采样 → 顶部收尾，落点 0 / 8 / 15 行（合并用固定切片）

用户明确要求**不要用滚轮**（滑动格数受动画/丢格影响）。回合网格右侧滚动条实机
几何：轨道上箭头 `y=215..222`，下箭头 `y=764..771`，滑块高 `222`，滑块顶可从
`226` 移到 `542`（范围 316px）。点击轨道会把**滑块中心**对齐到点击 y。三页
采样落点仍是达芙计算器已验证的 0 / 8 / 15 行偏移：三页完整 10 行视口约显示
顶页 R1–10、中页 R9–18、底页 R16–25（相邻分别重叠 2 / 3 行）；**自 2026-12-20
23:xx 简化起，合并不再利用这些重叠做自动对齐**，而是固定只取顶 R1–R8、中 R9–R18、
底 R19–R25 无重叠直拼 566×1409：

| `GridScrollTarget` | 操作 | 实机滑块顶 | 对应行偏移 |
|---|---|---:|---:|
| `TOP` | 点顶部箭头 `(1888,218)` | 226 | 0（1–10 行） |
| `MIDDLE` | 先顶部箭头，再点轨道中点 `(1888,505)` | 395 | ≈8（9–18 行） |
| `BOTTOM` | 点底部箭头 `(1888,768)` | 542 | 15（16–25 行） |

P3 夹具的“网格-中”是 10 行偏移，本实现中页取 8 行（参考达芙计算器）。旧
`merge_grid_pages` 曾接受任意偏移并通过重叠对齐与覆盖校验，该能力已在 23:xx 删除；
现行只按固定切片取行，**不再计算中页偏移**。旧 10 行偏移中间页已重排为
`tests/fixtures/p7_extra/固定切片-回合-中.png` / `固定切片-结算-中.png`（固定 R9–R18）。
**网格采样不使用滚轮**；滚轮原语仅用于列表/菜单滚动（`open_auction_home`、仪器组列表、
都市闲趣菜单），其格数已在实机验证；列表滚动仍属半确定性输入，下一帧由眼睛确认。

**2026-12-20 用户口径的采样顺序**（`GameEye._sample_grid_pages`）：

1. `flush_grid_scrollbar`：中→底→顶快速三点（约 0.93s），先播完本局藏品第一次
   出现/揭示的过场动画；不抓图；
2. `scroll_grid(TOP)` → 抓顶页（视口 R1–10；合并只取 R1–8）→ `scroll_grid(MIDDLE)`
   → 抓中页（视口约 R9–18；合并取 R9–18）→ `scroll_grid(BOTTOM)` → 抓底页
   （视口 R16–25；合并取 R19–25）；
3. `scroll_grid(TOP)` 收尾，下一回合不把网格留在底部；
4. 抓屏稳定性只比较 `GRID_VIEW_BOX`（`(1313,212,1879,776)` = 566×564，10×10 纯网格
   区域），倒计时/情报/仪器卡等区域动画不再影响 `stable`；已揭示藏品的轮廓
   微光也不应被当成滚动：ROI 平均差 >0.75 时再做 ±3px 位移匹配，且只在差异
   集中于强边缘 2px 带内（≥90% 能量、带外 MAD ≤0.20）时按微光接受；真实
   1px 位移、换回合/白斑/全局亮度仍拒绝（§5.15）。不稳定时 `last_error` 附带
   `mean_abs_diff`/最小位移匹配/边缘带内差异能量/带外 MAD。每页仍保存完整
   1920×1080 帧（`frame_from_image` 严格 1920×1080，非该尺寸抓屏前失败）。
5. **2026-12-20 23:xx 起的现行合并**：只有固定切片 `grid.merge_grid_pages`：顶
   R1–8 / 中 R9–18 / 底 R19–25 → 566×1409；信任抓图，不因重复/空页中止；**无
   `merge_fixed_grid_pages`、无 `fixed_slices` 参数、无旧自动对齐 fallback**；纯网格
   裁切常量 `GRID_VIEW_BOX`=566×564、`GRID_STITCHED_BOX`=566×1409。2026-12-21 R1
   按用户逐像素比对修正了固定切片边界（顶页下边界 +2px、中页 -2px、底页 -1px），
   去掉 row17/18 拼接缝上的 1px 视窗暗边；详见 perception README §4.1 与 P7 报告 §5.14。

`flush_grid_scrollbar` 与收尾点击都是 `ActionKind.SCROLL_GRID`（target=`grid_flush`
/ `grid_top`），同一 `attempt_id` 的失败语义沿用 `ActionRun`：任何一步未确认发送/
异常均 fail-closed，不自动重试。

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
  - **2026-12-20 21:30 至尊组 R1 手测**：用户截图确认 5 件组没有滚动条，行卡片
    位置与 6 件组顶部完全一致，第 4 行（超级鉴定仪器）`(300,660)` 能正常粉框高亮；
    “使用”按钮 OCR 中心 `(390,964)` 与标定 `(390,965)` 一致。即行索引/屏幕落点
    无误。
  - **2026-12-20 21:38-21:39 两次实机复现**：旧 `use_instrument` 在 5 件组仍先点
    顶部箭头 `(682,223)`。逐步截图确认：点“仪器”后列表打开（首行粉框），下一步
    `(682,223)` 落在列表空白，**整个仪器窗口立即被游戏关闭**；随后第 4 行与
    “使用”点击落在普通回合页上，无仪器生效。根因即“把 6 件组的滚动归零步骤套到
    了无滚动条的 5 件组”。见 `data/debug_instrument/repro/phase1_01_after_menu_click.png`
    与 `phase1_02_after_top_arrow_click.png`。
  - **修复（21:45）**：仅 6 件组前 5 行点顶部箭头 `(681,246)`；3/5 件组不点滚动条列。
    新增离线回归：至尊第 4 行只出现 开列表→第 4 行→使用 三次点击；仅 6 件组
    `round_instrument_uses_scrollbar=True`；顶部箭头坐标断言 `(681,246)`。
  - **修复后实机验证（21:45，成功）**：`data/r1_instrument_verify.py` 以生产
    `GameHand.use_instrument`（4.5s 间隔、至尊组 R1）执行 → 回执 `sent`；倒计时
    00:41 开始、00:39 返回；使用后 `page=auction_round / overlay=none /
    cards=['超级鉴定仪器'] / countdown=36`，`data/debug_instrument/verify/result.json`
    为 `ok=true`，`05_check.png` 可见第三张“超级鉴定仪器”情报卡与露出的 6 件真身；
    用户确认“仪器成功使用”。仍未实机验证：6 件组前 5 行新顶部箭头 `(681,246)`。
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
2. **准备编排已由 `LiveSetupController` 接管**：P4 曾提供
   `read_instrument_panel_hud` 与 `setup_observation_from_read` 作为旧准备读取辅助；
   2026-12-21 起旧 `EyePort.read_setup`、`GameEye.read_setup`、
   `setup_observation_from_read` 及旧 `HandPort` 的 `select_instrument_group`/
   `refill_instruments` 已删除。现行真实准备在 `app.live_setup.LiveSetupController`
   中以 `quick_probe` 小区域 OCR + `GameHand` 的打开/滚动/预览/使用或购买/补全/
   关闭分步动作完成单面板流程；中枢要求必须注入 `setup_preparer`，无静默回退。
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
7. **实机覆盖范围**：生产 `use_instrument` 实机验证第 2 行（大型尺寸）、高级泛用
   第 6 行（二格均价）与至尊组第 4 行（超级鉴定仪器，21:45 修复后成功）；第 1 行
   与高级品鉴第 6 行由手工坐标探针验证；第 3/5 行由同一布局表/离线测试覆盖，未逐行
   实机点击。旧 `select_instrument_group`（2026-12-21 已删除）实机
   验证过高级泛用↔高级品鉴；SUPER_APPRAISAL/SUPREME 的生产选组未实机跑。购买路径
   仅做布局/流程实现与用户说明核对，**未实际付款购买**。
   **同局后续回合**的局内仪器列表已在 2026-12-21 R3 实机确认：已用仪器从列表
   消失、剩余行按原顺序前移；`use_instrument` 已按 `used_instruments` 扣减后的
   剩余列表定位（§11）。**6 件组用掉一件后剩 5 行时滚动条是否消失**尚无实机截图，
   现按“剩余 >5 行才操作滚动条”推导，需在 6 件组多回合实机中复核。
   `open_report/close_report` 的坐标在早期实机单步验证；生产 `GameHand` 的完整
   报告往返未再单独跑一轮（同一 `GuardedInput` 点击路径和离线测试覆盖）。
8. **全量实机回放不是自动整局**：P4 只完成人工监督下的单步/短序列验证；不声称
   长时间循环、异常恢复、停止语义已由真实游戏验证。单次实机中曾在“打开模式”
   期间因模块缓存/流程准备不足失败，但未发生重复点击或重复提交；后续重跑通过。
9. **其他限制**：单线程、不恢复鼠标位置；不处理聊天输入框抢占按键；不支持多屏
   负坐标、部分离屏窗口、全屏/非 1080p；`sleep` 固定等待是启发式；`GameHand`
   不维护页面/回合/出价面板状态或一次性锁，前置条件与是否重试由中枢+眼睛+持久化
   动作账本负责。`enter_bid_amount` 的标定上限是 **9 位数字**；
   实机“可输入范围”等于该回合资产（示例 `0~221,854,249`），不是静态金额上限；
   P2 已把报价截断到当回合资产。若资产达到 10 位，手会安全返回 `NOT_SENT`
   （不会送错），P7/未来标定需扩展该位数上限。
10. **网格滚动条几何依赖当前 UI**：改用点击后中页为 8 行偏移（P3 夹具是 10 行）；
    现行只按固定切片 R1–8/R9–18/R19–25 直拼，**没有旧自动对齐兜底**，旧 10 行偏移
    夹具已不再由生产路径兼容（改为固定切片中间页夹具）；若后续 UI 改变滑块尺寸/
    落点，必须重新标定并递增 `CALIBRATION_VERSION`，否则会直接错拼。
11. **实时准备不重试购买/补全/选组**：`LiveSetupController` 对 SENT/UNCERTAIN/
    NOT_SENT 均不重发，未确认即中止交人工核对；旧 `session_flow` 的
    `setup_max_attempts` 选组重试分支已于 2026-12-21 随旧准备路径删除。
12. **审查后修复的实机边界**：加入逐行徽标像素校验、组标题+行共同确认、长滚
    分批守卫等修复后，重跑了全量离线测试与真实夹具读取；**没有再重跑一轮完整
    实机单步**（游戏仍可再由人工监督复测）。这不影响已记录的实机正常路径证据，
    但像素/组分辨新逻辑的实机覆盖仅来自本轮真实截图夹具。2026-12-21 按评审已
    移除出价/退出的一次性锁与面板状态，改由中枢流程与持久化账本保证。

## 9. 测试

离线测试不依赖游戏窗口/真实鼠标；全部用假后端/假时钟/记录型驱动。2026-12-21 按
[测试规范](../../../docs/测试规范.md) 清理后仅保留与实机流程/校准问题相关的回归：

```powershell
$env:PYTHONPATH='src'
.\.venv\Scripts\python.exe -m unittest tests.test_agent_hand -v
```

- `tests/test_agent_hand.py` 保留 **19 项**：
  - `NavigationAndSetupTest`（7 项）：主页/会场/分步仪器组动作与导航表回归；
  - `InstrumentUseTest`（7 项）：R1 实机修复回归（3/5 件组不点滚动条列、仅 6 件组
    用滚动条、顶部箭头 `(681,246)`、第 6 行先滚到底、无效类型拒绝）；
  - `SettlementAndGridTest`（5 项）：网格滚动条三页落点与 `flush_grid_scrollbar`。
- 已删除：`test_agent_guard.py`、`test_agent_hand.py` 中 `ReportAndExitTest` /
  `BidFlowTest` / `RoundParsingAndStateTest` 等离线序列/内部单测；手部只读检查
  扩展与实机编排回归见 `test_p7_agent_inspection.py`、`test_p7_live_context_vision.py`。
- 清理前的历史计数（手 58 项、P1–P4 485 项）见
  [待删除测试清单](../../../docs/待删除测试清单.md)。

## 10. P7 追加动作与 bug1 修正（2026-12-20，实机验收进行中）

- **只读仪器组检查**（P7 实时准备用）：`open_instrument_panel`（只点开）、
  `close_instrument_panel`，以及分步导航/预览/使用或购买/补全动作；另保留
  `skip_settlement_animation`（只跳一次结算动画，不退出）。旧
  `preview_instrument_group`/`scroll_instrument_panel` 已删除。新增
  `ROUND_INSTRUMENT_LIST_SCROLL_TOP=(681,246)`（2026-12-20 21:45 修正；旧
  `(682,223)` 是错误标定，已废弃，详见下）。
- **用仪器前列表归零**（game3 后修正）：局内仪器列表可能记住上次滚动位置
  （P4 曾为第 6 行滚到底），固定第 2 行坐标会命中滚动后的第 3 行（大型尺寸
  被误选为大型鉴定）。**2026-12-20 21:38 实机复现更正**：只有 6 件组
  （高级泛用/高级品鉴）有滚动条；3/5 件组没有滚动条。旧代码在 5 件组（至尊）
  也先点 `(682,223)`，该点落在列表空白处，会被游戏当作“点弹层外面”直接关闭
  仪器窗口，于是后续第 4 行与“使用”点击全部落空（失败帧：菜单已关、无仪器卡）。
  修复：新增 `round_instrument_uses_scrollbar`，仅 6 件组选前 5 行时点顶部箭头；
  6 件组第 6 行仍点底部箭头；3/5 件组只做“开列表→点行→使用”，不碰滚动条列。
  屏幕实际使用的仪器另由 `perception.round_instrument_cards`
  核对（`GameEye.read_round` 登记与屏幕卡片不一致即 fail-closed）。
- **bug1 开局仪器确认**：现行由 `LiveSetupController` 单面板完成；读到
  “一键补全”时先 `refill_instruments_in_open_panel` 补全主页当前组（即使不是配置
  目标组），确认后再通过 `scroll_instrument_group_list`→`select_instrument_group_row`
  →`activate_instrument_group(needs_purchase=...)` 切到目标组；只做一次确认。
- `use_instrument` 仍不自动重试。P4 留下的“同局后续回合已用行是否重排”边界
  已于 2026-12-21 R3 实机确认并修正（已用仪器隐藏、剩余行前移，见 §11）。
- **最新 6 组/20 仪器导航（2026-12-20 18:xx 合入）**：`instrument_group_navigation`
  是唯一滚动+行点表：`GENERAL_BASIC` 滚到顶 +80 点 (200,300)；`GENERAL_ADVANCED`
  滚到底 -80 再上滚 +5 点 (200,300)；`APPRAISAL_ADVANCED`/`SUPER_APPRAISAL`/
  `SUPER_VALUATION`/`SUPREME` 滚到底 -80 后分别点 (200,300)/(200,440)/
  (200,636)/(200,790)。实时准备按该表分步滚动并核对目标行；旧
  `select_instrument_group`/`preview_instrument_group` 与 `group_scroll_plan` 已删除。
  （历史：当时）局内点选行按
   `InstrumentGroup.instruments` 的 JSON 顺序；高级泛用/高级品鉴（6 件）第 6 行先
   滚到底，前 5 行先点顶部箭头归零；至尊/超级品鉴/超级估值（5 件）与初级泛用
   （3 件）没有滚动条，**不点滚动条列**。`CALIBRATION_VERSION` 升为
   `2026-12-20.p7.3`。6 件组前 5 行顶部箭头新坐标尚未实机复测；5 件组修复路径
   已由逐步复现证据定位，并已于 21:45 实机验证成功（至尊 R1 超级鉴定仪器）。

## 11. 2026-12-21 R3 实机修正：已用仪器隐藏导致选行前移

- **实机现象**：至尊组配置 R1 超级鉴定、R2 超级品鉴、R3 超级尺寸；R1/R2 正常，
  R3 点击后实际用了“九格均价仪器”（屏幕中央卡片与情报句均确认），并导致后续
  HUD 解析失败（见 `perception/README.md`）。至尊组初始顺序为
  `至尊鉴定 / 超级品鉴 / 超级尺寸 / 超级鉴定 / 九格均价`；R1 用掉第 4 行、R2 用掉
  第 2 行后，列表里已用仪器消失，R3 实际剩余为 `至尊鉴定 / 超级尺寸 / 九格均价`。
  旧实现按 `group.instruments.index(目标)` 固定取第 3 行 `(300,528)`，因此命中
  九格均价；正确应为剩余列表第 2 行 `(300,395)`。
- **修复**：
  - `HandPort.use_instrument` / `ContextHand.use_instrument` 增加可选关键字
    `used_instruments`（默认空，兼容旧调用）；`AutomationEngine` 在发送前传入
    `frozenset(self._used_instruments)`，`ContextHand` 原样转发，`GameHand` 按
    扣减已用仪器后的剩余列表定位行。
  - `CalibrationProfile.round_instrument_point` / `round_instrument_requires_scroll`
    / `round_instrument_uses_scrollbar` 接受 `used_instruments`；剩余≤5 行时不碰
    滚动条列，剩余>5 行才按顶部/底部箭头流程。目标已使用时返回 `NOT_SENT`，不点击。
  - 标定点/坐标未改；无滚动条的 5 件组仍只做“开列表→点行→使用”三击。
- **验证**：临时 `HandRig` 用例确认 R3 场景点击 `(300,395)` 第 2 行；初始 R1 第 4 行
  仍为 `(300,660)`；已用目标直接 `NOT_SENT`；6 件组初始第 6 行仍走底部箭头，剩 5 行
  后目标第 5 行不再点滚动条。现有 `test_agent_hand` 等离线回归通过；上述映射临时
  用例按《测试规范》未加入正式测试目录。
- **待实机复核**：6 件组用掉一件后剩 5 行时滚动条是否随剩余行数消失，目前无截图
  证据，按剩余行数判断；需在 6 件组多回合实机验证。本局 5 件组修复待用户重跑复测。
