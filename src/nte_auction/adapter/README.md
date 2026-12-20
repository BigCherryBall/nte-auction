# 适配器（adapter）

> 状态：P2 纯输入装配（`inputs.py`）已完成；**P3 真实感知适配（`perception.py`）已完成并验收；
> P4 感知读出适配补强已完成待验收（2026-12-20）**。
> 本目录不读图、不抓屏、不点击、不写库；读图/OCR/网格在 `perception/`，这里只做
> “已读到的观测 → 领域对象/模型输入”的严格校验与组装。

相关文档：[感知层](../perception/README.md)、[神经中枢](../automation/README.md)、
[领域对象](../domain/README.md)、[模型契约](../models/README.md)。

## 1. 同回合观测 → 模型输入（`inputs.py`，P2）

- `resolve_total_cells(grid, infos) -> int`
  - 精确 `TotalCells` 情报优先；多条相等可用，多条不一致拒绝（`InputAssemblyError`）；
  - 没有精确情报时调用公共 `estimate_total_cells(select_last_grid_item(grid))`；
  - 结果只作 `BiddingModelInput.grid_total_estimate`，不冒充精确情报。
- `build_estimation_input(observation) -> EstimationModelInput`
  - 把同一回合的 `RoundObservation` 的网格、情报、buff、`system_estimate` 复制成模型输入；
  - `buff is None` 直接拒绝，不补默认 `STANDARD`。
- `build_bidding_input(observation, valuation_output, budget_rule, players) -> BiddingModelInput`
  - 使用同一回合快照 + 估价输出 + 共享 `BudgetRule` + 已合并退出状态的玩家；
  - `factor` 来自共享 `ROUND_FACTORS[round-1]`，不来自 OCR；
  - `high_value_item_ids` 只取已确认身份（`item_id != UNKNOWN_ITEM_ID`）并按出现次数保留；
  - `own_bidding_history` 取自己的已确认实际出价历史；当前/未来回合占位由
    `BiddingModelInput` 校验；
  - `grid_total_estimate` 按 §1 的精确优先逻辑填入；
  - 玩家数量/自己数量/历史占位等不满足模型契约时抛 `InputAssemblyError`，不“修值”。

`players` 中的退出状态由 `automation.policies.players.effective_players` 合并：
已完成回合出价 0、屏幕已标退出、举报等级 0 三者取 OR；适配器只接收合并后的玩家。

## 2. 真实感知 → 领域观测 / 模型输入（`perception.py`，P3）

本模块只消费 `perception.hud.ScreenRead` 与 `perception.grid.GridCaptureResult`
（见 [perception/README.md](../perception/README.md)；网格输入是 3 张恰好
1920×1080 RGB 的顶/中/底原页、固定切片直拼后的结果），统一抛
`PerceptionAssemblyError` 说明拒绝原因；**不重写** `inputs.py` 的预算、总格数或
高价值身份规则。

- `page_observation_from_read(read, quality) -> PageObservation`：把帧的
  `stable/foreground/window_ok` 传给中枢页面观测。
- `round_observation_from_read(read, grid, *, assistant=None, require_verified=True,
  used_instrument_this_round=None) -> RoundObservation`：
  - 页面必须是 `AUCTION_ROUND`、页面/HUD 回合一致、`overlay=NONE`、
    `display_mode=NORMAL` 且 `history_complete=True`（公示动画中间/完整帧都没有
    历史槽，不能当完整快照）；
  - **HUD issue fail-closed**：只允许已知无害的 `assistant: …（置 UNKNOWN）`；
    历史全图/局部冲突、多行橙名牌、情报解析失败、字段未读等任何其余 issue 都拒绝；
  - `grid.round_no` 必须等于 HUD 回合号（0 视为未校验，拒绝）；
  - 网格必须 `complete`，默认还必须 `verified`（`complete`、`EXACT` 且无
    `conversion.issues`）；不完整即使 `require_verified=False` 也拒绝；adapter 还复核
    状态必须 EXACT、delta=0
    （即使调用方伪造 `verified=True` 的 MISMATCH 对象也不放行）；
  - `buff`、`venue` 必须已知；`system_estimate` 必须与网格 `system_estimate`
    相等；若网格带 `buff` 也必须与页面相同；
  - 玩家 4 人且恰好一名自己；当前/未来回合历史占位必须 0；`instrument_history`
    目前只支持占位 0；
  - `assistant=` 可由上一帧 Setup 读到的本人帮手补齐（只影响本人/顶层
    `assistant`，其它玩家仍 UNKNOWN）；不传则保持 UNKNOWN。
  - `used_instrument_this_round` P3 默认 None（局内画面无法可靠分离当前回合已用
    仪器）；P4/P7 可由本人动作回执显式传入，不猜。
  - `estimation_input_from_read` / `bidding_input_from_read` 直接调用
    `build_estimation_input` / `build_bidding_input`；`bidding_input_from_read`
    可传经 `effective_players` 合并后的 `players`，并可传 `own_bidding_history`。
  - **天黑了 R2+**：`Player.bidding_history` 是名次；`build_bidding_input` 与
    `bidding_input_from_read` 都需要 `own_bidding_history`（本人实际出价金额），
    不提供直接拒绝；`estimation_input_from_read` 不受影响。绝不把名次当金额。
    P2 `round_flow` 尚未接入实际金额生产者；P7 前 DARK R2+ 会安全失败
    `BIDDING_FAILED`（不是错误出价），需在接线时用本人出价计划/动作记录补齐。
