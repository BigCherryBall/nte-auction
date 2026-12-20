# simple_linear 出价模型

状态：**第一版已实现**。模型名 `simple_linear`，实现类 `SimpleLinearBiddingModel`，
设置类 `SimpleLinearSettings`。

公共要求、输入输出契约、共享预算规则与价值视图见
[`../README.md`](../README.md)（本文只写本模型专属的设计、参数与实现）。

相关文档：

- 出价模型公共规范：[`../README.md`](../README.md)
- 模型架构与框架：[`../../README.md`](../../README.md)
- 游戏规则：[`../../../../../docs/游戏规则.md`](../../../../../docs/游戏规则.md)

入口：

```python
from nte_auction.models.bidding.simple_linear import SimpleLinearBiddingModel

model = SimpleLinearBiddingModel()  # 默认使用 SimpleLinearSettings()
output = model.forward(bidding_input)
snapshot = model.config_snapshot()  # 装配时实际生效参数的只读快照
```

## 1. 定位与目的

第一版“有明确目的的出价”模型：只消费估价输出 `value_distribution` 与公开历史，
不使用角色/仪器/名次，不考虑补偿收益与赢家诅咒。`BiddingIntent` 在本模型中的用法：

| 目的 | 本模型的含义 |
|---|---|
| `WIN`（拿下） | 对 H 场景阈值出价，是正期望利润最优候选 |
| `STICK`（黏人） | 满足黏人条件时出 `Pm + 1`；没有正期望利润候选时优先执行 |
| `DECOY`（装糖） | 统一评估自然选中了低于本人上回合实际出价的非观望/非黏人候选 |
| `WAIT`（观望） | 维持本人上回合实际出价（R1 或无效时取 1） |
| `ESTIMATE_RATIO`（天黑了） | 按修正后仓库价的固定比例出价 |
| `FALLBACK`（异常兜底） | `forward` 内计算异常，沿用上回合实际出价（无则 1） |

模型不保存跨回合计划/隐藏状态，同一输入输出确定。

## 2. 模型专属设置 `SimpleLinearSettings`

`settings.py` 的冻结 dataclass。预算不在模型设置里，而是随
[`BiddingModelInput`](../README.md) 的 `budget_rule` 传入：

| 字段 | 默认值 | 用途 |
|---|---|---|
| `exit_small_grid_max` | `100` | 退出条件 A：`0 < grid_total_estimate < 该值` |
| `exit_low_mean_max` | `800_000` | 退出条件 A：`mean < 该值` |
| `exit_street_premium` | `500_000` | 退出条件 A：`street >= mean + 该值` |
| `exit_unknown_ratio` | `0.10` | 退出条件 B：`unknown_expected_value <= ratio × mean` |
| `dark_bid_percentages` | `(55, 65, 80, 95, 100, 100)` | 天黑了 R1~R6 出价百分比；R6 沿用 R5 |
| `opening_h_ratios` | `(0.20, 0.30, 0.45)` | R1 或无对手历史时，H 三档占修正后仓库价的比例 |
| `opening_h_probabilities` | `(0.30, 0.45, 0.25)` | 开局三档概率（低/中/高） |
| `opponent_scenario_probabilities` | `(0.30, 0.45, 0.25)` | R>1 每位对手低/中/高三档概率 |
| `first_raise_ratio` | `0.05` | 只有一次历史出价时的默认加价比例 |
| `high_extra_raise_ratio` | `0.12` | 高场景在中场景之上至少再抬高的比例 |
| `trend_weight` | `1.0` | 最近相邻回合正差值的外推权重 |

约束：退出阈值为非负整数；`exit_unknown_ratio ∈ [0,1]`；
`dark_bid_percentages` 长度 6、每项 `1..100`；`opening_h_probabilities` /
`opponent_scenario_probabilities` 每项 `∈ (0,1]` 且和为 1；`opening_h_ratios` 非负且
非递减；`first_raise_ratio` / `high_extra_raise_ratio` / `trend_weight` 非负。
构造后只读，无运行时切换/预制配置档。

### 2.1 参数快照 `config_snapshot()`

