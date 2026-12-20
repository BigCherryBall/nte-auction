# 桌面界面（ui）

> 状态：**P6 已完成并提交验收**。PySide6 三标签桌面端：主界面、自动拍卖、对局
> 数据。P6 已完成配置、运行宿主/状态/停止、历史查询与错误态；真实眼睛/手与游戏
> 接线、实机短跑与打包属于 P7。

相关文档：

- 应用层（模型目录/草稿→配置/溯源/worker/单实例）：[`../app/README.md`](../app/README.md)
- 历史库契约：[`../storage/README.md`](../storage/README.md)
- 神经中枢停止/状态语义：[`../automation/README.md`](../automation/README.md)
- 实施计划 P6：[`../../../docs/系统实施计划评审稿.md`](../../../docs/系统实施计划评审稿.md)
- P6 速览：[`../../../docs/P6实现报告.md`](../../../docs/P6实现报告.md)

## 1. 文件职责

| 文件 | 只负责 |
|---|---|
| `theme.py` | Fusion 风格 + 暖白/墨绿/珊瑚浅色 QSS、中文字体回退；`apply_theme(app)` 由入口调用。 |
| `home_page.py` | 主界面 `HomePage`：欢迎、版本/更新说明、环境状态卡、开始前核对清单、前往另两页的按钮；不放必要配置。 |
| `auto_auction_page.py` | 自动拍卖页 `AutoAuctionPage`：状态区、完整配置表单、开始/停止信号、表单草稿 `collect_draft()`、`set_running_state()`/`set_run_feedback()`/`set_form_error()`；不创建线程、不调用模型/存储。 |
| `auto_widgets.py` | 自动页可复用控件：`OrderedInstrumentList`（勾选先后即顺序、上移/下移、组变更清理）、`ConditionRowWidget`（3 行、六种条件、不限制通配）、`RoundPolicyPanel`（R1~R5 单回合策略）、`CollapsibleSection`、`AutoFormError`。 |
| `history_page.py` | 对局数据页 `HistoryPage`：只读筛选、分页列表、详情、真值藏品统计、错误/空态；`refresh()` 供主窗口调用。 |
| `presenters.py` | 纯格式化与 `render_game_detail()` HTML（不依赖 Qt）；金额/时间/枚举中文标签、列表单元格、完整结构化详情。 |
| `main_window.py` | 三标签主窗口、品牌栏、运行宿主启停/轮询转发、run_id 隔离、运行中安全关闭、切历史页刷新。 |
| `entry.py` | 桌面入口：QApplication/主题、单实例锁、无 Qt 服务装配、未接线 `AutoRunWorker`、主窗口、日志、退出收尾；`python -m nte_auction` 调用它。 |

`ui` 不直接构造/调用具体眼睛、手、`SqliteGameStore` 或游戏窗口，不读 OCR、不在
UI 线程调用模型或等待；查询使用 `HistoryService` 与 storage 的公开只读查询 DTO
类型（导入 `storage` 包会加载其模块，但页面不持有/调用 store 写接口）。`app.assembly`
只读取 `agent.layout.CALIBRATION_VERSION` 常量。模型目录、草稿校验、快照/溯源由
`app` 提供；历史查询经 `HistoryService`。

## 2. 启动与线程

```powershell
$env:PYTHONPATH='src'
.\.venv\Scripts\python.exe -m nte_auction
```

1. `create_application` 创建 QApplication、应用名/版本与主题。
2. 取得 Windows 单实例锁；已有实例时提示并退出，不打开数据库/不创建 worker。
3. `build_services` 加载模型目录、打开/迁移 `data/auction.sqlite3`、构造历史服务；
   日志追加到 `data/logs/app.log`。
4. 创建 `AutoRunWorker`：P6 传入 `UnavailableSessionFactory`，真实自动拍卖待 P7。
5. 显示 `MainWindow`；退出后 `worker.close(timeout=30.0)`、关闭存储、释放单实例锁。

