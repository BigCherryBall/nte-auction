# new_app 停顿、动作与全屏 OCR 架构排查（临时）

- 日期：2026-12-24
- 范围：`src/nte_auction/new_app/` 正式运行路径，以及它直接调用的 `navigation/`、`perception/` 纯工具层；**不包含旧 `app/`、旧 `automation/`、旧 `GameEye`/`GameHand` 路径**。
- 性质：只读排查 + 架构整改方案；**原始排查记录（2026-12-24）**，后续已完成/待办更新见第 8 节（提交 `b3ac506`）。

## 0. 结论摘要

### 0.1 合规的部分

新界面状态机的正常主路径本身是合规的：

- `PageNavigationInterpreter.wait_for()` 正常轮询只做单帧抓屏 + `PageNetworkObserver.observe_local()` 的局部 rec-only OCR（`navigation/interpreter.py:200-265`）；
- 仅当等待超时后，`_observe_timeout()` 才做一次抓屏 + `vision.read_screen()` 全图 OCR + `observe_full()`（`navigation/interpreter.py:275-397`，调用在 `334-361`）；
- `PageNavigationService._execute_one()` 严格遵守“先执行 transition.action，再等待并验证目标页面”的顺序（`navigation/service.py:529-607`）；
- 准备阶段的场地切换、打开/关闭仪器面板、补全、使用、购买，以及回合内打开仪器列表/出价层/举报/退出确认、提交出价后的纯等待边、使用仪器后的纯等待边，都已经走静态页面网络，没有在状态机外手工改 `_current_page` 或用固定延时替代页面等待（`setup.py:349-400`、`round_flow.py:564-690`、`bid_flow.py:140-163`、`bid_flow.py:439-487`）。

### 0.2 主要问题

正式运行路径存在三类问题：

1. **全屏 OCR 违规（最高优先级）**
   - `BusinessObserver` 的 `read_home()`、`read_instrument_panel()`、`read_round_hud()`、`read_settlement_hud()`、`read_report_hud()` / `read_report()` 全部调用 `_observe_full()` → `ReadOnlyInterpreter.interpret()` → `OcrReader.read_image()` 全屏 OCR（`observer.py:383-540, 678-694`）；
   - `read_bid_amount()` 在快速区域读取失败时会回退同帧全屏 OCR（`observer.py:542-593`，`559`）；
   - `diagnose.py` 的 `--full` 直接调用 `vision.read_screen()` 做全屏 OCR（`diagnose.py:113-117, 221-224`），虽不是主引擎运行路径，但按“全屏 OCR 只能在网络状态机兜底使用”的严格口径仍属违规入口。
   - `perception/quick_probe.py:3-6` 注释记录的实测：全图 RapidOCR 约 3.2~4.1 秒/帧，局部 rec-only 约 20~100 ms/区域。当前准备、回合、仪器确认、举报、结算、出价回读的高频路径都触发全屏 OCR，是当前最大的无效延迟来源。

2. **状态机外的固定停顿（外部延迟）**
   - `BusinessHand` 内部共 16 个 `run.pause(...)` 常量（`hand.py:47-62`），每次业务动作结束后先固定 sleep 再返回回执；
   - `round_flow._confirm_instrument()` 使用仪器后固定 sleep `min(3.5, action_timeout*0.25)` 秒才开始读取/采样（`round_flow.py:110, 733-738`）；
   - 这些停顿发生在状态机/轮询之前：例如“使用仪器后”的状态机纯等待边本可立即开始局部轮询，但被 `_PAUSE_INSTRUMENT_USE=0.7` 和 3.5 秒固定 sleep 拖住；“提交出价后”的纯等待边被 `_PAUSE_BID_SUBMIT=0.5` 拖住。

3. **重复动作/重复验证**
   - 结算页退出边 `settlement_leave_to_safe` 的 `ActionSpec` 又点了一次「跳过动画」，并 `_pause(1.2)` 后才点「退出」（`navigation/catalog.py:326-334, 996-1002`）；而业务流程在此之前已经按需点过一次跳过动画（`round_flow.py:1486-1532`）。这是重复动作；如果跳过动画按钮在点击后消失，第二次盲点同一位置甚至可能点到别的控件；
   - 准备阶段主页/仪器面板存在多次全屏 OCR 重复验证（最少 2 次主页 + 1 次面板，含换场/补全时最多 4 次主页 + 2 次面板）；
   - `bid_flow._prepare_bid_amounts()` 在打开出价层边已 `REACHED` 且检查了 `_current_page` 后，又调用一次 `_wait_page_once(entry_page)`（`bid_flow.py:224-228`）；动作前的 `_await_round_page()` 也有多次重复确认（属安全确认，只有局部抓帧成本，不是固定停顿）。

### 0.3 处理原则结论

- **界面跳转动作后的等待，必须由状态机封装**：动作列表执行完立即调用局部轮询 `wait_for()`；手部/流程层不应在“可跳转动作”后附加固定 sleep。
- **同页业务动作后的等待**（网格滚动、列表滚动、组卡片预览、数字键盘输入等）页面身份不变，页面状态机无法判断，必须由“局部业务就绪观察”条件轮询承接；在尚无可靠观察锚点前保留的固定停顿应显式标注为校准参数并交用户决定，不能藏在手部动作里冒充结果确认。
- **全屏 OCR 只允许**：`PageNavigationInterpreter` 等待超时后的单次全屏兜底；`new_app` 内所有业务字段读取必须改为局部 ROI rec-only 或模板/像素检查。

---

## 1. 排查口径

| 类别 | 定义 | 处理口径 |
|---|---|---|
| 状态机内部停顿 | `navigation.catalog` 静态 `ActionSpec` 中的 `PauseAction` | 形式合规；但仍要审查是否为必要动作间动画等待，是否存在重复动作 |
| 外部固定停顿 | `new_app` 手部/流程/准备控制器在动作后主动 sleep，且之后还没有“条件未满足才等待”的观察 | 违反“停顿由状态机或就绪观察封装”；应删除或改为条件轮询 |
| 条件轮询间隔 | 每次观察不满足条件后，在有超时/停止保护下 sleep 再试 | 不是固定动作延迟；保留 |
| 全屏 OCR | `ReadOnlyInterpreter.interpret()` → `OcrReader.read_image()` | 只允许状态机超时兜底；业务观察禁止 |
| 局部 OCR | `OcrReader.read_region()` / `ReadOnlyInterpreter.read_region()` rec-only | 正常业务读取允许，需严格 fail-closed |

