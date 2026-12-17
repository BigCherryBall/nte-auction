# 单格均价估价模型

实现 `EstimationModel` 契约的单格均价基线模型（Phase B 已实现）。
评估与设计讨论见：`docs/单格均价模型评估.md`。

## 入口

```python
from nte_auction.models.valuation import SingleCellAverageModel

model = SingleCellAverageModel()  # 默认加载共用图鉴、权重表与预制配置
output = model.forward(model_input)
```

可选依赖注入：`catalog`、`weights`、`config_dir`、`config_name`、`parameters`。

## 文件与步骤

| 文件 | 职责 |
|---|---|
| `weights.py` | 独立只读权重表 `WeightTable`（缺失默认 1，正数校验） |
| `parameters.py` | 可注入规则参数：特殊剥离阈值、显式特殊身份、推断规则、D 先验、MC 参数 |
| `infos.py` | 步骤 1：整理多态 `InfoObservation`，记录重复冲突 |
| `special.py` | 步骤 2：特殊藏品/轮廓组剥离（在普通候选过滤前）；情报推断特殊藏品 |
| `normal.py` | 步骤 3：普通 `GridItem` 经 `filter_collection` 候选加权，汇总 `A_N` / `B_N` |
| `statistics.py` | 图鉴 + 权重派生的先验统计、观测品质统计类型 |
| `steps.py` | 步骤 4~6：`D`/`C_N`、`F1`、`F2` 情报修正（TierSum/TierAvg、TierCells/TierCount/TierSetCount、CellsAvg、`system_estimate` 下界） |
| `distribution.py` | 步骤 7：输入派生固定种子的确定性蒙特卡洛分布摘要 |
| `pipeline.py` | `analyze(...)` 分步纯函数管线与全部中间结果 |
| `model.py` | `SingleCellAverageModel`：配置切换、日志、调试轨迹与输出组装 |

## 权重资源

`resources/models/valuation/single_cell_average/weights.json`：

- 格式：JSON 对象 `{ "item_id": weight }`；值为正数，缺失 item_id 默认权重 1；
- 权重表独立于 `CatalogItem` 对象池，模型构造时加载一次；
- 当前随包的初始权重由旧版先验粗校准（品质档权重 白/绿/蓝/紫=1、金=0.6、红=0.85，档内均分，≥500 万藏品 ×0.011）生成，便于无历史数据时启动；用户可直接替换此资源内容作为经验预置权重。