UI 主线程只做表单、展示、配置构建与 worker `poll()`；**唯一**自动拍卖工作线程在
`AutoRunWorker` 内运行会话。UI 通过不可变 `WorkerUpdate` 读取快照/新事件，不读取
会话可变状态；每一轮 `run_id` 不同，主窗口只接受与当前 `_active_run_id` 一致的
更新与事件，上一轮迟到消息不会污染当前界面。

## 3. 主界面（主界面标签）

- 欢迎标题、当前阶段 P6 与“真实联调在 P7”说明；两个入口按钮（配置自动拍卖 /
  查看对局数据）。
- 环境状态卡：模型与图鉴资源（来自实际 `ModelCatalog`，显示 227 件/配置档）、
  对局历史库（路径、已打开）、自动拍卖引擎（P6 显示“待 P7 联调接线”，明确当前
  开始不会向游戏发送输入；P7 装配 `runtime_ready=True` 时切换为已接线文案）、
  运行环境（应用/Python/PySide6 版本、离线、不云同步/不上传）。
- 更新信息（无联网检查/自动下载）与开始前核对清单（角色只核对、程序核对/切换
  场地与仪器组、启动确认仅安全时用、R6 不用道具、停止只在安全检查点生效）。
- 本页无下拉/数值/文本配置输入（有 UI 测试断言）。

## 4. 自动拍卖页

### 4.1 顶部状态区与启停

固定状态区显示：运行状态（待机 / 运行中 / 正在停止… / 已完成 / 已停止 / 已阻断 /
失败 / 启动失败）、阶段（`SessionState` + 当前 `RoundState` 的中文）、回合
（R1..R6 或 —）、已保存局数、结束原因（`RunEndReason` 中文）、最近事件/决策摘要、
最后错误；右侧“开始自动拍卖”“停止”按钮。

- **开始**：`start_requested` → MainWindow 在 UI 线程一次性读取 `collect_draft()`，
  调 `build_run_config` 校验并构建不可变 `RunConfig`/模型/溯源，再创建新 `run_id`
  的 `RunRequest` 调 `worker.start`。校验失败只显示错误、不启动；`start` 被接受后
  立即锁表单、清空一次性启动确认、清空旧错误并开始 50~100ms 的 worker 轮询。
- **防重复**：开始按钮在运行中禁用；MainWindow 入口再检查 `_active_run_id` /
  `worker.is_running`，worker 自身也拒绝并发 start；即使事件重入也只有一个运行。
- **停止**：`stop_requested` → `worker.request_stop()`（只登记停止，不 ESC/不杀线程）
  → 停止按钮禁用并显示“正在停止…”，状态区同步。终态到达后解锁表单；若请求时
  恰好已结束，则立即 poll 取终态恢复。
- **运行中锁定**：`form_root` 整块禁用（基础/模型/预算/退出/道具/启动确认/高级参数
  全部子控件 `isEnabled()` 为假），状态区、滚动条与停止仍可用；解锁后重新计算
  依赖联动置灰（“未选道具→使用方式置灰”等）而不丢有效配置。
- **关闭窗口**：运行中不直接退出。`closeEvent` 置 `_close_when_stopped`、请求
  `stop`、显示“正在安全停止…”并忽略关闭；下一次终态轮询后 `set_running_state(False)`、
  刷新历史、再自动关闭。不承诺强制杀进程安全（P2 口径）。
- **未接线（P6）**：worker 的默认工厂立即报“P6 未接线，未向游戏发送任何输入”；
  页面显示“启动失败”与完整错误，恢复表单/按钮（可重新配置）；不产生任何游戏输入。
  主页与自动页都说明真实联调在 P7。
- **错误显示**：校验错误（`ConfigBuildError`/`AutoFormError`/`ValueError`）与运行
  错误都在页面内文本显示，不使用阻塞式模态框；`set_form_error(None)` 清除。

### 4.2 配置分区与动态联动

表单在 `QScrollArea` 内，分组可折叠；默认展开基础/模型/预算/退出/道具/启动确认，
“出价模型高级参数（11 项）”默认折叠（点击标题展开）。

