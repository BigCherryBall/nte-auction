# 单格均价估价模型

实现 `EstimationModel` 契约的**单格均价基线模型**（Phase B 已实现）。
本文是该模型的设计与规则说明；模型框架/契约/配置/权重边界见
[`../../README.md`](../../README.md)，公共日志/调试见
[`../../../common/README.md`](../../../common/README.md)，对局数据库设计见
[`../../../storage/README.md`](../../../storage/README.md)。

## 1. 定位与接受边界

- 定位为**简单、轻量、快速上线、用于数据采集/早期实战的基线模型**；
  不追求适配所有角色（阿德勒、达芙蒂尔等可不适配）。
- 核心原则是**所见即所得**：视野里看到的东西决定估价；视野外（没看到）的信息不足
  由玩家承担，不因真实仓库可能更大而强行修正。第一回合看到藏品都在 100 格以内，
  就按“这个仓库不大”估。
- 接受随机展示/揭示带来的抽样噪声；不专门做角色级观测偏差建模。
- 仅适配 `FieldBuff.GOLD_DOUBLE`（金色价值 ×2）；不接收场地/货箱输入；
  `buff` 由模型读取并解释，其余场地条件不做特殊适配。
- 单局内不更新权重；权重全局一套，不按场地/箱子分层。

## 2. 入口

```python
from nte_auction.models.valuation import SingleCellAverageModel

model = SingleCellAverageModel()  # 默认加载共用图鉴、权重表与预制配置
output = model.forward(model_input)
snapshot = model.config_snapshot()  # 装配时实际生效配置/参数/权重摘要的只读快照
```

可选依赖注入：`catalog`、`weights`、`config_dir`、`config_name`、`parameters`。
`forward` 接收 `EstimationModelInput`（`list[GridItem]` + `round` + `infos` + `buff` +
`system_estimate`），输出 `EstimationModelOutput`；配置切换只改变报告统计量，
不改变共享的 `distribution`。`config_snapshot()` 返回 `ModelSnapshot`（见 §4
“参数快照”），供 P5 `RunProvenance.valuation_model` 与 P6/P7 运行快照使用。

## 3. 计算流程

固定顺序实现为独立步骤/纯函数（`pipeline.analyze(...)` 返回每步中间结果）：

### 步骤 1：输入与情报整理

- 解析 `grid`、`infos`、`buff`、`system_estimate`、`round`；
  情报整理为 `NormalizedInfos`，同类/同键重复且冲突时取首次值并记录备注。
- 数值口径：`GOLD_DOUBLE` 下对候选图鉴价值做**金色 ×2**（模型内部统一使用有效价值
  `effective_item_value`）；游戏情报中金色总额/均价/9 格均价等**已是翻倍后数值**，
  模型不再二次乘。

### 步骤 2：特殊剥离（必须在普通候选 `filter_collection` 之前）

遍历输入 `list[GridItem]`，先分流特殊对象，不进入普通单格均价 `A_N/B_N`：

1. **已知 `item_id` 的特殊藏品**：从图鉴对象池取价值/格数，命中以下任一条件即剥离：
   - 有效价值 **> 1,000,000**；
   - 单格价值 **> 300,000**（`value > 300000 * cells`）；
   - 显式特殊身份清单（默认 `{1, 138}`：金锦鲤雕像、身份确认的 5×5
     “绝对是亲手钓的鱼”）。
   累加 `special_value` / `special_cells`。
2. **特殊情报命中的轮廓组**：若存在 `CellsAvg(n, value)` 情报，则轮廓格数等于 `n`
   的 GridItem（身份/品质未知时按 `shape.cells`；已知身份时按图鉴格数）整体分离为
   特殊组，不参与普通 A/B：
   - 组内每件默认用该 `CellsAvg` 的均价估值；已知身份但非高价值特殊件的条目按图鉴
     实际有效价值估值；组格数 = 件数 × n。
3. **剩余 `GridItem`** 组成 `normal_grid`，之后才调用候选筛选/加权。
4. 另检测情报推断特殊藏品（在 F2 单独计入并预留在 C_N 中）：默认规则
   `CellsAvg(9) > 260,423 ⇒ 仓库至少有一件夜光杯`（item_id=3，价值 16,800,000，9 格）；
   若该 item_id 已被直接观测到则跳过，不重复计入。