`SimpleLinearBiddingModel.config_snapshot()` 返回只读的
[`ModelSnapshot`](../../snapshot.py)（公共契约见 [`../README.md`](../README.md) §4.1）：
`model_id="simple_linear"`、`config_name=""`（本模型无命名配置档）。参数**全部取自
`self._settings`**（构造时注入的实际有效设置，不是新建默认值），名称与
`SimpleLinearSettings` 字段完全一致，固定按以下顺序输出全部 11 个字段：

| # | 参数名 | `ParameterKind` | 值字段 | 对应设置 |
|---|---|---|---|---|
| 1 | `exit_small_grid_max` | `INT` | `int_value` | `settings.exit_small_grid_max` |
| 2 | `exit_low_mean_max` | `INT` | `int_value` | `settings.exit_low_mean_max` |
| 3 | `exit_street_premium` | `INT` | `int_value` | `settings.exit_street_premium` |
| 4 | `exit_unknown_ratio` | `FLOAT` | `float_value` | `settings.exit_unknown_ratio` |
| 5 | `first_raise_ratio` | `FLOAT` | `float_value` | `settings.first_raise_ratio` |
| 6 | `high_extra_raise_ratio` | `FLOAT` | `float_value` | `settings.high_extra_raise_ratio` |
| 7 | `trend_weight` | `FLOAT` | `float_value` | `settings.trend_weight` |
| 8 | `dark_bid_percentages` | `INT_TUPLE` | `int_values` | `settings.dark_bid_percentages` |
| 9 | `opening_h_ratios` | `FLOAT_TUPLE` | `float_values` | `settings.opening_h_ratios` |
| 10 | `opening_h_probabilities` | `FLOAT_TUPLE` | `float_values` | `settings.opening_h_probabilities` |
| 11 | `opponent_scenario_probabilities` | `FLOAT_TUPLE` | `float_values` | `settings.opponent_scenario_probabilities` |

```python
from nte_auction.models.bidding import ParameterKind
from nte_auction.models.bidding.simple_linear import (
    SimpleLinearBiddingModel,
    SimpleLinearSettings,
)

model = SimpleLinearBiddingModel(
    settings=SimpleLinearSettings(
        trend_weight=0.5,
        dark_bid_percentages=(50, 60, 70, 80, 90, 100),
    )
)
snapshot = model.config_snapshot()
assert snapshot.model_id == "simple_linear"
assert snapshot.config_name == ""
assert len(snapshot.parameters) == 11
by_name = {parameter.name: parameter for parameter in snapshot.parameters}
assert by_name["trend_weight"].kind is ParameterKind.FLOAT
assert by_name["trend_weight"].float_value == 0.5
assert by_name["dark_bid_percentages"].kind is ParameterKind.INT_TUPLE
assert by_name["dark_bid_percentages"].int_values == (50, 60, 70, 80, 90, 100)
```

- 快照取自**实际生效**的 `_settings`：覆盖全部 11 个字段，不遗漏、不改名、不截断
  或重排 tuple，也不包含预算规则（`budget_rule` 通过 `BiddingModelInput` 输入）。
- 每次调用返回新对象但值相等；快照不可变，确定性、无副作用、不读屏、不做 IO；
  在 `forward` 前后调用不改变出价结果与既有行为。
- 注入不同的 `SimpleLinearSettings` 后，新模型的快照反映所注入的值（包括 0、空
  tuple 等边界值）；已构造模型的设置冻结，不受外部修改影响。

## 3. 算法管线

```text
BiddingModelInput
  → build_context：round / factor / buff / 历史解析（Pm、street_price、本人上回合出价）
  → ValueView + compute_budget：价值视图与修正后仓库价 / bid_cap（用输入里的 budget_rule）
  → 若 buff == DARK：固定比例出价 → BiddingModelOutput(ESTIMATE_RATIO)
  → OpponentForecaster：H 的离散场景 [(h_i, p_i)]
  → build_candidates：拿下阈值 / bid_cap / 观望 / 黏人
  → evaluate_candidates：win_probability / expected_profit / loss_risk
  → select_bid：选价 + intent
  → evaluate_exit：suggest_exit 建议（不影响出价）
  → BiddingModelOutput
  任何计算异常 → 日志/trace → FALLBACK（沿用本人上回合实际有效出价，否则 1）
```

