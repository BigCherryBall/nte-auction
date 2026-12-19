# 适配器（adapter）

> 状态：P2 已实现**纯输入装配**（`inputs.py`）。真实感知适配、翻页合并、覆盖检查与
> 页面质量判断属于 P3；本目录目前不读图、不点击、不写库。

相关文档：[神经中枢](../automation/README.md)、[领域对象](../domain/README.md)、
[模型契约](../models/README.md)。

## 1. 当前接口（`inputs.py`）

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

## 2. 与后续 P3 的边界

P3 的感知/适配器需要先把页面帧、滚动页、OCR 与网格块处理成**已验证完整的**
`RoundObservation`，再调用这里的纯函数。以下事情不在本文件：

- 翻页/重叠对齐/覆盖检查、截断块丢弃、与当前估价对账；
- 识别质量、冲突观测的等待/重采决策（属于中枢）；
- 高价值身份猜测、从轮廓猜 item_id、从缩写 OCR 读数伪造精确金额；
- 道具/退出/预算策略。

在补齐真实眼睛与手之前，`automation` 的测试使用 `tests/automation_test_helpers.py`
的脚本化假观测和假手。