### 步骤 3：普通 GridItem 候选加权

对 `normal_grid` 中每个 `c`：

```text
M(c) = filter_collection(c)                  # 图鉴对象池候选
w_i  = 权重表.get(i.item_id)                 # 缺失默认 1
V(c) = Σ w_i * effective_value_i / Σ w_i     # 价值口径
S(c) = Σ w_i * cells_i / Σ w_i               # 轮廓/身份未知时加权；已知时退化为精确格数
A_N  = Σ V(c)
B_N  = Σ S(c)
```

- 普通观测候选为空时记为矛盾/跳过，不崩溃；同时记录候选数与权重摘要。
- 候选的各品质分摊贡献会被记录，用于后续 F2 品质情报修正。

### 步骤 4：总格数 `D` 与隐藏格数 `C_N`

- 有 `TotalCells` 情报时直接 `D = 公布值`（公布值小于已观测格数时记录矛盾，C_N 截 0）。
- 没有精确情报时，调用公共纯函数
  `nte_auction.models.total_cells.estimate_total_cells(select_last_grid_item(grid) 或 None)`：
  `None → 125`；中心行取 0 起始格坐标（已知轮廓 `pos.row + shape.rows / 2`，
  只有展示格 `display.row + 0.5`）；`floor(10 × 中心行)` 截到 1~250。
  这是近似值，不是精确公开情报。
- 内部还保留数据一致性下界：`已观测格数 = B_N + special_cells + inferred_cells`，
  `D = max(末件估算值, ceil(已观测格数))`，最后限制在 1~250；已观测格数超过 250
  记矛盾。末件估算低于已观测下界时记备注并按已观测下界处理。
- 旧的回合观测权重插值、TotalCount 推算 D、轮廓位置下界等确定性算法已移除；
  `TotalCount` 仍作为输入情报保留，但不再参与 D 估算。
- `C_N = max(0, D - B_N - special_cells - inferred_cells)`；
  特殊部分和推断预留格数不参与普通单格均价二次外推。

### 步骤 5：`F1`

```text
B_N > 0:  F1 = special_value + A_N + (A_N / B_N) * C_N
B_N = 0:  F1 = special_value + prior_per_cell_density * C_N   # 先验每格均价回退
```

- `B_N > D` 时 `C_N` 截断为 0（只保留已观测价值与特殊价值）。
- `F1` 本质是用已观测普通部分的每格均价线性外推隐藏普通格数。

### 步骤 6：`F2` 情报/约束修正（每项情报只使用一次）

当前已实现（核心 + 增量）：

- **`system_estimate` 下界保护**：`F2 = max(F1 + 推断特殊价值 + 隐藏修正, L)`；
  下界生效时输出分布也退化固定到 `L`。
- **`TotalCount`**：只保留基本矛盾校验（总件数小于已观测对象数时记
  `CONTRADICTORY`），不再参与 D 估算。
- **特殊情报组**：`CellsAvg(n)` 命中的轮廓组已按均价剥离；其隐藏层另按 n 格层修正（见下）。
- **品质总价/均价**：
  - `TierSum(q)`：隐藏 q 价值 `= max(0, 总额 - 已观测 q 价值)`；
  - `TierAvg(q)`：有 `TierCount(q)` 时用 `均价 × 总件数 - 已观测 q 价值`；
    否则用 `隐藏 q 格数 / 品质平均每件格数 × 均价`。
- **品质格数/件数**：
  - `TierCells(q)`：隐藏 q 格数 `= max(0, 总格数 - 已观测 q 格数)`；
  - `TierCount(q)`：隐藏 q 件数乘品质平均每件格数得到隐藏 q 格数；
  - `TierSetCount(qualities, n)`：组合总件数减已观测后，按组内品质先验权重质量拆分
    到各品质（已被单独品质约束覆盖的品质不重复处理）；
  - 无格数约束的剩余隐藏格按先验品质格数份额分配；约束冲突/总和超过 `C_N` 时按比例截断
    并记录原因；
  - 未指定总价/均价但指定了品质格数/件数的品质，使用该品质观测每格均价
    （无观测时用先验品质每格均价）。
- **`CellsAvg(n)` 隐藏层**：未受品质格数/总价约束的品质中，按该品质先验“n 格藏品格数份额”
  估计隐藏 n 格层格数，并把该部分密度替换为 `均价 / n`。