### 3.1 上下文（`context.py`）

- 上一已完成回合下标为 `round - 2`（R1 无）。
- `Pm = previous_max_bid`：上一已完成回合中**未退出玩家**的最高有效出价（`>0`），
  包括本人（本人取 `own_bidding_history`），用于黏人。
- `street_price = previous_other_max_bid`：上一已完成回合其他未退出玩家的最高有效
  出价；`has_previous_other_bid` 标识其是否可用；用于退出判断。
- `has_own_previous_bid` 与 `own_previous_bid` 取 `own_bidding_history[round - 2]`
  （`>0` 才有效）；R1 或无效时为 `False` / `0`。
- 非 `天黑了` 才解析对手价格历史；`天黑了` 时对手 `bidding_history` 是名次，不参与
  本模型算法；本人 `own_bidding_history` 仍可用。

### 3.2 预算

本模型直接调用共享 [`compute_budget`](../README.md)：

```text
adjusted_warehouse_value = max(1, floor(mean + mean × budget_ratio
                                     + budget_offset + special_adjust))
bid_cap = adjusted_warehouse_value
```

其中 `special_adjust` 是 `BiddingModelInput.budget_rule.special_item_budget_adjustments` 按
`high_value_item_ids` 的逐项累加（重复出现重复计算）。期望利润按修正后仓库价计算：
`(adjusted_warehouse_value − b) × win_probability(b)`。

### 3.3 天黑了分支（暗牌）

- 基准 `base = adjusted_warehouse_value`；比例表 `55% / 65% / 80% / 95% / 100% / 100%`
  （R6 沿用 R5）。
- `bid_decision = max(1, floor(base × percentage / 100))`（`Decimal` 向下取整）；
  `intent = ESTIMATE_RATIO`，`suggest_exit = False`。
- 不做对手预判、黏人、装糖、期望利润评估或价格型退出判断；不读取对手名次价格。

### 3.4 对手最高价 H 场景（`opponent.py`，可替换组件）

输出 `tuple[BidScenario, ...]`，`BidScenario(h: int, probability: Decimal)`，
`0 < probability <= 1`。`OpponentForecaster.forecast(context, budget)` 生成
`OpponentForecast(scenarios, source)`：

1. **R1 或无可用对手历史**（`source = opening_r1` / `opening_no_history`）：
   `h_i = floor(adjusted_warehouse_value × opening_h_ratios[i])`，
   概率 `opening_h_probabilities[i]`；相同 `h` 合并概率。
2. **R > 1**（`source = history`）：对每位未退出、至少有一次正历史出价的对手，
   取已完成回合中的全部正出价序列（按时间顺序），最近一次为 `L`：
   - 最近相邻回合正差值：`Δ = max(0, L − 上一次出价) × trend_weight`；
   - 若只有一次历史出价：`Δ = L × first_raise_ratio`；
   - 低场景 `h_low = L`；中场景 `h_mid = floor(L + Δ)`；
     高场景 `h_high = floor(L + Δ + max(Δ, L × high_extra_raise_ratio))`；
   - 每人按 `opponent_scenario_probabilities` 赋三档概率，同值合并。
   - 多位对手独立组合取 `H = max(对手出价)` 聚合（至多 3 人 → 27 个组合），
     相同 H 合并概率；结果按 h 升序排列。
   - 若没有任何可用对手历史，退回第 1 条开局先验（`opening_no_history`）。
3. 不参与 `天黑了`（该分支直接返回固定比例价）；不使用角色、仪器、名次或对手
   的退出状态以外的信息。所有计算确定性、无随机；第一版默认参数是待数据校准的
   先验，`OpponentForecaster` 可通过 `SimpleLinearBiddingModel(opponent_forecaster=...)`
   替换。

### 3.5 候选生成（`candidates.py`）

所有候选必须 `1 <= b <= bid_cap`，同一数值合并来源：