---

## 2. 全屏 OCR 排查结果

### 2.1 调用点清单

| # | 位置 | 调用路径/频率 | 判定 |
|---|---|---|---|
| 1 | `navigation/interpreter.py:334-361` | `wait_for()` 超时后单次全屏兜底 | **合规**，这是唯一保留的全屏路径 |
| 2 | `new_app/vision.py:47,81-83` | 为解释器提供 `read_screen()` 端口；本身不主动调用 | 端口边界过宽，见整改方案“能力隔离” |
| 3 | `new_app/observer.py:383-411` `read_home()` | → `_observe_full()`；准备阶段初始/换场后/补全后/最终校验调用，最少 2 次、最多 4 次 | **违规** |
| 4 | `new_app/observer.py:437-471` `read_instrument_panel()` | → `_observe_full()`；`setup._open_panel_and_wait()` 每次打开面板调用，通常 1 次、补全分支最多 2 次 | **违规** |
| 5 | `new_app/observer.py:474-489` `read_round_hud()` | → `_observe_full()`；`_await_round_observation()` 每次重试、`_confirm_instrument()` 每次重试都调用 | **违规** |
| 6 | `new_app/observer.py:491-506` `read_settlement_hud()` | → `_observe_full()`；结算首次读取及点击跳过后再次读取，重试循环内还会再次调用 | **违规** |
| 7 | `new_app/observer.py:508-540` `read_report_hud()` / `read_report()` | → `_observe_full()`；举报检查在 20 秒 `action_timeout` 内反复轮询，每次都全屏 OCR | **违规** |
| 8 | `new_app/observer.py:542-593` `read_bid_amount()` | 快速区域失败后走 `_interpret_frame()` 全屏 OCR（`559`）；`bid_flow._verify_amount()` 轮询中可能反复触发 | **违规** |
| 9 | `new_app/diagnose.py:113-117, 221-224` | `--full` 显式调用 `vision.read_screen()` 做全屏诊断 | **严格口径违规**；不是主引擎路径，但“其他任何时候禁止使用”下应移除或明确改为离线专用工具 |
| 10 | `perception/observe.py:167-226` `observe_live()` | 双帧稳定门 + `time.sleep(0.15)`；new_app 运行期未导入该入口（只导入 `FrameObservation`/`merge_observed_grid`） | 不在 new_app 运行路径，不计入本次违规 |

### 2.2 业务层为什么当前绕不开全屏 OCR

`BusinessObserver` 直接持有 `ReadOnlyInterpreter`（`observer.py:334`），各读取方法用 `ScreenRead` 作为输入/返回值：

- `round_observation_from_read(read: ScreenRead, grid, ...)`、`settlement_observation_from_read(settlement_read: ScreenRead, ...)`、`report_observation_from_read(report_read: ScreenRead, round_read: ScreenRead)` 都要求 `ScreenRead` 携带全屏 tokens（`adapter/perception.py:132-170, 325-343, 404-424, 504-506`）；
- `round_flow._last_round_read` 保存的是整份 `ScreenRead`，举报映射依赖它（`round_flow.py:257, 443-448, 955-957`）；
- 页面身份（是否 `AUCTION_HOME`/`AUCTION_ROUND`/`AUCTION_SETTLEMENT`/`REPORT`）又被 `ScreenRead.page` 重复判断，违背“页面身份由 navigation 页面状态机负责、业务层只读业务字段”的分工。

这是需要从接口层面拆开的根因：**把页面身份/跳转判断留给 navigation；把业务字段读取改成局部观察 DTO；adapter 改为接收结构化 HUD/业务观测，而不是强制接收带 tokens 的 `ScreenRead`。**

---

## 3. 分场景排查

### 3.1 主界面准备：场地、仪器、角色、资产校验

#### 3.1.1 时间线

| 阶段 | 代码 | 停顿/读取 | 判断 |
|---|---|---|---|
| 初始主页读取 | `setup.py:178,269-270` → `observer.read_home()` | 1 次全屏 OCR + `quick_home_texts()` 局部读取 | 全屏 OCR 违规；角色/资产/场地都从这里得到 |
| 场地切换（如需要） | `setup.py:194-196,370-372` → `home_to_venue_select`、`venue_select_to_home_*` | 静态边动作 + 局部状态机等待；无额外固定停顿 | 合规 |
| 换场后复读主页 | `setup.py:196` → `_read_home_state()` | 再 1 次全屏 OCR | 全屏 OCR 违规 |
| 打开仪器面板 | `setup.py:374-376` → `home_to_instrument_panel` + `read_instrument_panel()` | 静态边局部等待 + 1 次全屏 OCR；实际只用 `panel.action_kind` | 全屏 OCR 违规且冗余：`read_panel_quick()` 已有标题/按钮/预览局部读取 |
| 仪器组列表滚动 | `setup.py:403-415` → `hand.scroll_instrument_group_list()` + `_wait_target_label/_wait_bottom_reached` | 手部 `_PAUSE_GROUP_SCROLL=0.35`（外部固定）；之后每轮 `_POLL_SLEEP_SECONDS=0.12` 条件轮询局部文字 | 0.35 秒是动作后无条件等待；后续已有目标文字条件轮询；0.12 是条件不满足后的轮询，保留 |
| 组卡片预览 | `setup.py:417-438` → `hand.preview_instrument_group()` + `_wait_target_preview()` | 手部 `_PAUSE_GROUP_PREVIEW=0.4`（外部固定）；之后每轮 0.12 秒轮询 `read_panel_quick()`（局部） | 0.4 秒可能被现有预览行/按钮条件覆盖；需实机确认按钮刷新是否滞后 |
| 补全/使用/购买后 | `setup.py:388-400` → 对应静态边 | 状态机动作 + 局部等待，无额外固定停顿 | 合规 |
| 补全后复读 | `setup.py:226-227` → `_read_home_state()` + `_open_panel_and_wait()` | 再 2 次全屏 OCR | 全屏 OCR 违规 |
| 最终校验 | `setup.py:326-347` → `_verify_final_home()` | 最后 1 次全屏 OCR | 全屏 OCR 违规；可用局部字段读取快速完成 |

#### 3.1.2 数量与影响