- **情报矛盾处理**：`TierSum`/`TierAvg`/`TierCells`/`TierCount` 等约束导致负值/超出时
  截断为 0、记录备注；存在硬矛盾时输出 `Reliability.CONTRADICTORY`。
- 未列出的场景（如更细的几何展示格约束）不在 v1 范围内，保留为后续增强。

### 步骤 7：输出与确定性分布

- 确定性蒙特卡洛近似生成 `ValueDistribution`（默认 2000 样本）：
  - 随机种子由整个输入派生（sha256，固定算法标识，**不包含配置名**）；
  - 每个普通 GridItem 按权重抽取候选，得到该样本的观测价值/格数；
  - `D` 已公布则固定；未公布时围绕新的末件点估计按高斯扰动抽样（仍保留
    `d_total_cells_std`，默认标准差 15，受已观测下界/250 限制）；
  - 隐藏部分按调整后的隐藏密度 × 样本隐藏格数抽样，并乘相对不确定性噪声
    （默认相对标准差 0.35，下限保护）；
  - 样本均值对齐到确定性 F2 估计（含 `system_estimate` 下界）。
- `known_value` = 输入中已揭盲身份（`item_id` 已知）藏品的有效价值之和（含 buff 倍率）；
  `unknown_expected_value = max(0, distribution.mean - known_value)`。
- 对外不再由估价模型输出必填的 `grid_total_estimate`；总格数由框架的
  `estimate_total_cells` / 精确 `TotalCells` 统一提供。模型内部仍用 D 做隐藏格外推。
- `price_estimate` 按配置报告统计量（`standard`=均值、`conservative`=P25、
  `aggressive`=P75），按配置 bounds 与全局硬边界截断；配置切换不改变 `distribution`。
- 真实模型正常返回 `Reliability.OK`，硬矛盾返回 `CONTRADICTORY`，不返回
  `NOT_IMPLEMENTED`；`reason` 给出 `A_N/B_N/special/D/C_N/F1/F2`、修正项与备注。
- 调试轨迹通过 `DebugTrace` 输出逐步事件：
  `valuation.sca.special_strip`、`.normal`、`.total_cells`、`.f1`、`.f2`、`.distribution`。

## 4. 权重与可调参数

### 权重资源

`resources/models/valuation/single_cell_average/weights.json`：

- 格式：JSON 对象 `{ "item_id": weight }`（字符串 id → 正数权重）；
  **缺失的 item_id 默认权重为 1**；
- 独立只读权重表 `WeightTable` 在模型构造时加载一次，不写入 `CatalogItem`；
- 当前随包的初始权重由旧版先验粗校准生成：品质档权重 白/绿/蓝/紫=1、金=0.6、
  红=0.85，档内均分，价值 ≥500 万的藏品 ×0.011；便于无历史数据时启动。
- 后续可用数据库统计的 `real_grid` 出现次数更新/替换该资源内容；用户也可直接按经验
  替换 `weights.json` 作为预置权重。
- **规范摘要 `WeightTable.digest_sha256()`**（公开只读，供快照与 P6/P7 顶层
  `RunProvenance.weights_digest` 复算同一值）：
  1. 取当前表中**显式存储**的权重项 `sorted(self._weights.items())`（按 `item_id`
     升序的 `[item_id, weight]` 对数组；缺失项默认 1 不入表、不进摘要，权重已在
     构造时规范为有限正 `float`）；例如 `{10: 1.25, 3: 0.5, 1: 2.0}` 排序后为
     `[[1,2.0],[3,0.5],[10,1.25]]`；
  2. `json.dumps(items, separators=(",", ":"), ensure_ascii=False)` 紧凑编码为
     JSON 字符串，再按 UTF-8 取字节并计算 SHA-256，输出 64 位小写 hexdigest。
  与插入顺序/文件路径/时间戳无关：内容相同则摘要相同，权重值或集合变化则摘要变化。
  快照只保存 `weights_digest` 与显式项数 `weights_count = len(weight_table)`，
  **不回放裸权重**；复盘/重放需对应同一权重资源版本（`weights.json`）。

### `SingleCellAverageParameters` 默认值

