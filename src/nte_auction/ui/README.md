# 桌面界面（ui）

> 状态：P6 已提交；**2026-12-20 19:xx 按用户反馈重做 UI**（紧凑、无解释文案、无滚轮调值、无模型私有参数界面），
> 待用户实机实测；P7 整局验收/打包仍未完成（打包按用户要求暂停）。
> 本文档描述重做后的正式界面；`docs/P6实现报告.md` 中的旧版界面描述仅作历史记录。

相关文档：[应用层](../app/README.md)、[历史库](../storage/README.md)、
[自动化](../automation/README.md)、[P7 实现报告](../../../docs/P7实现报告.md)、
[实施计划](../../../docs/系统实施计划评审稿.md)。

## 1. 文件职责

| 文件 | 只负责 |
|---|---|
| `theme.py` | Fusion + 暖白/墨绿/珊瑚浅色 QSS；紧凑表单/表格/标签样式；`apply_theme(app)` 由入口/截图调用。 |
| `wheel_guard.py` | 应用级滚轮约束 `WheelGuard` / `ensure_wheel_guard(app)`：数值框、下拉框、日期框、标签栏（含其内部编辑器）不响应滚轮，滚轮转发到最近的外层 `QAbstractScrollArea`；不在滚动区内则吞掉，绝不改值。幂等安装；由入口、主窗口与独立页面调用。 |
| `home_page.py` | 主界面 `HomePage`：`欢迎使用妮夏宝贝`、就绪/未就绪 pill、估价模型/出价模型/图鉴单行摘要、两个入口按钮；无配置输入、无长说明。 |
| `auto_auction_page.py` | 自动拍卖页 `AutoAuctionPage`：状态区、六组紧凑配置、开始/停止信号、`collect_draft()`、运行态 API。不建线程、不调模型/存储。 |
| `auto_widgets.py` | 自动页自定义控件：`OrderedInstrumentList`（有序勾选/↑↓/组变更清理）、`ConditionRowWidget`（六类条件行）、`RoundPolicyPanel`（R1~R5 策略）、`CollapsibleSection`、`AutoFormError`。 |
| `history_page.py` | 对局数据页 `HistoryPage`：紧凑四行筛选、摘要/分页/列表、摘要式详情、真值藏品统计与错误/空态。只读。 |
| `presenters.py` | 纯格式化与 `render_game_detail()`（面向用户的对局摘要 HTML）、`render_notice()`；金额/时间/枚举中文标签、列表单元格。不依赖 Qt。 |
| `main_window.py` | 三标签主窗口、48px 顶栏、运行宿主启停/轮询转发、run_id 隔离、运行中安全关闭、切历史页刷新。 |
| `entry.py` | 桌面入口：QApplication/主题/自检/单实例、真实服务装配、主窗口与收尾；`python -m nte_auction [--debug] [--brain old|new]`；`--debug` 开启网格调试图落盘（新中枢传 `debug=True`；对账失败诊断始终写 `data/logs/failures`）；`--brain` 默认 `old`，显式 `new` 时互斥切换为 `new_app` 新中枢，非法/重复值退出码 2。 |

`ui` 不直接构造眼睛/手、`SqliteGameStore` 或游戏窗口；不读 OCR、不在 UI 线程调模型/等待。
查询走 `HistoryService` 与 storage 只读 DTO；模型目录/草稿校验/快照由 `app` 提供。

## 2. 全局规则

- **滚轮只滚动，不调值**：`QAbstractSpinBox`（`QSpinBox`/`QDoubleSpinBox`/`QDateEdit`）、`QComboBox`、
  `QTabBar` 及其内部 `QLineEdit` 收到 `Wheel` 时，`wheel_guard` 不调用默认处理，而是把原事件转发给最近的
  `QAbstractScrollArea.viewport()`；没有外层滚动区时直接丢弃。`QTableWidget`/`QTextBrowser`/滚动条自身的滚动
  不受影响。程序性 `setValue`/`setCurrentIndex`、键盘、鼠标点击与上下箭头均可正常使用。