- `report_observation_from_read(report_read, round_read) -> ReportObservation`：
  - 当前版本举报页只有 **3 行对手、不含自己**；等级必须 `level_read_ok=True`，
    任一行未读到/有“等级未读到”issue 即拒绝（绝不把读取失败当 0=已退出）；
  - **每行昵称必须唯一匹配到上一回合的非自己玩家**；重名/OCR 不匹配/行数不符
    一律拒绝，不再按玩家位置顺序猜。实测 4 楼局 → `[(1,59),(2,59),(3,0)]`。
- `settlement_observation_from_read(read, grid, *, self_name,
  require_verified_grid=True, expected_round=0) -> SettlementObservation`：
  - 必须给 `self_name` 才判定 `SELF_WON/OTHER_WON`；空胜者不区分“流拍”与漏读，
    拒绝不猜；`self_name` 与 winner 归一化标点/空白后**精确**比较；
  - 关键字段读取 issue 拒绝；重算并校验 `profit_loss == actual_value - deal_price`、
    `actual_value == system_estimate`（如有），任何“不一致/矛盾”issue 拒绝；
    `actual_value` 必须等于网格估价；默认要求网格 `complete and verified and
    EXACT and delta==0`；`require_verified_grid=False` 仍要求 `complete`，仅供
    人工复核/调试，不应放行入历史库；
  - **本仓新截图“结算-网格”三页**对账 `MISMATCH`（见 perception README §4.4），
    默认会被拒绝作为真值。
- `setup_observation_from_read(read, *, available_instrument_ids=None,
  instrument_panel=None)`：不猜可用仪器；主页/弹层字段来自 `SetupHudObservation`。
  P4 起要求 `overlay=NONE`；HUD `instrument_group_absent_confirmed=True` 且
  group=None 时 `available_instrument_ids` 必须为空，可构造
  “已确认未装备仪器组”的 `SetupObservation(group=None, available=())`。
  group 已装备且需报可用时，可显式传非空 `available_instrument_ids`（P3 接口兼容）；
  **完整面板确认全部已使用**时必须传 `instrument_panel=完整 InstrumentPanelObservation`
  （`complete=True`、`panel.group` 与 HUD 一致、无 issue），此时 `available=()`
  合法；只传空 tuple 没有完整面板证据仍拒绝。面板 `issues` 已并入 setup/read 顶层
  issues（例如滚动失配、5/6 行、像素/OCR 矛盾）。
- `bid_amount_observation_from_read(read, quality) -> BidAmountObservation | None`
  （P4）：仅回合页 `BID_ENTRY` 且 `read.bid_amount_hud.read_ok=True` 才返回；
  精确金额/合法空输入（amount=0）与 frame stable/foreground/window_ok 原样交给
  中枢 `is_trustworthy` 判断。读取失败、页/回合不符返回 None，不猜金额；不校验
  资产上限或目标一致性（中枢安全门/`_verify_amount` 负责）。真实
  `EyePort.read_bid_amount` 仍待 P7 接线。

## 3. 与后续 P5/P7 的边界

- 固定切片直拼（顶 R1–8 / 中 R9–18 / 底 R19–25 → 566×1410）、截断/越界/重叠等转换
  检查、与当前估价对账在 `perception.grid`；网格输入为 3 张 1920×1080 RGB 原页，
  没有自动对齐、coverage、重复/空页拦截、旧 fallback 或单页诊断；
- 识别质量、冲突观测的等待/重采决策属于中枢；
- 高价值身份猜测、从轮廓猜 item_id、从缩写 OCR 读数伪造精确金额：不做；
- 同回合/同批次：库入口的 `merge_grid_pages` 只信调用方给的 round/estimate/buff；
  `observe.merge_observed_grid` 校验三帧同一 batch、质量可信、来源一致；CLI 再
  逐页 OCR 校验页面/回合。P4/P7 必须走这些高层入口，不能把三张任意图配同参数。
- 道具/退出/预算策略仍在 `automation`；
- P7 已接真实 `EyePort`/`HandPort`/会话工厂与 `app.live_setup` 实时准备编排；
  P4 交付固定手 `agent.GameHand`、`read_bid_amount_hud`、
  `bid_amount_observation_from_read`、`read_instrument_panel_hud` 与无仪器组
  适配。P3 的 `ReadOnlyInterpreter` / `observe` 是只读观察与回放入口。
- 2026-12-20 清单更新后，`InstrumentId` 值就是官方完整 UI 文案（由
  `instruments.json` 生成）；`perception.observations.INSTRUMENT_UI_LABELS` 逐项
  显式映射并额外兼容 OCR 的“2格均价仪器”数字写形；旧简称不再映射。
- P7 已从本回合手回执显式传入 `used_instrument_this_round`，并在
  `round_flow` 由已完成回合生成 DARK R2+ 本人 `own_bidding_history`。