- 正常路径（无需换场/补全）：`read_home()` 2 次（初始 + 最终）+ `read_instrument_panel()` 1 次 = **3 次全屏 OCR**；
- 换场 + 补全分支：`read_home()` 4 次 + `read_instrument_panel()` 2 次 = **6 次全屏 OCR**；
- 每次全屏 OCR 若按 `quick_probe.py:3-6` 注释的 3.2~4.1 秒估计，仅准备阶段就可能占用约 10~25 秒；若期间还有轮询重试则更多；
- 角色/资产校验本身没有独立固定停顿，延迟来自全屏 OCR 及其重复读取；`session_flow._prepare_setup()` 对 `SetupObservation` 的再次校验（`session_flow.py:248-278`）不额外抓图/OCR，属于纯逻辑重复，成本可忽略但可后续合并；
- 场地/面板/补全/使用/购买跳转均未发现外部固定延迟，符合“跳转动作后由状态机局部等待”的设计。

### 3.2 局内每回合使用仪器后到开始采样

#### 3.2.1 时间线

| 步骤 | 代码 | 固定停顿/等待 | 判断 |
|---|---|---|---|
| 确认当前回合页 | `round_flow.py:527-532` | 局部状态机等待 | 合规（`_run_round` 已有一次确认，此处属动作前安全复核，仅多一次局部抓帧） |
| 打开仪器列表 | `round_flow.py:563-580` → `round_N_to_instrument_list` | 静态边点击 + 局部等待 | 合规 |
| 手部选择并使用 | `hand.py:306-327` | 可选滚动条点击后 `_PAUSE_INSTRUMENT_SCROLL_BOTTOM=0.7` 或 `_PAUSE_INSTRUMENT_SCROLL_TOP=0.45`；行点击后 `_PAUSE_INSTRUMENT_ROW=0.4`；使用按钮后 `_PAUSE_INSTRUMENT_USE=0.7` | **外部固定停顿**；滚动/行点击可能受同页列表动画影响，属待定项；**使用按钮后的 0.7 秒明显冗余**，因为紧接着的状态机纯等待边会立即局部轮询 |
| 使用后返回当前回合 | `round_flow.py:676-716` → `round_N_instrument_list_use_result` | `action=None` 纯等待边，局部轮询直到列表自动关闭、回到当前回合 | 合规；但由于手部先 sleep 0.7 秒，实际等待起点被推迟 |
| 仪器效果确认 | `round_flow.py:726-804` → `_confirm_instrument()` | 固定 `sleep(min(3.5, action_timeout*0.25))`（默认 3.5 秒）后才开始读取 | **最大外部固定延迟**；且当前“确认”只是读取到 `_round_observation_ready` + 网格快照，并未真正观察某个“仪器已生效”字段（`used_instrument_this_round` 是调用方透传，见 `adapter/perception.py:148-150, 260`） |
| 回合 HUD 读取/重试 | `round_flow.py:742` → `observer.read_round_hud()` | 每次重试全屏 OCR；失败后 `_sleep_poll()`=0.2 秒（条件轮询） | 全屏 OCR 违规；轮询 sleep 本身合规 |
| 网格采样 | `round_flow.py:323-395` → `_sample_grid_pages()` | 预滚 `0.12+0.12+0.24=0.48` 秒；顶页滚动 `0.7` 秒；中页 `0.55+0.75=1.30` 秒；底页 `0.7` 秒；采样后回到顶部 `0.7` 秒，合计 **3.88 秒固定停顿** | 外部固定停顿，页面身份不变（同页网格滚动），状态机无法判断；需局部滚动就绪观察或由用户决定保留校准值 |
| 无仪器分支首次采样 | `round_flow.py:454-517` → `_await_round_observation()` | 首次立即读取；失败后 0.2 秒轮询；每次全屏 OCR | 全屏 OCR 违规；轮询本身合规 |

#### 3.2.2 “点击使用”后到第一张采样帧的盲等

默认 `action_timeout_seconds=20.0` 时，`settle_seconds=3.5`。从点击「使用」开始计：

- 手部 `_PAUSE_INSTRUMENT_USE`：**0.7 秒**
- `_confirm_instrument()` 固定 sleep：**3.5 秒**
- `_sample_grid_pages()` 预滚 + 顶页滚动：**0.48 + 0.7 = 1.18 秒**（之后才抓第一张网格帧）
- 合计固定盲等：**5.38 秒**；再加：
  - `round_N_instrument_list_use_result` 纯等待边的实际局部轮询延迟；
  - 一次 `read_round_hud()` 全屏 OCR（注释参考 3.2~4.1 秒）；
  - 若读取未就绪还会再等 0.2 秒并重复全屏 OCR。
- 若把使用前的滚动/行点击停顿也算入整个“使用动作”：还可能在点击「使用」前有 `0.7+0.4`（需要下滚）或 `0.45+0.4`（需要上滚）或 `0.4`（无需滚动）秒。

结论：**使用仪器后到开始采样的主要延迟不是页面跳转等待，而是“手部 0.7 秒 + 流程固定 3.5 秒 + 网格滚动 1.18 秒 + 全屏 OCR”叠加**。其中手部 0.7 秒可立即删除；3.5 秒需要先明确“效果确认”的可观察条件，不能仅凭现有代码就断言可裸删；网格停顿和全屏 OCR 按第 6 节方案改。

### 3.3 对局结束：跳过动画 → 采样 → 退出对局

#### 3.3.1 时间线