1. **基础设置**：场地（3）、角色（“请选择角色…”占位 + 9 个有效角色，不含
   `UNKNOWN`；未选时 `collect_draft` 报中文错）、仪器组（4）。仪器组变更时移除
   R1~R5 主选/候补（含隐藏候补）中不属于新组的道具，显示“已移除：…”提示，并按
   空/非空重新校正使用方式；不弹确认。
2. **模型设置**：估价模型/配置档、出价模型均来自 `ModelCatalog`；选择后只读介绍
   更新（估价配置说明含报告统计与校准版本；出价说明明确公共预算不在此重复）。
   高级参数只包含 `SimpleLinearSettings` 11 项（见 §4.3）；不出现预算字段。
3. **公共预算**：出价修正系数（%）（QDoubleSpinBox，-50.00..50.00，2 位小数，
   suffix %）、出价修正值（-500,000..500,000）、六项特别关注藏品预算（按目录
   顺序、0..各自上限）。帮助明确“预估价 = 分布均值 mean”、预算公式、`预算上限
   ≠ 资产`；特别关注清单不是“大红六件”。`collect_draft` 恒按目录顺序传六项
   `SpecialItemBudget`；`build_run_config` 只写非零项。
4. **退出策略与逃跑判定**：始终不退出 / 信任模型建议 / 每回合系统估价阈值；
   仅阈值模式显示并启用 R1~R6 阈值（0..50,000,000，0=不设限，严格小于才退出，
   `system_estimate=0` 未知不触发）；非阈值策略 `collect_draft` 固定全 0。
   逃跑判定是举报核查复选（默认关闭），帮助注明：等级 0 判退出、与“曾出价 0”
   按 OR、记住已判退出；打开举报页耗时且受每回合时间预算约束，时间不足跳过。
5. **道具策略（R1~R5，R6 固定不使用道具）**：
   - 5 个 tab，**没有 R6 道具页**；`collect_draft` 始终在末尾追加
     `no_instrument()`。R6 退出阈值仍在上方单独配置。
   - 每回合主选有序列表 + 模式（不使用 / 直接按顺序 / 条件使用）+（条件模式时）
     候补有序列表、组合方式（ALL/ANY）与最多 3 条条件行。
   - `OrderedInstrumentList`：勾选先后即顺序（显示 `1.`、`2.`…）；取消后重新勾选
     排最后；每行“上移/下移”；只列当前仪器组；`checked_ids()` 不依赖控件遍历顺序。
   - 未选任何道具：使用方式置灰、强制 NONE；选第一个道具自动切 DIRECT；直接使用
     只带主选（隐藏/清空候补与条件）；手动切 NONE 会清空本回合主选/候补/条件；
     条件模式支持“只候补、无主选”；取消最后一件回到 NONE/置灰。`collect_policy`
     对内部不一致抛 `AutoFormError`。
   - 条件行默认全部未启用（整行值控件禁用、不进入 `conditions`）；启用后才参与。
     六种类型：存在轮廓（完整 25 个 `ALL_GRID_SHAPES`，支持多选 + “不限制”通配
     互斥）、存在品质（6 个非 UNKNOWN 多选 + 通配互斥）、箱子类型（16 + None）、
     场地 buff（7 + None）、系统估价大于、总格数大于（0..50,000,000 / 0..250；
     0=不设限）。只允许当前类型字段非空；未选/不限制=空 tuple / None。
   - 帮助口径（与 P2 实现一致）：所有条件统一看上一已完成回合最终快照；R1 无上一
     回合→不满足（走候补）；阈值 0=不设限，正阈值严格大于；总格数优先精确
     `TotalCells`，否则公共末件 `estimate_total_cells`；**R2 起**启用空行恒真
     （ANY 下会让整体成立，故默认不启用），**R2 起**无启用条件=整体成立（走主选）；
     R1 无论是否有启用条件都一律不满足；候补空=不用道具。