- **只保留原提示词点名的说明**：恢复原提示词要求的问号帮助图标（估价模型/出价模型/使用道具/总格数/
  路人逃跑判定/出价修正值/出价修正系数/特别关注藏品预算）与模型下拉下的只读模型介绍。
  除此以外不出现帮助段落、报告口径、内部公式、枚举 ID、`RunConfig`/`RunProvenance` 参数转储、
  操作回执、长 tooltip 或检查清单。字段标签、运行状态、空态/错误/阻断原因保留，另有三条必要口径：
  `退出阈值（低于即退出；0 = 不设限）`、`最多连续局数（0 = 不设限）`、条件区
  `按上一回合判定；R1 不成立，R2 起空条件成立`；另有 `R6 不使用道具`。
- **帮助图标**：`HelpIcon`（20×20 的 `?` `QToolButton`，`helpIcon=true`，可聚焦）；悬停、点击或键盘聚焦时
  显示 tooltip；文案逐字使用 `auto_widgets.HELP_*`（来自原提示词），不扩写。
- **紧凑**：窗口默认 `1440×930`、最小 `1120×700`（`MainWindow`）。顶栏 48px，去掉页脚；文字/输入框使用紧凑高度；
  能同排的字段同一行。`↑`/`↓` 图标按钮保留 `上移`/`下移` tooltip 与可访问名称；历史页无 tooltip。

## 3. 主窗口与主界面

- 三个一级标签：`主界面`、`自动拍卖`、`对局数据`；默认 `主界面`。顶栏只留 32px 徽标、`妮夏宝贝`、右侧
  `v{version}`；无副标题/阶段胶囊/页脚。
- **主界面**：`欢迎使用妮夏宝贝` + 右侧 `配置自动拍卖`/`查看对局数据` 按钮；一行卡片 `home_status_panel`：
  pill（`就绪` state=ok / `未就绪` state=warn）+ `估价模型 {名称}` + `出价模型 {名称}` + `图鉴 {N} 件`。
  不显示历史库/运行环境/旧长欢迎/核对清单；无任何配置输入。`runtime_ready` 只改变 pill 与状态。
- **启动/停止/轮询**沿用原状态机：开始前校验角色/构建配置/聚焦游戏（可注入回调）；运行中锁全部表单、禁用开始、
  启用停止；停止请求在安全检查点生效；终态解锁并刷新历史；运行中关闭窗口请求停止、终态后自动关闭。
- 可见错误只显示结论/异常文本，不使用阻塞式模态框。`closeEvent` 运行中提示 `正在停止，完成后自动关闭。`

## 4. 自动拍卖页

### 4.1 状态区（固定于表单上方）

- 第一行：`自动拍卖` + 状态（待机/运行中/正在停止…/已完成/已停止/已阻断/失败/启动失败），右侧 `开始自动拍卖`、`停止`。
- 第二行：`阶段`、`回合`、`已保存`、`结束原因`（紧凑内联；初始为 `—`/`0`）。
- 第三行：`最近事件`（无事件显示 `—`）；`error_label` 仅在非空时显示（红框文本，可换行、可选中）。
- 状态映射完整覆盖 `RunStatus/SessionState/RoundState/RunEndReason`；结束原因 27 项中文互不重复；阶段
  `describe_phase(IN_GAME, BIDDING)` = `对局中 · 出价决策`。状态字典已精简（`预检`、`返回主页`、`同步画面`、
  `采集快照`、`出价计划`、`输入金额`、`核对金额`、`等待结果` 等）。
- 运行中 `form_root` 整块禁用、开始禁用、停止可用（`stopping=True` 时禁用并显示“正在停止…”）；滚动区/状态区可用。
  解锁后重新联动置灰（不使用→方式置灰；退出策略→阈值显隐；条件区显隐）。

### 4.2 配置分区（`QScrollArea` 内，全部展开，可折叠/空格键盘切换）