| 参数 | 默认值 |
|---|---|
| `special_value_threshold` | 1,000,000（严格大于） |
| `special_per_cell_threshold` | 300,000（严格大于） |
| `explicit_special_item_ids` | `{1, 138}` |
| `inference_rules` | `CellsAvg(9) > 260,423 ⇒ item_id=3 夜光杯` |
| `mc_samples` | 2000 |
| `d_total_cells_std` | 15.0（保留：围绕新 D 点估计做 MC 不确定性采样） |
| `hidden_relative_std` | 0.35 |

### 参数快照 `config_snapshot()`

`SingleCellAverageModel.config_snapshot()` 返回 `ModelSnapshot`：`model_id="single_cell_average"`，
`config_name` 为当前激活 `ValuationConfig.name`；参数取自锁内读取的
**当前激活配置**（`_active_config`）与构造时注入的**实际** `_parameters`、`_weights`
（不是默认值）。无激活配置时与 `forward` 一样抛 `ConfigError`，不返回空快照。
固定顺序/名称/类型如下（`i` 从 0 开始；默认 1 条规则共 **19** 项，N 条规则共
**15 + 4N** 项，无规则时 `inference_rule_count=0` 且没有 `inference_rules.*` 项）：

| 顺序 | 参数名 | `ParameterKind` | 取值 |
|---|---|---|---|
| 1 | `config_schema_version` | `INT` | `config.schema_version` |
| 2 | `point_estimator` | `STRING` | `config.report.point_estimator.value`（`mean` / `quantile`） |
| 3 | `report_quantile` | `FLOAT` | `config.report.quantile` |
| 4 | `bounds_min_estimate` | `INT` | `config.bounds.min_estimate` |
| 5 | `bounds_max_estimate` | `INT` | `config.bounds.max_estimate` |
| 6 | `calibration_version` | `STRING` | `config.prior.calibration_version` |
| 7 | `special_value_threshold` | `INT` | `parameters.special_value_threshold` |
| 8 | `special_per_cell_threshold` | `INT` | `parameters.special_per_cell_threshold` |
| 9 | `explicit_special_item_ids` | `INT_TUPLE` | `tuple(sorted(parameters.explicit_special_item_ids))`（升序，空集合→`()`） |
| 10 | `inference_rule_count` | `INT` | `len(parameters.inference_rules)` |
| 规则展开（i=0..N-1） | `inference_rules.{i}.cells` | `INT` | `rule.cells` |
| 同上 | `inference_rules.{i}.avg_threshold` | `INT` | `rule.avg_threshold` |
| 同上 | `inference_rules.{i}.inferred_item_id` | `INT` | `rule.inferred_item_id` |
| 同上 | `inference_rules.{i}.description` | `STRING` | `rule.description`（完整保留，不截断） |
| 规则之后 | `mc_samples` | `INT` | `parameters.mc_samples` |
| 同上 | `d_total_cells_std` | `FLOAT` | `parameters.d_total_cells_std` |
| 同上 | `hidden_relative_std` | `FLOAT` | `parameters.hidden_relative_std` |
| 同上 | `weights_digest` | `STRING` | `weights.digest_sha256()`（64 位小写 hex，算法见上） |
| 最后 | `weights_count` | `INT` | `len(weights)`（显式权重项数） |

```python
from nte_auction.models.valuation import SingleCellAverageModel
from nte_auction.models.valuation.single_cell_average import (
    SingleCellAverageParameters,
    WeightTable,
)

model = SingleCellAverageModel(
    parameters=SingleCellAverageParameters(
        hidden_relative_std=0.25,
        inference_rules=(),  # 无推断规则：15 项快照
    )
)
snapshot = model.config_snapshot()
assert snapshot.model_id == "single_cell_average"
assert snapshot.config_name == "standard"
assert len(snapshot.parameters) == 15
by_name = {parameter.name: parameter for parameter in snapshot.parameters}
assert by_name["point_estimator"].string_value == "mean"
assert by_name["report_quantile"].float_value == 0.5
assert by_name["hidden_relative_std"].float_value == 0.25
assert by_name["inference_rule_count"].int_value == 0
assert by_name["weights_digest"].string_value == WeightTable.load_default().digest_sha256()
assert by_name["weights_count"].int_value == 227

model.config_apply("aggressive")
switched = model.config_snapshot()
assert switched.config_name == "aggressive"
assert {p.name: p for p in switched.parameters}["point_estimator"].string_value == "quantile"
assert {p.name: p for p in switched.parameters}["report_quantile"].float_value == 0.75
```