| 步骤 | 代码 | 固定停顿/等待 | 判断 |
|---|---|---|---|
| 确认结算页 | `bid_flow.py:439-487` → `round_N_bid_entry_submit` 纯等待边 | 局部轮询到下一回合或结算页；无外部 sleep | 合规 |
| 首次读取结算 HUD | `round_flow.py:1439-1485` → `observer.read_settlement_hud()` | 全屏 OCR，判断必需字段是否齐全 | 全屏 OCR 违规；在判断是否点跳动画之前已付出一次全屏 OCR 成本 |
| 判断动画未结束 → 点击跳过 | `round_flow.py:1486-1532` → `hand.skip_settlement_animation()` | 点击「跳过动画」+ 手部 `_PAUSE_SETTLEMENT_SKIP=1.2` 秒（外部固定） | 1.2 秒外部固定停顿；应由跳过后的局部字段就绪轮询替代 |
| 跳过后的第二次读取 | `round_flow.py:1515-1532` | 再 1 次全屏 OCR；若仍 blocked，本次返回 None，外层 `_read_settlement()` 计失败次数、sleep 0.2 后重试（`allow_skip=False`）；连续 2 次失败直接中止 | 全屏 OCR 违规；且用固定 1.2 秒赌动画结束，稳健性差 |
| 结算网格采样 | `round_flow.py:1543-1568` → `_sample_grid_pages()` | 同 3.2：预滚 0.48 秒、滚动/回顶合计 3.40 秒，共 **3.88 秒固定停顿**；首帧在 1.18 秒后 | 外部固定停顿；同页网格滚动问题 |
| 保存对局 | `session_flow.py:411-412,449-490` | 本地存储重试，无 OCR/停顿（失败按策略重试） | 合规 |
| 离开结算 | `session_flow.py:170-201` → `settlement_leave_to_safe`（`catalog.py:326-334, 996-1002`） | **再次点击「跳过动画」+ `_pause(1.2)` + 点击「退出」**，然后局部等待安全页 | **重复动作 + 重复状态机内固定停顿**；业务流程在读取结算阶段已经按需点过一次跳过动画。若跳过按钮此时已消失，第二次盲点有误点风险。应改为离开边只点「退出」并等待安全页 |
| 回到主页（如落在大世界） | `session_flow.py:185-197` → `_navigate_to_targets(AUCTION_HOME)` | 状态机多跳：大世界→地图→都市闲趣→拍卖主页；其中都市闲趣动作 `scroll + _pause(0.8) + click`（`catalog.py:170-179`） | 状态机内部停顿；留待用户决定是否保留/校准（见第 5 节） |

#### 3.3.2 “跳过动画 → 采样 → 退出”的延迟构成

1. 进入结算页后先做 1 次全屏 OCR 才能判断是否需要跳过（3~4 秒量级）；
2. 若需要跳过：点击后无条件等 1.2 秒（手部），再全屏 OCR 一次；如果不巧仍不完整，还要 0.2 秒后再次全屏 OCR，且总共只允许 2 次失败；
3. 采样本身固定停顿 3.88 秒，首帧前 1.18 秒；采样前/后没有对滚动到位做条件确认；
4. 保存后退出边又点一次跳过并等 1.2 秒，才真正点退出；
5. 落到大世界时还有都市闲趣 0.8 秒状态机内停顿。

结论：结算阶段存在**重复的跳过动作**和**两处 1.2 秒固定等待**（手部一次、离开边一次），并叠加多次全屏 OCR 与 3.88 秒网格固定停顿。

### 3.4 出价、举报及其他路径

#### 3.4.1 出价流程

| 步骤 | 代码 | 问题 |
|---|---|---|
| 打开出价层 | `bid_flow.py:140-157` → `round_N_to_bid_entry` | 静态边局部等待，合规 |
| 再次确认出价层 | `bid_flow.py:224-228` → `_wait_page_once(entry_page)` | 打开边已 `REACHED` 且检查 `_current_page`，属重复局部确认；无固定停顿，低优先级可合并 |
| 清空金额 | `hand.py:343-348` | 点击后 `_PAUSE_BID_CLEAR=0.5` 秒外部固定停顿；下一步没有金额区域空值确认，靠固定等待 |
| 输入金额 | `hand.py:390-394` | 每位数字后 `_PAUSE_BID_DIGIT=0.13` 秒，全部输入后 `_PAUSE_BID_AFTER_DIGITS=0.35` 秒；共 `0.13*n+0.35` 秒外部固定停顿 |
| 金额回读 | `observer.py:542-593`、`bid_flow.py:312-347` | 快速区域失败会回退全屏 OCR（违规）；成功时局部 OCR 合规；失败轮询 sleep 0.2 秒合规 |
| 提交出价 | `hand.py:426-428`、`bid_flow.py:439-487` | 点击确认后 `_PAUSE_BID_SUBMIT=0.5` 秒外部固定停顿，随后才进入纯等待边 `round_N_bid_entry_submit`（只等下一回合/结算）；这 0.5 秒可立即删除，纯等待边不会把旧回合当目标页 |
| 退出确认 | `round_flow.py:1196-1424`、`catalog.py:311-325, 945-958` | 状态机动作 + 局部等待，无外部固定停顿，合规 |

#### 3.4.2 举报检查

- 打开举报界面：`round_N_to_report` 状态机动作 + 局部等待，合规；
- 读取举报 HUD：`round_flow.py:948-962` 循环调用 `observer.read_report()`，每次 `_observe_full()` 全屏 OCR，最多持续到 `action_timeout_seconds`（默认 20 秒）；全屏 OCR 违规，且建议改为局部行区域读取；
- 关闭举报：`report_to_round_close` 状态机动作 + 局部等待，合规；关闭后校验 `returned_page` 逻辑正确。

#### 3.4.3 启动/环境类停顿（非游戏状态机）

- `new_app/platform.py:139-144`：窗口恢复后 `time.sleep(0.35)`、`ShowWindow` 后 `0.1` 秒、`wait_foreground` 轮询 0.04 秒；属于启动前窗口聚焦的 OS 等待，不在游戏界面状态机流程内，优先级低；
- 条件轮询常量：navigation `DEFAULT_POLL_INTERVAL_SECONDS=0.10`；new_app 配置 `poll_interval_seconds=0.2`；准备控制器 `_POLL_SLEEP_SECONDS=0.12`。这些都只在“本轮条件不满足”后 sleep，有超时/停止检查，不是固定动作延迟，建议保留。

---

## 4. 停顿总表（便于你逐项定夺）