六个分组标题只留：`基础`、`模型`、`预算`、`退出`、`道具`、`启动`。除原提示词点名的帮助图标与模型介绍外无说明文字。

1. **基础**：`拍卖会场`、`角色`（占位 `请选择角色` + 9 个有效角色，不含 UNKNOWN）、`仪器组`（6 组，默认高级泛用）同一行。
   组变更移除失效道具时显示 `已移除：{名称…}`；没有移除时隐藏提示。未选角色时不能开始。
2. **模型**：`估价模型`、`配置档`、`出价模型` 同一行，`估价模型`/`出价模型` 后各有一个 `?` 帮助图标；
   下方并排两个只读介绍框 `valuation_description_label`/`bidding_description_label`，显示所选目录模型的
   `description`（估价："根据已见藏品、道具和公开信息，估算本局藏品总价值均值。"；出价："根据自身估价、
   对手出价和公共预算计算报价，并给出退出建议。"），随模型切换刷新。估价模型切换同时刷新配置档列表并落到
   默认档；`collect_draft` 按所选出价模型取 `default_settings`。
3. **预算**：`出价修正系数`（`?...` 帮助 = `意思同出价修正值`；`QDoubleSpinBox -50..50`，2 位小数，
   suffix ` %`，→ `budget_ratio=百分数/100`）与 `出价修正值`（`?...` 帮助 = 原提示词完整出价上限说明；
   `QSpinBox -500000..500000`，步进 1000）同一行；`特别关注藏品预算`（`?...` 帮助 = `和路人抢大红时的亏损预算`）
   六项按图鉴顺序 `(4,7,1,2,3,5)` 排成 2 行×3 列，仅显示藏品名 + 输入框（上限由控件约束、编号/上限在 accessibleName）。
4. **退出**：`退出策略`（`始终不退出`/`信任模型建议`/`按回合系统估价阈值`）与 `启用路人逃跑判定`（后附 `?`
   帮助 = `点击举报按钮可以查看路人是否退出，进而可能影响程序出价。但是会延迟程序出价时间`）同一行；
   仅阈值策略显示 `退出阈值（低于即退出；0 = 不设限）` + R1~R6 六个输入框（同一行，`0..50,000,000`，步进 10,000，
   严格小于才退出）。非阈值策略隐藏/禁用并收集全 0。
5. **道具**：`R1`~`R5` 五个标签（无 R6 道具页），右上角 `R6 不使用道具`；`使用方式`（`不使用`/`直接使用`/`条件使用`）
   后附 `?` 帮助 = `系统将尝试按照顺序使用第一个未被使用的道具`。
   - `主选（勾选先后即顺序）`：当前组仪器按行列出（固定 30px 行高、`↑`/`↓` 调整顺序，行首序号 `1.`…）；
   - `条件使用` 时显示 `候补（条件不满足时）` 与 `条件（最多 3 条）`：组合（`全部满足`/`任一满足`）、一行规则提示、
     3 条默认禁用的条件行（类型 + 轮廓 25 项/品质 6 项/箱子/buff/系统估价 >/总格数 >，`不限制` 互斥，`0 = 不设限`；
     `总格数 >` 旁 `?` 帮助 = `未公布藏品总格数为算法估计值，可能不准`）。
   - 联动：无选中强制 NONE 且方式置灰；选中自动 DIRECT；取消最后一个回 NONE；仅候补合法（CONDITIONAL）；
     手动 NONE 清空；DIRECT 清空并忽略候补/条件；组变更移除失效项并校正；条件不满足走候补，候补空=不用。
     `R6` 恒 `no_instrument()`。行内逻辑与对象名沿用原实现（`OrderedInstrumentList`/`RoundPolicyPanel`/`ConditionRowWidget`）。
6. **启动**：`最多连续局数（0 = 不设限）`（`QSpinBox 0..999`，默认 1，suffix ` 局`）与
   `确认游戏安全，清除上次未完成动作（仅本次）`（默认不勾、开始成功后清空）同一行。