6. **出价模型高级参数（11 项，默认取目录 `default_settings`）**：
   - 退出建议：`exit_small_grid_max`、`exit_low_mean_max`、`exit_street_premium`
     （非负 int，界面范围 0..10,000,000 / 0..50,000,000）、`exit_unknown_ratio`
     （0..1，3 位小数）；
   - “天黑了” R1~R6：`dark_bid_percentages` 六个 1..100 整数百分比；
   - R1 对手 H 三档比例 `opening_h_ratios` 3 项非负、非递减；
   - R1 / R2+ 三档概率各 3 项，位于 (0,1] 且和为 1；
   - `first_raise_ratio`、`high_extra_raise_ratio`、`trend_weight` 非负。
   所有值以 `BiddingSettingsDraft` 传给 `build_run_config`；跨字段非法（概率和/
   非递减/越界）由 builder 抛带字段的中文信息，不静默修正。`SimpleLinearSettings`
   不含公共预算。
7. **启动确认**：`auto_pending_clear_checkbox` 默认未勾选；只有“我已核对游戏现状，
   允许清除历史未决动作（仅本次）”被勾选时，`RunRequest.confirm_pending_clear=True`；
   开始成功后 `clear_launch_flags()` 立即清空，不能延续到下一轮。它是 P2 启动安全
   门的一次性显式确认，不解锁其它保护/预检。

所有下拉/数值字段初值、限制与映射以 `app/config_builder.py` 及
[`../app/README.md`](../app/README.md) 为准；P6 不在 UI 暴露 `TimingConfig`、
`max_games`、`required_min_assets`（使用 `RunConfig` 默认/0），留给 P7 或后续。

### 4.3 页面 API（主窗口集成）

```python
page = AutoAuctionPage(catalog)
page.start_requested.connect(...)       # 开始按钮（MainWindow 再做 collect/build/start）
page.stop_requested.connect(...)        # 停止按钮
draft = page.collect_draft()             # 只读控件 → RunConfigDraft；不 build
confirmed = page.pending_clear_confirmed()
page.clear_launch_flags()
page.set_form_error(None | "无法开始：…")
page.set_running_state(True)            # 锁表单/开始；stop 可用
page.set_running_state(True, stopping=True)
page.set_run_feedback(snapshot=..., events=..., error=None | "" | "错误")
page.set_running_state(False)
```

`set_run_feedback` 语义（已与 MainWindow 对齐）：`snapshot` 只读终态/运行快照；
`events` 仅本批新事件，取最后非空 message 作“最近事件/决策摘要”；显式
`error` 非空覆盖最后错误并显示失败，`error=""` 清除错误，`error=None` 保留先前
错误（仅此时取本批 `EventKind.ERROR` 消息）；`snapshot=None, error` 非空时清掉
旧快照并显示“启动失败/失败”。`set_running_state(True, stopping=True)` 同步把状态
显示为“正在停止…”。终态显示优先于运行标志。

### 4.4 关键 objectName

- 页面/状态：`auto_page`、`auto_status_panel`、`auto_status_label`、`auto_phase_label`、
  `auto_round_label`、`auto_saved_label`、`auto_end_reason_label`、
  `auto_last_event_label`、`auto_error_label`、`auto_start_button`、`auto_stop_button`、
  `auto_pending_clear_checkbox`、`auto_form_scroll`、`auto_form_root`。
- 基础/模型/预算：`venue_combo`、`assistant_combo`、`instrument_group_combo`、
  `valuation_model_combo`、`valuation_config_combo`、`valuation_description_label`、
  `bidding_model_combo`、`bidding_description_label`、`budget_ratio_spin`、
  `budget_offset_spin`、`special_budget_<item_id>_spin`、`exit_strategy_combo`、
  `exit_threshold_r1`..`exit_threshold_r6`、`report_check_checkbox`、
  `round_tabs`。