| 分类 | 位置/常量 | 值 | 当前作用 | 初步意见 |
|---|---|---:|---|---|
| 手部外部停顿 | `hand.py:47` `_PAUSE_GROUP_SCROLL` | 0.35s | 准备面板滚动后 | 后续已有目标组名轮询，可考虑删除；需实机确认滚动动画 |
| 手部外部停顿 | `hand.py:48` `_PAUSE_GROUP_PREVIEW` | 0.4s | 点击组卡片预览后 | 后续已有预览行/按钮条件轮询；需确认按钮刷新是否滞后 |
| 手部外部停顿 | `hand.py:49` `_PAUSE_INSTRUMENT_SCROLL_BOTTOM` | 0.7s | 仪器列表滚到底后 | 同页列表滚动；待定 |
| 手部外部停顿 | `hand.py:50` `_PAUSE_INSTRUMENT_SCROLL_TOP` | 0.45s | 仪器列表点顶部后 | 同上，待定 |
| 手部外部停顿 | `hand.py:51` `_PAUSE_INSTRUMENT_ROW` | 0.4s | 点击仪器行后 | 待定（可能需等行选中态刷新） |
| 手部外部停顿 | `hand.py:52` `_PAUSE_INSTRUMENT_USE` | 0.7s | 点击「使用」后 | **可删除**：随后纯等待边立即局部轮询 `round_N_instrument_list_use_result` |
| 手部外部停顿 | `hand.py:53` `_PAUSE_BID_CLEAR` | 0.5s | 点击清空金额后 | 可改为等待金额区域出现空输入提示；待定 |
| 手部外部停顿 | `hand.py:54` `_PAUSE_BID_DIGIT` | 0.13s/位 | 每输入一位数字后 | 键盘输入可靠性相关；暂不建议盲删，需实机定最低值 |
| 手部外部停顿 | `hand.py:55` `_PAUSE_BID_AFTER_DIGITS` | 0.35s | 全部数字输入完 | 后续 `_verify_amount()` 本来会轮询回读；可删除或改为回读条件 |
| 手部外部停顿 | `hand.py:56` `_PAUSE_BID_SUBMIT` | 0.5s | 点击确认出价后 | **可删除**：随后纯等待边立即局部轮询下一回合/结算 |
| 手部外部停顿 | `hand.py:57` `_PAUSE_GRID_TOP_OR_BOTTOM` | 0.7s | 网格点顶/底后 | 同页滚动；待定（建议先补滚动完成观察） |
| 手部外部停顿 | `hand.py:58` `_PAUSE_GRID_TOP_FOR_MIDDLE` | 0.55s | 网格中页：先点顶后 | 同上 |
| 手部外部停顿 | `hand.py:59` `_PAUSE_GRID_MIDDLE_TRACK` | 0.75s | 网格中页：再点轨迹后 | 同上 |
| 手部外部停顿 | `hand.py:60-61` `_PAUSE_GRID_FLUSH_MID_BOTTOM`/`_PAUSE_GRID_FLUSH_TOP` | 0.12/0.12/0.24s | 网格预滚中→底→顶 | 同上（合计 0.48s） |
| 手部外部停顿 | `hand.py:62` `_PAUSE_SETTLEMENT_SKIP` | 1.2s | 结算点跳过动画后 | 可改为结算字段局部就绪轮询；删除固定 sleep |
| 状态机内部 PauseAction | `catalog.py:170-179` 都市闲趣 | 0.8s | 滚动后点「即刻落槌」卡片前 | 形式合规；同页滚动加载需等待，暂建议保留/实机校准 |
| 状态机内部 PauseAction | `catalog.py:326-334` 离开结算 | 1.2s | 点跳过动画后点退出前 | **重复且多余**：业务流程已处理跳过；建议离开边只点退出 |
| 流程固定 sleep | `round_flow.py:110,733-738` 仪器效果等待 | 3.5s（封顶） | 使用仪器后读取/采样前 | **需先定确认语义再改**；建议显式局部就绪条件替代 |
| 条件轮询 sleep | `navigation/interpreter.py:34` | 0.10s | 局部等待不满足后 | 保留 |
| 条件轮询 sleep | `domain/config.py:41`、`flow_support.py:77-78` | 0.2s | 业务观测失败后 | 保留 |
| 条件轮询 sleep | `setup.py:45,474,493,518` | 0.12s | 准备面板条件轮询失败后 | 保留 |
| 启动 OS 等待 | `platform.py:135-144` | 0.04/0.35/0.1s | 窗口恢复/前台等待 | 非状态机，低优先级 |

---

## 5. 拿不准、需要你定夺的事项

| 编号 | 事项 | 不确定点 | 建议/选项 |
|---|---|---|---|
| D1 | 仪器列表滚动停顿 0.7/0.45 与行点击 0.4（`hand.py:49-51`） | 同页列表滚动/选中态没有现成可观察锚点；删了可能点到旧位置或未选中行 | 选项 A：实机测量最低安全值后保留为显式校准参数；选项 B：增加局部“目标行已到可见位置/选中态”观察后删除。**在未实机验证前不建议直接删除** |
| D2 | 仪器效果确认 3.5 秒（`round_flow.py:733-738`） | 当前代码没有真正读取“仪器已生效”字段，`used_instrument_this_round` 是流程透传；3.5 秒实际是在赌 HUD/动画更新完成。直接删除可能导致采样到使用前画面；保留又违背无依据固定延迟 | 选项 A：增加可观察的局部条件（例如可用时确认到仪器生效标记/估价变化/网格对账变化）后立即轮询并删除 3.5 秒；选项 B：明确以“回执 + 返回当前回合 + 完整快照”作为确认口径，删除 3.5 秒；选项 C：暂留并移到显式配置项。**需要你定确认语义** |
| D3 | 网格滚动全部停顿（合计 3.88 秒/次，`hand.py:57-61,463-499`） | 同页滚动位置可通过滚动条/首行模板观察，但目前没有标定好的“已滚到位”观察锚点 | 选项 A：补充局部滚动位置/首行观察，条件满足即抓帧；选项 B：保留校准停顿作为临时措施。**不要未经实机确认就裸删** |
| D4 | 出价清空 0.5、逐位 0.13、输入后 0.35（`hand.py:53-55`） | 清空/逐位输入可能依赖 UI 刷新和按键节奏；输入后等待可被金额回读轮询覆盖 | 建议：删除 `_PAUSE_BID_AFTER_DIGITS`（改由回读轮询）；`_PAUSE_BID_CLEAR` 改为检查输入框出现空提示；`_PAUSE_BID_DIGIT` 暂保留，Win10 实测最低可用值再定 |
| D5 | 准备组列表滚动 0.35、组卡片预览 0.4（`hand.py:47-48`） | 后续已有局部条件轮询，但预览底部按钮可能比右侧行刷新慢，存在短暂旧按钮状态被误判的风险 | 建议：先增加/确认“预览标题+行+按钮同时匹配”条件并实机验证，再删除这两个固定停顿 |
| D6 | 都市闲趣内部 `_pause(0.8)`（`catalog.py:170-179`） | 属于静态状态机动作内部停顿，符合“状态机封装形式”，但仍是盲等；滚动后卡片出现/可点击没有单独页面节点 | 建议保留并在配置中说明原因；若你能确认滚动卡片可立即点击，可实机下调/删除。**不优先处理** |
| D7 | 结算离开边重复点击跳过动画 + 1.2 秒（`catalog.py:326-334`） | 业务流程已经按需点过一次跳过；第二下是否可能误点取决于跳过动画按钮点击后是否仍存在；退出按钮是否可直接点击需实机确认 | 建议：改为 `settlement_leave_to_safe` 只点击「退出」；业务流程在采样前负责唯一一次跳过。**需要 Win10 实机确认一次** |
| D8 | 结算/仪器流程中“跳过动画/仪器使用”之后的等待 | 跳过动画后的字段更新是业务字段就绪，不是页面跳转；仪器效果同理 | 建议统一改为局部字段/局部就绪条件轮询（带超时、停止），不再用固定 sleep；具体观察字段需要你确认或实机标定 |
| D9 | 准备阶段最终主页校验是否总是重读全部字段（`setup.py:326-347`） | 换场/补全后必须校验已变更字段；未变更时仍重读全部字段是否必要 | 建议保留 fail-closed 最终校验，但改为局部字段读取；若你接受“未变更字段沿用初始值”，可进一步减少读取（不影响延迟时优先保留校验） |
| D10 | `diagnose --full` 全屏诊断（`diagnose.py:221-224`） | 不是运行引擎路径，但严格口径下也使用了全屏 OCR | 建议按“其他任何时候禁止”移除 `--full` 诊断入口；若你需要保留离线排障工具，请明确它是唯一例外，且不与正式运行路径共用 |