### 4.3 从界面到 `RunConfigDraft`

- `collect_draft()` 读取：场地/角色/仪器组、估价模型/配置、出价模型、预算比例/修正值、六项特别预算（恒按目录顺序，
  builder 只留非零）、六回合道具策略（R6 固定 `no_instrument()`）、退出策略/R1~R6 阈值（非阈值策略恒全 0）、举报开关、
  `max_games`、`required_min_assets=0`。
- **模型私有高级参数不在界面出现**（原 11 项含“天黑了”R1~R6 百分比、退出建议阈值、对手 H 比例/概率、加价趋势等）：
  `BiddingSettingsDraft = BiddingSettingsDraft.from_settings(所选模型.default_settings)`；不读取任何隐藏副本，不写死
  默认值。`app.config_builder.build_bidding_settings`/`SimpleLinearSettings` 校验能力暂保留（用户指示功能后删）。
- 未选角色抛 `AutoFormError("请先选择角色。")`；其余非法选择抛简短中文错误；builder 负责跨字段/范围校验。

### 4.4 页面 API 与关键 objectName

API 未变：`start_requested`/`stop_requested`、`collect_draft()`、`pending_clear_confirmed()`、`clear_launch_flags()`、
`set_form_error(None|text)`、`set_running_state(running, stopping=False)`、`set_run_feedback(snapshot, events, error)`。

- 状态/导航：`auto_page`、`auto_status_panel`、`auto_status_label`、`auto_phase_label`、`auto_round_label`、
  `auto_saved_label`、`auto_end_reason_label`、`auto_last_event_label`、`auto_error_label`、`auto_start_button`、
  `auto_stop_button`、`auto_pending_clear_checkbox`、`auto_form_scroll`、`auto_form_root`。
- 基础/模型/预算/退出：`venue_combo`、`assistant_combo`、`instrument_group_combo`、`valuation_model_combo`、
  `valuation_config_combo`、`valuation_help_button`、`valuation_description_label`、`bidding_model_combo`、
  `bidding_help_button`、`bidding_description_label`、`budget_ratio_spin`、`budget_ratio_help_button`、
  `budget_offset_spin`、`budget_offset_help_button`、`special_budget_help_button`、`special_budget_<id>_spin`、
  `exit_strategy_combo`、`report_help_button`、`exit_threshold_r1`..`r6`、`report_check_checkbox`、`max_games_spin`、
  `group_change_hint_label`。
- 道具：`round_tabs`（`R1`..`R5`）、`r{n}_mode_combo`、`r{n}_primary_list`/`r{n}_fallback_list`、
  `r{n}_primary_check_<ENUM>`、`r{n}_primary_up_<ENUM>`、`r{n}_primary_down_<ENUM>`、`r{n}_condition_container`、
  `r{n}_cond{m}_enable_check`、`r{n}_cond{m}_kind_combo`、`r{n}_cond{m}_shape_*_check`/`quality_*_check`/`box_combo`/
  `buff_combo`/`estimate_threshold_spin`/`cells_threshold_spin` 等（详见 `auto_widgets.py`）；`r{n}_use_help_button`、
  `r{n}_cond{m}_cells_help_button`。
- **已移除**：`bidding_advanced` 分组及其 22 个高级 spin、所有 `*_help_label`/`*_formula_label`/`*_summary_label`/
  `mode_help_label`、`report_group`、`max_games_group` 等旧长帮助/旧包装。
- UI 行为按 [测试规范](../../../docs/测试规范.md) 由人类开发者实机全流程逐项检查；
  原离屏 UI 单测（`test_ui_*`，清理前 128 项）已于 2026-12-21 删除，清单见
  [待删除测试清单](../../../docs/待删除测试清单.md)。

## 5. 对局数据页