- 高级参数（`bidding_*`）：`bidding_exit_small_grid_max_spin`、
  `bidding_exit_low_mean_max_spin`、`bidding_exit_street_premium_spin`、
  `bidding_exit_unknown_ratio_spin`、`bidding_dark_percentage_r1_spin`..`r6`、
  `bidding_opening_h_ratio_1_spin`..`3`、`bidding_opening_h_probability_1_spin`..`3`、
  `bidding_opponent_scenario_probability_1_spin`..`3`、`bidding_first_raise_ratio_spin`、
  `bidding_high_extra_raise_ratio_spin`、`bidding_trend_weight_spin`。
- 回合（`r{1..5}` 前缀）：`r1_mode_combo`、`r1_primary_list`、`r1_fallback_list`、
  `r1_combinator_combo`、`r1_condition_container`、`r1_fallback_container`；
  行/勾选：`r1_primary_check_<ENUM_NAME>`、`r1_primary_up_<NAME>`、
  `r1_primary_down_<NAME>`；条件：`r1_cond1_enable_check`、`r1_cond1_kind_combo`、
  `..._shape_<rows>x<cols>_check`、`..._shape_any_check`、
  `..._quality_<name>_check`、`..._quality_any_check`、`..._box_combo`、
  `..._buff_combo`、`..._estimate_threshold_spin`、`..._cells_threshold_spin`。
完整动态清单见 `auto_widgets.py` 各类 docstring；测试通过 objectName 定位。

## 5. 对局数据页（只读）

- **筛选**：完成日期起/止、开始日期起/止（本地自然日闭区间，`QDateEdit`
  `specialValueText="不限"`，最小 1900-01-01；最小日期即不限）、场地/角色/箱子/
  场地 buff/结果（我方获胜/他人获胜/流拍/退出/不限）、估价模型/估价配置/出价模型
  （来自模型目录）、成交价/实际价值/收益 min/max（可空、十进制整数、收益允许负）。
  查询/重置/刷新；回车可查询。错误在表单附近显示并聚焦对应控件，不静默改值。
- **本地时间→UTC**：service 构造时固定时区（无则本机当前固定偏移；测试用 +08:00）；
  每个日期 `[00:00:00.000000, 23:59:59.999999]` 转 UTC aware 后进入 `GameFilter`，
  起止闭区间；同日/单边/跨日可查，from>to 报错。目标 Asia/Shanghai 无 DST，使用
  固定 +08:00 不受影响；本环境 `.venv` 未安装 `tzdata`，Windows 上
  `ZoneInfo("Asia/Shanghai")`/DST 时区会报 `ZoneInfoNotFoundError`，如需 DST 地区
  须先安装 `tzdata`（该分支未实测）。
- **列表**：按完成时间倒序，10 列（完成时间/场地/角色/结果/成交价/实际价值/收益/
  回合/估价模型·配置/出价模型）；模型列用短标签（“单格均价 / 标准型”），详细 ID
  在下拉与详情保留；退出局金额显示 `—`；只读、整行单选，`game_id` 存首列
  `UserRole`；点击行立即读取完整 `GameRecord` 渲染详情。
- **分页**：每页 20/50/100，默认 20；总数来自 `GamePage.total`，上一页/下一页
  边界禁用；翻页/改页大小/刷新只用**已提交**筛选（不读未提交表单）；查询/重置
  回第 1 页；`refresh()` 保持生效筛选与当前页、越界回退末页（主窗口切到本页或
  运行结束后调用）。
- **详情**：`presenters.render_game_detail` 输出完整 HTML（自适应 `QTextBrowser`）：
  基本与结算（EXITED 明确无结算/真值，不显示伪造的 0）、完整 RunConfig（预算、
  六回合阈值/策略/条件、timing）、RunProvenance（None=“模型参数与版本未采集”；
  非 None 全部版本与两模型快照参数）、每回合 final_snapshot（四玩家全字段/历史、
  八类情报、累计网格、used_instrument）、道具决策/条件评估/回执、估价分布、
  举报核查、模型建议出价与最终出价计划（区分建议 vs 实际）、退出决策、所有
  出价/退出动作回执、最终真值网格（EXITED 无真值）。所有动态文本/图鉴名称
  `html.escape`；未知图鉴按 `#id 未知藏品`，不猜名称；不显示不存在的文字理由。