---

## 6. 针对性架构整改方案

### 6.1 目标边界

```text
页面身份/页面跳转（navigation）
  PageNavigationService: ActionSpec 元动作 -> PageNavigationInterpreter.wait_for(局部轮询)
  超时 -> FullScreenFallbackPort.read_screen -> observe_full（唯一全屏 OCR 入口）

业务字段读取（new_app.observer）
  局部 ROI rec-only / 像素模板读取 -> 结构化业务 HUD
  页面身份由导航流程上下文提供，不再用全屏 ScreenRead.page 重新分类

同页业务就绪等待（new_app.flow_support）
  wait_local(条件, deadline, stop, poll_interval)；条件不满足才睡，带超时/停止

动作（new_app.hand / navigation.catalog）
  元动作只负责输入与回执；跳转动作后立即由状态机等待
  仅保留不可观察的同页动画最小校准停顿，并显式标注原因
```

### 6.2 全屏 OCR 能力隔离（第一优先级）

1. **拆出全屏兜底能力**
   - 将 `LiveNavigationVision.read_screen()` 收缩为只由 `PageNavigationInterpreter` 超时兜底调用的专用端口（例如独立的 `TimeoutFallbackVisionPort`，不再放进业务侧可见的通用 `NavigationVisionPort` 接口）；
   - 从 `BusinessObserver` 移除 `ReadOnlyInterpreter`、`_observe_full()`、`_interpret_frame()`（`observer.py:311-337,678-694`）；
   - 删除 `read_bid_amount()` 的全屏 OCR 回退（`observer.py:559`）；只保留 `quick_bid_amount()` 局部严格解析，失败返回 `None` 并在流程层按超时轮询；
   - `diagnose.py` 按 D10 决定移除 `--full`；保留的 `--wait-for` 仍通过解释器正常局部轮询/超时兜底。

2. **业务观察对象去除 `ScreenRead` 依赖**
   - 当前 `HomeReading`/`PanelReading`/`RoundHudReading`/`SettlementHudReading`/`ReportHudReading` 都带 `read: ScreenRead`；改为：
     - 保留 `frame`（用于网格 `base_frame` 或诊断，可选）；
     - 保存结构化 `hud`/业务字段；
     - 页面身份由流程已知的 `PageId`/`round_no`/导航 `visit` 提供；
     - 不再保存全屏 tokens。
   - `round_observation_from_read()`、`settlement_observation_from_read()`、`report_observation_from_read()` 增加/切换为接收结构化 HUD 的纯适配函数（如 `round_observation_from_hud(hud, grid, ...)`、`settlement_observation_from_hud(hud, grid, ...)`、`report_observation_from_hud(report_hud, previous_round_hud, ...)`）；保留现有纯校验逻辑，不把业务判断放进感知层。
   - `round_flow._last_round_read`（`engine.py:119,222`、`session_flow.py:381`、`round_flow.py:446,953-957`）改为保存上次 `RoundHudObservation`（或仅玩家昵称/is_myself 顺序）而不是整份 `ScreenRead`。

3. **局部业务读取器**
   - 新建/扩展 `new_app` 局部探针层（可复用 `perception/quick_probe.py` 已标定的 `OcrRegion` 和 `hud.py` 中已有区域常量），每个业务字段用固定局部区域 rec-only；对动态多行（回合 4 名玩家/历史槽、举报 3 行、仪器面板行列表）单独标定局部行区域，不臆造区域；读不到即返回失败，由调用方在超时内重试，绝不回退全屏 OCR；
   - 按场景的落地顺序建议：
     1. **准备主页/仪器面板**：`setup.py` 只用局部读取；`_open_panel_and_wait()` 实际只依赖 `action_kind`，直接改用已有 `read_panel_quick()`（`observer.py:413-435`），不再调用 `read_instrument_panel()`；主页用 `quick_home_texts()` + 已有 `HOME_VENUE_QUICK_REGION`/`HOME_ASSETS_QUICK_REGION` + `SETUP_ASSISTANT_REGION` 等局部区域做 `read_home_quick()`；最终校验同一局部读取完成；
     2. **出价金额**：只保留 `quick_bid_amount()`，删除全屏回退；
     3. **结算 HUD**：使用 `SETTLEMENT_*_REGION` 等固定区域逐字段 rec-only；判断动画是否结束、跳过是否生效都基于这些局部字段；
     4. **举报 HUD**：按 3 行固定行区域局部读取；上一回合玩家顺序/昵称从已保存的上次 `RoundHudObservation` 取；
     5. **回合 HUD**：按现有 `ROUND_*`/玩家行区域做局部 `LocalRoundHudReader`（动态行布局需补充标定，标定前不得伪造锚点）；这是改动量最大的一项，但不做就无法满足“业务层禁止全屏 OCR”；
     6. `perception/hud.py` 的 `read_*_hud(..., tokens, ...)` 保留为纯工具（旧路径/离线回放可能仍用），但 `new_app` 运行期不再调用 `ReadOnlyInterpreter.interpret()`。

### 6.3 等待与停顿重构

1. **统一 `wait_local(condition, deadline, stop, poll_interval)`**
   - 在 `new_app.flow_support` 提供带超时、停止检查、轮询间隔的局部条件等待；
   - 动作完成后**第一轮立即观察**，只有条件不满足时才 sleep（与 `PageNavigationInterpreter.wait_for` 的语义一致）；
   - 所有现有的“动作后先固定 sleep 再读”的地方改为“动作后立即进入条件轮询”。