- **筛选**：紧凑四行（`history_filter` 为 `QFrame`，无长标题/无 tooltip）：
  1. 完成日期起止 + 开始日期起止 + `查询`/`重置`；
  2. 场地/角色/箱子/场地效果/结果；
  3. 估价模型/估价配置/出价模型（下拉只显示显示名）；
  4. 成交价/实际价值/收益 min–max。
  生效语义不变：只有 `查询` 应用草稿；翻页/每页条数/刷新沿用已生效筛选；`重置` 清空并查询；日期为本地自然日闭区间；
  金额为整数闭区间、留空不限、负收益合法；非法输入显示字段错误并保留上次结果。
- **列表与分页**：完成时间倒序、只读整行单选、10 列；摘要只显示 `共 N 局`；`page_label` 显示 `第 x / y 页`；
  `上一页`/`下一页`/`20|50|100 条/页`/`刷新` 在工具栏；`game_id` 存首列 UserRole，不显示工具提示。
- **详情** `render_game_detail(record, catalog, *, local_tz=None, valuation_model_label=None,
  valuation_config_label=None, bidding_model_label=None)` 输出面向用户的摘要：结果、开始/完成时间、购买方（`winner_name`）、
  成交价/实际价值/收益/奖励金（退出局只显示退出/无结算、无金额与真值字段）；对局设置（场地/角色/仪器组 + 三个模型/
  配置显示名，不显示技术 ID）；`关键回合` 表（回合、结果/操作、系统估价、模型建议、最终出价、使用道具）；
  `真值藏品（N 件）` 表（藏品名称、价值、品质；未知图鉴按 `#id 未知藏品`，退出局无此区）。
  不再展示 `RunConfig` 明细、`RunProvenance`/模型参数快照、每回合原始快照/玩家/情报/累计网格/条件评估/动作回执/
  估价分布/举报/退出决策/英文枚举/口径注脚。所有动态文本经 `html.escape`。
- **真值藏品统计**：`occurrences_group` 标题 `真值藏品统计`；摘要 `N 种 · M 件`；表头 `藏品 / 件数 / 对局数`；
  同筛选全部匹配局（非当前页），退出局不贡献；错误只在统计区显示，不影响列表。
- 错误/空态区分保留（查询失败、详情读取/显示失败、统计失败、未找到对局、无结果等）；`detail_browser` 只读。
- 关键 objectNames：`history_page`、`history_filter`、四个日期 `finished_from_date`/`finished_to_date`/
  `started_from_date`/`started_to_date`、筛选 combos、六个金额 edit、`query_button`/`reset_button`/`refresh_button`、
  `summary_label`/`page_label`/`page_size_combo`/`previous_button`/`next_button`、`table`、`detail_browser`、
  `occurrences_group`/`occurrences_label`/`occurrences_table`、`error_label`。

## 6. 测试与当前边界

2026-12-21 按 [测试规范](../../../docs/测试规范.md) 清理后，离屏 UI 单测
（`test_ui_home/auto_page/history/shell/wheel_guard/layout_contract`，清理前共 128 项）
已全部删除；UI 功能改为由人类开发者实机全流程逐项人工检查。保留的 UI 运行接线回归为
`tests/test_p7_ui_runtime.py`（6 项：启动聚焦门、最小化/恢复、assembly 透传），命令：

```powershell
$env:PYTHONPATH='src'; $env:QT_QPA_PLATFORM='offscreen'
.\.venv\Scripts\python.exe -B -m unittest tests.test_p7_ui_runtime -q
```

- 历史（2026-12-20 UI 重做时）：仅离屏验证 128 项，未实机验证；`dist\妮夏宝贝.exe` 仍是旧构建，打包暂停。
- **用户要求后删**：简单线性模型的 11 项私有设置及相关配置能力本轮只从界面移除（默认取目录设置），后端代码保留待后续安排删除。
- 已知边界：窗口小于 `1120×700` 不保证；复杂条件/多回合配置在 700 高度下自然需要滚动；历史页无导出/排序/时区选择/异步查询。