| 来源 `CandidateSource` | 生成规则 |
|---|---|
| `WIN_THRESHOLD` | 对每个 H 场景 `h`：`floor(factor × h) + 1`（`Decimal` 精确计算）；`<= bid_cap` 才加入 |
| `BID_CAP` | `bid_cap` 本身（边界候选，期望利润恒为 0） |
| `WAIT` | 本人上回合实际出价；R1 或无效时取 `1`；若上回合价 `> bid_cap` 则压到 `bid_cap`（保持硬上限） |
| `STICK` | 满足下述条件且 `Pm + 1 <= bid_cap` 时加入 `Pm + 1` |

**黏人条件**（仅正常局）：自己未退出、本人上回合有有效出价、
`own_previous_bid < Pm`，且

```text
value_distribution.mean < Pm × factor < value_distribution.p90
```

`Pm` 取上一已完成回合最高价；`p90` 为潜力价口径。`天黑了` 无黏人。
第一版不构造固定降幅的装糖候选，也不保存跨回合计划。

### 3.6 评估与选择（`selection.py`）

- `win_probability(b) = Σ_i p_i × [b > factor × h_i]`：用 `Decimal` 严格比较
  （`b` 为整数；`factor = Decimal(str(input.factor))`），避免二进制浮点误差。
- `expected_profit(b) = (adjusted_warehouse_value − b) × win_probability(b)`。
- `loss_risk(b)`：用共享 `ValueView.loss_probability(b)` 的分位数分段线性插值近似
  `P(V < b)`（锚点与近似性质见 [`../README.md`](../README.md)）。
  仅用于诊断与平手参考，不改变期望利润主目标；trace 的 `bidding.select.loss_risk_note`
  会注明这是近似。
- **选择**：
  1. 若存在 `expected_profit > 0` 的候选：取期望利润最高者；平手优先更低出价，
     再取更低 `loss_risk`。
  2. 若没有任何正期望利润候选：若黏人可用则选 `Pm + 1`（`STICK`）；否则选观望价
     （`WAIT`）；R1/无效时该价为 `1`。**永不输出 0**。
- **意图归类**（正期望利润分支）：候选来源含 `WAIT` → `WAIT`；否则含 `STICK` →
  `STICK`；否则若 `b < 本人上回合实际出价` → `DECOY`；否则 `WIN`。
  `BID_CAP` 候选的期望利润恒为 0，不会在正期望利润分支被选中。
- `reason` 为可解释摘要（目的、出价、胜率、期望利润或条件说明）；`suggest_exit`
  由退出建议独立给出，不改变出价。

### 3.7 退出建议（`exit_policy.py`）

仅正常局且存在其他玩家最近已完成回合的有效历史出价时判断；`天黑了` 恒为 `False`；
R1 无历史为 `False`。`street_price = previous_other_max_bid`：

```text
条件 A：0 < grid_total_estimate < exit_small_grid_max
        且 mean < exit_low_mean_max
        且 street_price >= mean + exit_street_premium
条件 B：street_price > mean
        且（unknown_expected_value <= exit_unknown_ratio × mean
             或 value_distribution.p90 <= street_price）
```

满足 A 或 B → `suggest_exit = True`，否则 `False`；阈值均来自 `SimpleLinearSettings`
（默认 100 格 / 80w / 50w / 10%）。`suggest_exit` 不改变 `bid_decision`，模型自己
不执行退出；编排层在 `MODEL_SUGGESTION` 模式下信任它，为真时不出价并执行退出。
`reliability` 只在日志/trace 中记录，第一版不改变退出主逻辑。

### 3.8 异常兜底与日志/trace（`model.py`）

- `forward` 内任何计算异常均被捕获：`ERROR` 日志（含 traceback）+ `bidding.fallback`
  ERROR trace；返回
  `BiddingModelOutput(bid_decision=上回合有效实际出价否则 1, suggest_exit=False,
  intent=FALLBACK, reason="异常兜底：<错误摘要>")`。兜底读取本身也不允许再抛异常
  （异常时取 1）。输入对象构造失败由契约校验负责，不在兜底范围。
- trace 事件：`bidding.forward.start / finish`、`bidding.context`、`bidding.budget`、
  `bidding.opponent`、`bidding.candidates`、`bidding.select`、`bidding.exit`、
  `bidding.fallback`；记录 `adjusted_warehouse_value`、`bid_cap`、候选价/胜率/期望利润/
  风险近似、场景、最终 `intent`、`suggest_exit` 与错误摘要。正常 `forward` 结果相同。