2. **删除状态机跳转后的外部停顿**
   - 删除 `_PAUSE_INSTRUMENT_USE=0.7`（`hand.py:52,326`）：紧接的 `round_N_instrument_list_use_result` 纯等待边会立即局部轮询；
   - 删除 `_PAUSE_BID_SUBMIT=0.5`（`hand.py:56,427`）：紧接的 `round_N_bid_entry_submit` 纯等待边会立即局部轮询；
   - `_confirm_instrument()` 去掉固定 3.5 秒 sleep（`round_flow.py:733-738`），改为按 D2 确定的仪器生效局部就绪条件轮询；如果暂时没有可观察条件，按你的决定保留为显式配置项，不在手部/流程里暗藏。

3. **结算流程重构（去掉重复跳过和两次 1.2 秒）**
   - 目标流程：
     1. 状态机纯等待边确认结算页；
     2. 局部读取结算字段；若必需字段不齐且「跳过动画」可用：点击跳过**一次**（仅一次，同一次结算不重复点击）；
     3. 用 `wait_local` 轮询局部结算字段直到完整（受超时/停止保护），不再固定 sleep 1.2 秒，也不再用全屏 OCR 判定完整性；
     4. 网格采样（按 D3 处理滚动就绪）；
     5. 保存记录；
     6. 执行 `settlement_leave_to_safe`：**仅点击「退出」并等待大世界/拍卖主页**；删除 `_ACTION_SETTLEMENT_LEAVE` 中重复的跳过点击和 `_pause(1.2)`（`catalog.py:326-334`）；删除 `hand.skip_settlement_animation()` 中的 `_PAUSE_SETTLEMENT_SKIP` 固定等待；
   - 删除后应实机确认：跳过动画按钮消失后不会再有第二下盲点；退出按钮可直接点击。

4. **同页业务动作的停顿处理**
   - **组列表滚动/预览**（D5）：保留后续条件轮询；实机确认后删除 `_PAUSE_GROUP_SCROLL`/`_PAUSE_GROUP_PREVIEW`；预览条件应同时校验标题、行指纹和按钮语义，避免旧按钮短暂残留导致过早点击；
   - **仪器列表滚动/行选中**（D1）：在未建立局部“行已到可见位置/选中态”观察前保留校准停顿，或拆分点击行与点击「使用」为两个带局部观察的业务步骤；不要直接裸删；
   - **网格滚动**（D3）：为顶/中/底增加局部滚动就绪探针（优先检查滚动条位置或目标页首行模板，需标定）；若暂不标定，保留显式校准参数并在代码注释/配置中标注待实机确认；
   - **出价清空/输入**（D4）：删除 `_PAUSE_BID_AFTER_DIGITS`，改用金额区域回读轮询；清空后等待空输入区域出现；逐位 `_PAUSE_BID_DIGIT` 暂留待实机测最低值；
   - **`PauseAction` 规则**：只允许作为状态机内不可观察的极短动画等待（如都市闲趣滚动→点击）；不得把“跳转后的结果等待”写成 `PauseAction` 或手部 sleep。

5. **动作前重复确认合并**
   - `bid_flow._prepare_bid_amounts()` 的 `_wait_page_once(entry_page)`：打开出价层边已 `REACHED` 且有 `_current_page` 校验，可删除或仅在打开边返回的 visit 不完整时补一次；
   - `_run_round()` 开始已确认回合页，随后 `_apply_instrument()`、`_bid_transaction()`、`_report_check()`、`_exit_transaction()` 再次 `_await_round_page()`：这些是动作前安全确认，成本仅为一次局部抓帧+局部 OCR，建议保留；若追求极致减少动作，可在状态机记录“最后一次确认的页面+时间”并只在超过阈值后重确认，但这属于后续优化，不是本次首要问题。

### 6.4 账本/确认语义对齐

- `_confirm_instrument()` 当前在读取到完整快照后把动作标为 `CONFIRMED`，但 `used_instrument_this_round` 是流程透传，不是从画面独立确认的（`adapter/perception.py:148-150,260`）；
- 建议把语义明确拆成：
  - “动作已发送/可能已发送”（回执 + 账本 `SENT`/`UNCERTAIN`）；
  - “页面返回 + 完整快照可读”（可以作为流程继续条件）；
  - “仪器效果已确认”（只有在存在真实可观察字段时才标 `CONFIRMED`）。
- 若没有可靠的效果观察字段，需要你明确选择：以“回执 + 返回回合页 + 完整快照”作为 `CONFIRMED` 口径（则可删除 3.5 秒），还是暂以固定等待兜底（则保留为显式配置并记录风险）。不能在代码注释上声称“观察确认”却实际只靠固定 sleep。

### 6.5 建议落地顺序

| 批次 | 内容 | 风险/说明 |
|---|---|---|
| P0-1 | 拆分全屏 OCR 能力边界：移除 `BusinessObserver` 的 `_observe_full`/`_interpret_frame`；`read_bid_amount` 去掉全屏回退；`diagnose --full` 按 D10 处理 | 结构改动；先改准备/出价/结算/举报，回合 HUD 局部读取最后完成 |
| P0-2 | 准备阶段改用局部读取：`_open_panel_and_wait` 用 `read_panel_quick`；主页/最终校验用 `read_home_quick` | 预计立即消除准备阶段 3~6 次全屏 OCR |
| P0-3 | 删除 `_PAUSE_INSTRUMENT_USE`、`_PAUSE_BID_SUBMIT`；`_ACTION_SETTLEMENT_LEAVE` 去重复跳过和 1.2 秒；`skip_settlement_animation` 去 1.2 秒改局部字段轮询 | 纯冗余/重复动作，风险低；D7 需一次实机确认退出直接点击 |
| P0-4 | 删除 `_PAUSE_BID_AFTER_DIGITS`；出价金额改为局部快速回读+轮询 | 低风险，需实机确认数字键节奏 |
| P1-1 | `_confirm_instrument` 去 3.5 秒并建立局部效果就绪条件 | 需你按 D2 定语义；未定前不要直接删除 |
| P1-2 | 网格滚动局部就绪探针（D3），替换 3.88 秒固定停顿；准备滚动/预览停顿（D5）同理 | 需要标定局部区域，按“不臆造锚点”原则补区域 |
| P1-3 | 仪器列表滚动/行选中停顿（D1）、出价清空/逐位停顿（D4）按实机结果定最低值 | 保留期间需明确标注为校准参数 |
| P2 | 合并出价打开后的重复局部确认；评审都市闲趣 0.8 秒；整理启动窗口 OS 等待 | 非关键路径优化 |