- 约定：`config_name` 只在顶层，不重复进参数；`display_name` / `description` /
  `source` 不参与算法，不进入快照；`config_apply` 后再次调用反映新激活配置；
  参数不丢 0、空 tuple 与长中文描述（`description` 原样保存）。
- 只读：快照不可变、可哈希；确定性、无副作用、不读屏、不做 IO（不写日志/trace）；
  每次调用返回新对象，调用方不得依赖 `is`。重复调用及在 `forward` 前后调用不改变
  估价结果。
- 权重只保存摘要与数量，不保存裸权重表；复盘/重放需对应同一权重资源版本。
  P6/P7 顶层 `RunProvenance.weights_digest` 应复算并写入与快照 `weights_digest`
  相同的值（`WeightTable.digest_sha256()`）。

## 5. 文件与测试

| 文件 | 职责 |
|---|---|
| `weights.py` | 独立只读权重表 `WeightTable`（缺失默认 1、正数校验）与 `digest_sha256()` 规范摘要 |
| `parameters.py` | 特殊阈值/显式清单/推断规则/MC 参数 dataclass |
| `infos.py` | 步骤 1：整理多态 `InfoObservation`，记录重复冲突 |
| `special.py` | 步骤 2：特殊藏品/轮廓组剥离与情报推断特殊藏品 |
| `normal.py` | 步骤 3：普通候选 `filter_collection` 加权，汇总 `A_N`/`B_N` |
| `statistics.py` | 先验统计与观测品质统计 |
| `steps.py` | 步骤 4~6：`D`/`C_N`、`F1`、`F2` 全部情报修正 |
| `distribution.py` | 步骤 7：输入种子确定性 MC 分布摘要 |
| `pipeline.py` | `analyze(...)` 分步纯函数管线与全部中间结果 |
| `model.py` | `SingleCellAverageModel`：配置切换、日志、调试轨迹、输出组装、`config_snapshot()` 参数/权重摘要快照 |

测试：`tests/test_single_cell_average.py`，覆盖权重/默认值、`filter_collection`
各字段筛选、特殊剥离顺序与 9 格组、A_N/B_N/D/C_N/F1/F2 手工算例、
末件估算与已观测下界、GOLD_DOUBLE、B_N=0/B_N>D、`system_estimate` 下界、
各 Tier*/CellsAvg 修正、输出截断、配置同分布、确定性复现与 DebugTrace。
参数快照（默认 `standard` 精确值/顺序/kind、配置切换、自定义参数/多条推断规则/
空显式特殊清单/边界值/长中文描述、自定义权重摘要与排序无关性、无配置抛
`ConfigError`、不可变与 forward 不受影响）见 `tests/test_valuation_snapshot.py`；
其中也覆盖 `PlaceholderEstimationModel` 与 `EstimationModel` 抽象约束。

```bash
PYTHONPATH=src python3 -m unittest tests.test_valuation_snapshot tests.test_framework tests.test_single_cell_average -q
```

## 6. 已知近似与后续

- 不建模轮廓/展示格几何约束（`display` 位置等保留为后续增强）；不追求所有角色适配。
- 随机揭示的重复抽样噪声、视野运气误差接受为基线模型固有误差。
- 真实数据积累（≥50 局，见 [`../../../storage/README.md`](../../../storage/README.md)）
  后校准权重、隐藏密度与 `d_total_cells_std`，并回测总格数近似/F1/F2 误差与分位覆盖；之后再进入长期
  「结构化贝叶斯拆分 + 条件推断」模型。

## 7. 参考图鉴/规则事实

- 图鉴 227 件，品质件数：白 20、绿 30、蓝 40、紫 50、金 51、红 36。
- 9 格藏品共 9 件；高于一簇幽火（260,423）的 9 格藏品只有夜光杯（16,800,000）；
  `5×5` 的“绝对是亲手钓的鱼” id=138，价值 9,952，25 格。
- 规则 §5.4：先定 24~40 件，逐件独立有放回抽取，贪婪左上摆放；
  §5.1：总占格通常 60~140 格（中位约 110）；
  §5.5：总价值均值约 120 万、中位约 110 万；§6.2：`system_estimate` 是已知信息下
  最低价值总和（下界，金色加倍按倍率结算）。