## 4. 文件与测试

| 文件 | 职责 |
|---|---|
| `contracts.py`（公共层 `../contracts.py`） | 共享 `AssistantRole` / `BiddingIntent` / `Player` / `BiddingModelInput` / `BiddingModelOutput` |
| `base.py`（公共层 `../base.py`） | 共享抽象基类 `BiddingModel`（`forward` + `config_snapshot`） |
| `snapshot.py`（公共层 `../snapshot.py`） | 只读参数快照 `ParameterKind` / `ModelParameter` / `ModelSnapshot` |
| `budget.py` / `value_view.py`（公共层） | 共享 `BudgetRule` / `BudgetView` / `compute_budget` 与 `ValueView` |
| `settings.py` | 本模型只读 `SimpleLinearSettings` 与默认参数校验 |
| `context.py` | 本模型 `BiddingContext`、`build_context`：历史解析、Pm、street_price、本人上回合出价 |
| `opponent.py` | 本模型 `BidScenario` / `OpponentForecast` / `OpponentForecaster`：H 场景预判 |
| `candidates.py` | 本模型 `CandidateSource` / `BidCandidate` / `CandidateSet`、黏人条件与候选生成 |
| `selection.py` | 胜率/期望利润/风险评估、平手规则、`SelectionResult` 与 intent 归类 |
| `exit_policy.py` | 退出条件 A/B 与 `ExitAssessment` |
| `model.py` | `SimpleLinearBiddingModel.forward` 管线、暗牌分支、退出、异常兜底、日志/trace；`config_snapshot` 11 字段映射；`compute_dark_bid` / `fallback_bid` |
| `__init__.py` | 本模型公开导出 |

测试：`tests/test_bidding_simple_linear.py`，覆盖对手场景、Q13 两个拿下示例与严格
比较 `+1`、R6/系数 1.0、天黑了六回合比例与 R6 沿用 R5、黏人/观望/自然低价装糖、
退出条件 A/B 边界、异常兜底/确定性/trace/日志，以及参数快照（默认 11 字段精确值/
顺序/类型、自定义设置反射、重复调用相等且返回新对象/不可变、不影响 `forward`）。
共享契约、`BiddingModel` 抽象约束与公共工具测试见 `tests/test_bidding.py`；快照
契约测试见 `tests/test_model_snapshot.py`。

```bash
PYTHONPATH=src python3 -m unittest tests.test_model_snapshot tests.test_bidding tests.test_bidding_simple_linear -q
```

## 5. 默认参数下的示例与已知限制

- Q13 示例 1（R1 我 79w、其他最高 66w；R2 factor=1.6；均值 200w）默认模型预判
  H 场景 `660000 / 693000 / 772200`，候选包含 `1,056,001`（660000×1.6+1），
  统一期望利润评估选择 `1,235,521`（`WIN`，覆盖最高场景）。
- Q13 示例 2（R1 我 88w、其他最高 96w；R2）默认预判 H 场景 `960000 / 1008000 /
  1123200`，选择 `1,612,801`（约 161w，`WIN`）；`H=1000000` 时阈值为 `1,600,001`。
- Q14：均值 200w、`BudgetRule(budget_ratio=0.2)` 或 `BudgetRule(budget_offset=400000)`
  → 修正后仓库价/上限 240w；特殊物品修正按 `high_value_item_ids` 出现次数累加
  （重复出现重复计算）。
- 天黑了以 2,400,001 为基准：R1~R6 出价 `1,320,000 / 1,560,000 / 1,920,000 /
  2,280,000 / 2,400,001 / 2,400,001`（100% 为基准本身）。
- 第一版限制：对手 H 三档先验、开局比例、黏人/退出阈值均为手工默认值（待真实数据
  离线校准）；角色/仪器、补偿收益、赢家诅咒、对手心理反应、多回合骗价计划均未建模；
  下行风险是分位数摘要近似；对手 H 使用独立组合聚合，场景概率为粗粒度先验。
  后续 Phase C 的 SQLite `player_rounds` 数据用于校准，不改变本模型的纯函数边界。