### 6.6 验收口径（不新增正式非实机测试）

- 静态检查：`new_app` 运行期不再出现 `_observe_full`/`_interpret_frame`/`ReadOnlyInterpreter.interpret`/`ocr.read_image` 调用；全屏兜底只在 `PageNavigationInterpreter._observe_timeout()` 经 `FullScreenFallbackPort` 单次调用；`diagnose` 按 D10 清理；
- 结构检查：`BusinessObserver` 所有读取方法只依赖局部 `OcrRegion` 与页面已知上下文；adapter 不再要求 `ScreenRead` 的 tokens；
- 实机检查（Win10）：在准备、使用仪器后、跳过动画后、退出结算四个路径记录事件时间戳，确认：
  - 动作后第一次观察立即发生，没有无条件 sleep；
  - 页面跳转等待由状态机局部轮询完成；
  - 结算只点击一次跳过，离开边只点击一次退出；
  - 全屏 OCR 只在状态机等待超时兜底时出现；
  - 旧 `app`/旧中枢代码不被修改、不引入依赖；现有新旧切换仍可回退。

---

## 7. 一句话总结

新状态机正常路径已经基本做到“动作 → 局部等待 → 验证”，但 `new_app` 业务观察层仍在大量使用全屏 OCR，手部层和回合流程仍在用外部固定 sleep 代替条件等待，结算离开边还有重复的跳过动画点击。建议先封死业务层全屏 OCR 并改局部读取，再删除跳转后的手部停顿（使用仪器 0.7 秒、提交出价 0.5 秒、结算重复跳过/两次 1.2 秒），最后针对仪器效果、网格滚动、列表滚动等“同页不可观察动作”补充局部就绪条件或由你确认保留的校准停顿。

---

## 8. 2026-12-24 实施更新（提交 `b3ac506`，未推送）

### 8.1 已完成

- **P0-1a 全屏 OCR 能力边界收口**
  - `navigation/ports.py` 拆分为 `NavigationLocalVisionPort`（单帧抓屏 + 局部 OCR）与 `NavigationFullReadVisionPort`（`read_screen` 全屏兜底）；
  - `PageNavigationInterpreter` 新增显式 `fallback_vision`，正常轮询只用局部视觉，仅 `_observe_timeout()` 使用全屏兜底；未注入 fallback 时超时返回 `ERROR`；
  - `diagnose.py` 删除 `--full` / `include_full` / 直接 `read_screen` 入口，单帧诊断只做局部锚点；
  - `BusinessObserver` 的 `read_home`、面板准备（改用 `read_panel_quick`）、`read_bid_amount`（仅局部快速回读）、`read_settlement_hud`（标题局部确认 + rec-only HUD）改为局部读取；
  - 新增 `settlement_observation_from_hud()`，旧 `settlement_observation_from_read()` 保持兼容并委托新函数；`round_flow` 已切换；
  - 回合 HUD 与举报 HUD 暂隔离到 `new_app/legacy_fullscreen.py`，明确标注 **P0-1b 删除、禁止新增调用**；`BusinessObserver` 已无 `_observe_full`/`_interpret_frame` 和对 `ReadOnlyInterpreter` 的本地依赖。
- **准备流程重构（首局 / 连续对局）**
  - `NewAppSetupController.prepare(..., game_index=...)` 区分首局 `game_index == 0` 与连续对局；
  - 共享 `_read_current_home_info(game_index)` 封装局部读取；仅首局读角色，连续对局调用 `read_home(read_role=False)` 跳过角色区域；
  - 新增 `required_min_assets_for_venue()` + `_validate_assets()`：海贝场无要求、珊瑚场严格 `> 1,000,000`、珍珠场严格 `> 5,000,000`；资产不足携带 `PREFLIGHT_FAILED` 退出；
  - 调用顺序调整为：读取当前信息 → 校验资产 → 校验/更换场地（`_ensure_venue` → `_select_venue` 静态状态机边）→ 首局简单角色名校验（`ROLE_MISMATCH`）→ 仪器校验 → 开始匹配；
  - 首局仪器校验①：面板“一键补全”先补全当前组并回主页；补全后当前组是目标组则**不再重新打开仪器面板**直接通过，否则重新打开面板选目标组；②③保持原逻辑；
  - 连续对局仪器校验2：面板“一键补全”→只补全当前组；非补全且当前组不是目标组→滚动定位、预览并按按钮语义走使用/购买静态边；`session_flow` 在连续对局跳过角色、目标仪器组和可用仪器列表的额外校验，保留首局已确认的 `_assistant`。
- **验证**
  - `py_compile`、`git diff --check` 通过；临时 fake OCR/状态机脚本验证局部读取、导航兜底、准备首局/连续对局分支、资产阈值与结算 adapter 一致性，脚本已删除；
  - `tests.test_perception_frames` 9 项通过；本机缺少 `rapidocr`，依赖真实 OCR 的夹具测试未运行。

### 8.2 仍待处理

1. **P0-1b**：主体为回合 HUD 与举报 HUD 的局部读取，需补齐举报 3 行固定区域等标定（不臆造锚点），随后删除 `legacy_fullscreen.py`、`ScreenRead` 相关字段和 `_last_round_read`。
2. **P0-3/P0-4 及 P1 延迟**：本文第 4/5 节所列固定停顿仍保留，等待用户对 D1~D10 定夺（特别是 `_confirm_instrument` 3.5 秒确认语义、结算离开边重复跳过动画+1.2 秒、网格/仪器列表同页滚动停顿、出价停顿）。其中 `settlement_leave_to_safe` 的重复跳过动画和 `_PAUSE_INSTRUMENT_USE`/`_PAUSE_BID_SUBMIT` 仍是明确的冗余项。
3. **实机复核**：Win10 上复核主页局部资产、结算 rec-only 金额等字段准确性，以及首局/连续对局准备分支；若局部识别精度不足应补标定，不回退业务全屏 OCR。

### 8.3 更新后的下一步建议

优先安排 **P0-1b（回合/举报局部读取 + 删除 legacy）** 或先做 **P0-3 中已确定的低风险冗余停顿清理**；两者可分开提交。D1~D10 中需要用户决策的校准停顿未确认前不裸删。