- **真值藏品统计**：与列表**同一筛选**的全部匹配局（非仅当前页），调用
  `item_occurrences`；列 藏品 ID/名称/出现次数/涉及局数；退出局无真值不贡献；
  空时“无真值藏品”。
- **空态 vs 错态**：空结果 `summary_label="没有符合条件的对局"`、error 为空、列表
  清空、翻页禁用；列表读取异常显示“查询历史失败：…”且清空列表/显示“藏品统计
  未加载”；藏品统计异常只在统计区显示“藏品统计失败：…”，保留列表；详情缺失/
  异常在详情区或 error_label 显示，不清空列表/不崩溃；真实坏库用
  `StorageDataError` 验证。
- 本页不参与运行控制；可随时只读查询；运行结束后主窗口刷新当前生效筛选。

### 5.1 关键 objectName

`history_page`、`history_filter`、`finished_from_date`/`finished_to_date`/
`started_from_date`/`started_to_date`、`venue_combo`/`assistant_combo`/`box_combo`/
`buff_combo`/`outcome_combo`/`valuation_model_combo`/`valuation_config_combo`/
`bidding_model_combo`、`deal_price_min_edit`/`deal_price_max_edit`/
`actual_value_min_edit`/`actual_value_max_edit`/`profit_loss_min_edit`/
`profit_loss_max_edit`、`query_button`/`reset_button`/`refresh_button`、`error_label`、
`summary_label`、`page_size_combo`/`previous_button`/`next_button`、`table`、
`detail_browser`、`occurrences_label`/`occurrences_table`。

## 6. 测试与已知边界

```powershell
$env:PYTHONPATH='src'; $env:QT_QPA_PLATFORM='offscreen'
.\.venv\Scripts\python.exe -m unittest `
  tests.test_ui_home tests.test_ui_auto_page tests.test_ui_history `
  tests.test_ui_shell -q
```

- 自动页测试覆盖默认控件/映射、全部条件类型和通配互斥、有序道具/上移下移/组变更、
  模式联动、预算与高级参数、退出阈值/举报、状态映射/错误/按钮锁定、运行反馈、
  `confirm_pending_clear` 和文本口径；历史页测试覆盖真实临时 SQLite 的记录集、
  各筛选/日期边界/分页/详情/转义/统计/空错态/坏库；shell 测试覆盖三标签导航、
  校验失败不启动、未接线错误与解锁、运行锁定、停止、正常完成刷新历史、一次性
  启动确认、运行中安全关闭；home 测试覆盖无配置输入、状态卡与导航。
- 测试全部在 `QT_QPA_PLATFORM=offscreen` 下运行，不需要游戏窗口；截图脚本才设置
  `QT_QPA_FONTDIR=C:/Windows/Fonts`（offline 插件默认找不到字体，只影响截图中文
  字形，不影响逻辑/测试）。测试启动时会看到 Qt 的 QFontDatabase 警告，属预期。
- **P6 边界**：真实 `EyePort`/`HandPort`/会话未接入（P7），实际“开始”在 P6 以
  “未接线”错误结束，不会操作游戏；无实机整局/退出/自动补仪器验证；无打包 exe；
  历史页无导出/排序/关键词搜索/异步查询/时区选择器，1900 年前不可筛，`box`/
  `buff` 不支持筛“未识别”（P5 接口限制）；`local_tz=None` 固定当前偏移（无 DST
  规则，DST 需 `tzdata`）；不保存决策自然语言理由；不实现联网更新/插件系统/通用反射表单。
- P7 待接：真实会话工厂与会话装配（使用与 provenance 一致的 `BuiltRun.assembly`/
  模型）、运行期动作账本、应用入口的目录/日志/exe 资源、实机短跑与 PyInstaller。
