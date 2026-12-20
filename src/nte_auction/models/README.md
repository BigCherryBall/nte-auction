# 模型架构、共享契约与估价模型框架

本目录是模型公共层、估价模型与出价模型的代码位置，本文沉淀**框架/命名/类型/
对象池/共享契约/配置/权重边界/后续模型方向**等关键约定；出价模型细节见其模块文档。

相关文档：

- 公共基础设施（资源/日志/调试）：[`../common/README.md`](../common/README.md)
- 单格均价基线模型：[`valuation/single_cell_average/README.md`](valuation/single_cell_average/README.md)
- 出价模型公共规范：[`bidding/README.md`](bidding/README.md)
- 第一版出价模型 `simple_linear`：[`bidding/simple_linear/README.md`](bidding/simple_linear/README.md)
- 对局数据持久化（SQLite，已实现）：[`../storage/README.md`](../storage/README.md)
- 规则与代码规范：[`docs/游戏规则.md`](../../../docs/游戏规则.md)、[`docs/代码规范.md`](../../../docs/代码规范.md)

## 1. 职责与分层

- **框架只收集观测，模型负责解释**：网格输入为截至当前回合的完整累计快照
  `list[GridItem]` + `infos` + `round` + `buff` + 可选 `system_estimate`；
  不记录 `reveal_events`/来源事件流。
- **估价模型与出价模型分离**：估价模型只依赖自己的信息；出价模型只消费估价输出
  （`ValueDistribution` 与透传字段）与公开历史，不反向依赖估价模型内部状态。
- **纯函数/无在线训练**：`forward` 不修改隐藏对局状态，同一完整输入应得到相同输出；
  参数在局外离线校准，不在单局内更新。
- **模块边界与依赖方向**：
  - `common`：包内资源定位、日志、调试轨迹；不依赖任何业务模型；
  - `models/`：`base.py`（ForwardModel/BaseModel）、`contracts.py`（共享 FieldBuff/
    回合范围/回合系数）、`geometry.py`（GridPos/GridShape/网格常量）、
    `catalog.py`（共用图鉴：枚举/CatalogItem/CatalogView/JsonCatalog）、
    `snapshot.py`（模型只读参数快照，估价/出价模型共用：`ParameterKind`/
    `ModelParameter`/`ModelSnapshot`）；
  - `models/valuation/`：`contracts.py`（GridItem/InfoObservation/输入输出/枚举）、
    `config.py`、`model.py`（EstimationModel/PlaceholderEstimationModel，含
    `config_snapshot`）、`single_cell_average/`（单格均价基线模型，含参数快照与
    权重摘要）；
  - `models/bidding/`：出价模型公共层（共享契约、`BiddingModel` 抽象基类、通用
    `BudgetRule`/`ValueView`）；`bidding/simple_linear/`：第一版 `simple_linear`
    出价模型（设置、对手 H 场景、候选/选择、退出建议、异常兜底；实现 `forward`
    与 `config_snapshot`）；
  - `perception/`（眼睛）、`agent/`（手）、`ui/`、`adapter/`（感知/记录 ↔ 模型输入）
    只通过 `models` 的公开契约交互；`storage/` 独立负责对局数据持久化；
  - `models` 只依赖标准库与 `common`；旧 `auction/`、旧感知/应用代码已清理，
    仅在 git 历史中保留。
- **当前边界**：估价模型只适配 `FieldBuff.GOLD_DOUBLE`（金色 ×2）；当前
  `simple_linear` 出价模型只区分 `DARK` 与正常局（其余 buff 走同一正常局逻辑，
  预算修正可调）；不接收场地/货箱输入，`buff` 是整场游戏级观测，框架只收集、
  模型解释；其他角色/场地能力不做专门适配。
- **避免过度设计**：候选筛选不做复杂冲突校验；不因“D 是估计值/权重是预置的”额外降级；
  预置权重是正式默认输入。

## 2. 命名与核心类型

| 概念 | 名称 | 说明 |
|---|---|---|
| 藏品（通用词） | `Item` | 统一英文用词，不再用 Collection 表示单个藏品 |
| 网格中的可见藏品观测 | `GridItem` | 替代旧 `Collection`；模型输入网格元素 |
| 图鉴藏品 / 图鉴条目 | `CatalogItem` | 完整静态定义，对象池元素；**不含权重字段** |
| 藏品编号 / 类型 | `item_id` / `item_type` / `ItemType` | 与 Item 统一 |
| 估计模型输入/输出 | `EstimationModelInput` / `EstimationModelOutput` | 替代旧 NteAuctionModel* |
| 估计模型抽象基类/占位实现 | `EstimationModel` / `PlaceholderEstimationModel` | 占位实现只打通框架链路 |
| 图鉴候选筛选接口 | `filter_collection(grid_item) -> list[CatalogItem]` | 模型侧唯一图鉴查询入口 |

### 2.1 二维信息类型（方案 B）

位置、展示格与轮廓统一使用冻结 dataclass，而不是拆成多个 int 值或裸元组：

```python
@dataclass(frozen=True, slots=True)
class GridPos:      # 网格坐标
    row: int        # 0..24
    col: int        # 0..9

@dataclass(frozen=True, slots=True)
class GridShape:    # 轮廓尺寸
    rows: int       # 1..5
    cols: int       # 1..5
    @property
    def cells(self) -> int: ...
```

- 采用原因：类型安全、字段名自解释（row/col、rows/cols 不易混淆）、构造即校验、
  与 `CatalogItem.shape` 复用同一类型、不可变可哈希；
- 不使用拆散 int（字段多/哨兵多）、裸元组（丢失语义/无校验）或通用二维对（丢校验语义）。

### 2.2 网格观测 `GridItem`

```python
@dataclass(frozen=True, slots=True)
class GridItem:
    pos: GridPos | None = None          # 轮廓已知时左上角坐标
    display: GridPos | None = None      # 轮廓未知时展示格坐标
    item_id: int = UNKNOWN_ITEM_ID      # 0 表示未知；已知时为正整数
    value: int = UNKNOWN_VALUE          # 0 表示未知；统一为 value（不用 price）
    quality: Quality = Quality.UNKNOWN
    shape: GridShape | None = None      # 轮廓未知为 None
    item_type: ItemType = ItemType.UNKNOWN
```

- 一个 `GridItem` 是玩家在网格看到的一个独立展示对象，**唯一对应一件藏品**；
  对外模型输入使用稀疏 `list[GridItem]`，25×10 占用图仅由模型/显示内部派生。
- `value` 表示网格观测到的藏品价格（如黑羽价值标签）：要么未知（`UNKNOWN_VALUE=0`），
  要么等于图鉴 `CatalogItem.value`；与 `CatalogItem.value` 统一命名。
  黑羽价值标签由适配器读取后填入 `value`，通过 `filter_collection` 按价值筛选
  （重复价值返回全部候选，由权重加权处理）。
- 合法状态（构造时校验）：
  - 轮廓已知：`pos` 与 `shape` 同时非 `None`，`display is None`，轮廓不越界；
  - 轮廓未知：`pos`/`shape` 为 `None`，`display` 必须有效（网格内）；
  - 至少有一条已知属性（`item_id`/`value`/`quality`/`shape`/`item_type` 任一非未知）。
- 展示格（品质彩格/价值标签）是真实藏品轮廓内**均匀随机的一格**；同一藏品重复揭示
  仍是同一个展示格，因此一个 `GridItem` 只有一个展示格。
- 同一 `item_id` 可在不同位置/展示格出现多次（多件同种藏品）；同一位置只能有一件。
- `Quality`：白色/绿色/蓝色/紫色/金色/红色 + `UNKNOWN`；
  `ItemType`：古董类/宝石类/科技类/食品类/日用品/异常残留物 + `UNKNOWN`；
  `item_type` 保留（后续浔等技能），未知用枚举 `UNKNOWN`。
- 引用类型缺失统一用 `None`（`GridShape`/`GridPos` 是 dataclass 引用类型），
  不把轮廓/坐标拆成多个 int 或使用 `UNKNOWN_*` int 哨兵。
- `GridItem` 是零散观测；`CatalogItem` 是完整静态定义。**两者不采用继承关系**，
  继承会导致未知字段/LSP 与复制字段问题；统一通过图鉴筛选关联候选。

### 2.3 共用图鉴对象池与筛选

- 数据文件：`src/nte_auction/resources/models/catalog.json`（随包资源），结构：

  ```json
  {
    "schema_version": 1,
    "items": [
      {
        "id": 1,
        "name": "金锦鲤雕像",
        "value": 22668888,
        "quality": "红色",
        "item_type": "异常残留物",
        "shape": [4, 4]
      }
    ]
  }
  ```

  `shape` 为 `[rows, cols]`（1..5）。`CatalogItem(item_id, name, value, quality,
  item_type, shape)` 要求 quality/item_type 不能是 `UNKNOWN`。
- **稳定编号规则**：`item_id`（JSON 字段名 `id`）由项目分配、跨版本不变；
  新增藏品只能追加新编号，不得复用/重排旧编号；当前 227 件编号 1..227
  按 `藏品大全.txt` 顺序生成。
- 当前统计：227 件、20 种有藏品的形状、214 个唯一价值、10 组重复价值；
  完整轮廓全集 `ALL_GRID_SHAPES` 为 1..5 × 1..5 的 25 种（其余 5 种暂无藏品）。
  （例如 29977 对应 2 件藏品；重复价值均为低价值藏品）。
- `JsonCatalog` 只保存不可变 `CatalogItem` 对象池：每件藏品加载时创建唯一对象；
  所有筛选返回池中同一对象引用。默认加载 `JsonCatalog.load_default()`；
  测试可注入小型自定义图鉴对象池。
- 模型侧唯一接口：

  ```python
  filter_collection(grid_item: GridItem) -> list[CatalogItem]
  ```

  按 `GridItem` 已知的 `item_id` / `value` / `quality` / `shape` / `item_type`
  过滤对象池，按图鉴顺序返回候选列表；`item_id` 已知时候选为单元素；
  重复价值返回全部匹配候选（由权重加权处理），不再“取第一个匹配”。
- 不再保留 `find_by_value`、`get`、`find_by_name`、`all_items` 等分散查询接口；
  加载器内部索引仅用于构造对象池与实现筛选。

## 3. 输入输出契约

模块：`nte_auction.models.valuation.contracts`。

### 3.1 `InfoObservation`

所有数值/计数类情报使用多态子类，均带 `is_public: bool`（是否公开；模型当前可暂不使用，
预留给未来对手/读心）；新道具/新情报通过新增子类扩展，不改输入顶层字段：

| 类 | 负载 | 含义 |
|---|---|---|
| `TotalCount` | `n` | 本局总件数 |
| `TierCount` | `quality, n` | 某品质件数 |
| `TierSetCount` | `qualities: tuple[Quality, ...], n` | 品质组合计件数（如紫+金+红） |
| `TotalCells` | `n`（0..250） | 本局总占格数 |
| `TierCells` | `quality, n` | 某品质占格数 |
| `TierSum` | `quality, value` | 某品质总额 |
| `TierAvg` | `quality, value` | 某品质均价（去尾整数） |
| `CellsAvg` | `cells, value` | n 格藏品均价（如 2 格/9 格，去尾整数） |

语义约定：触发「加倍！！！」时，游戏显示的「金色均价/总金额」**已经是翻倍后的值**，
模型不再二次乘。

### 3.2 场地 Buff 与系统估价

- `FieldBuff`：`标准对局 / 天黑了 / 一首情报 / 加倍！ / 加倍！！！ / 闪耀之心 / 福利多多`。
  定义已下沉到共享契约 `nte_auction.models.contracts`（与 `MIN_ROUND=1`、
  `MAX_ROUND=6`、`ROUND_FACTORS` 同处），估价契约继续导出同名对象以保持兼容。
  场地 buff 是整场游戏级观测，放在模型输入顶层（不另设 `ValueContext`/`gold_doubled`，
  也不是某个 `GridItem` 的字段）；框架只负责记录，具体含义（如「加倍！！！」=
  金色价值 ×2）由模型内部处理。
- `system_estimate: int`：游戏右上角「当前估价」读数；未提供用
  `UNKNOWN_SYSTEM_ESTIMATE = 0`。0 按“未提供/不可用”处理，不参与下界计算；
  只用于校验/下界，不重复计证据。

### 3.3 输入 `EstimationModelInput`

```python
EstimationModelInput(
    grid: list[GridItem],              # 当前完整网格观测（累计快照，按位置排序）
    round: int,                          # 当前回合序号，范围 [1, 6]；R6 沿用 R5 处理
    infos: list[InfoObservation] = [],   # 数值/计数/情报观测
    buff: FieldBuff = FieldBuff.STANDARD, # 场地 Buff（整场游戏级）
    system_estimate: int = UNKNOWN_SYSTEM_ESTIMATE,  # 可选；0 表示未提供
)
```

- **快照语义**：`forward` 每次接收截至当前回合的完整累计信息，不是只传本轮增量。
- `round` 是当前回合序号，供模型做回合相关处理；统一的总格数近似不再使用回合权重。
- `grid` 的位置锚点：轮廓已知用 `pos`，否则用 `display`。总格数接口用公共
  `select_last_grid_item(grid)` 按锚点取位置末件，不依赖列表顺序；这不等同于真实生成顺序。
- **R6**：全局回合范围统一为 `[1, 6]`（`MIN_ROUND`/`MAX_ROUND`）；单格均价模型的回合
  专用权重逻辑已随旧总格数估计移除。
- **不包含** `reveal_events`/来源事件流；状态级观测模型仅使用最终累计状态。

### 3.4 输出 `EstimationModelOutput`

```python
EstimationModelOutput(
    price_estimate: int,            # 当前档位点估计；硬截断 [MIN_PRICE_ESTIMATE, MAX_PRICE_ESTIMATE]
    distribution: ValueDistribution,# mean/p10/p25/p50/p75/p90（非负整数、分位数单调）
    point_method: str,              # 如 "mean" / "quantile(0.25)"
    config_name: str,               # 当前配置名
    known_value: int,               # 已揭盲身份藏品的确定价值（含 buff 倍率）
    unknown_expected_value: int,    # 未知/隐藏部分的后验期望（非负）
    reliability: Reliability,       # OK / DEGRADED / CONTRADICTORY / NOT_IMPLEMENTED
    reason: str = "",               # 关键步骤/修正/备注
)
```

- 标准档 `price_estimate` = 后验均值；同一后验下不同配置只改报告统计量与 `config_name`，
  不改 `distribution`。分布摘要保留原始后验信息，`price_estimate` 才做硬截断。
- `Reliability.NOT_IMPLEMENTED` 只用于占位模型，真实模型不得返回它；
  正常模型用 `OK`，硬矛盾用 `CONTRADICTORY`（不因估计值/预置权重降级）。

### 3.5 总格数统一估算

- 模块：`nte_auction.models.total_cells`：
  `select_last_grid_item(grid: Sequence[GridItem]) -> GridItem | None` 按位置锚点取末件；
  `estimate_total_cells(last_item: GridItem | None) -> int` 估算总格数。
- 输入为位置末件；`None` 返回经验值 125。
- 中心行按 0 起始的单元格坐标：轮廓已知 `pos.row + shape.rows / 2`，否则
  `display.row + 0.5`；返回 `floor(10 × 中心行)` 并限制在 `[1, 250]`。
- 这是近似值，不是精确公开情报。有 `TotalCells` 情报时一律优先取精确值。
- 框架在条件判断、退出判断和 `BiddingModelInput.grid_total_estimate` 等位置使用
  该结果；`EstimationModelOutput` 不再承担必填的总格数字段。模型内部需要时可调用
  该公共接口，也可自行实现。
- 单格均价模型的内部 D 同样使用该点估计，并保留 `d_total_cells_std` 的不确定性
  采样（围绕新 D，精确公布时固定），D 不小于已观测格数。

## 4. 权重、模型接口与配置

### 4.1 权重边界

- **权重独立成表**，不放进 `CatalogItem`：权重是动态校准数据（预置/数据库统计更新），
  图鉴对象池要求不可变、可共享、线程安全；更新权重不应重建图鉴对象池。
- 权重表由模型构造时加载一次为内存字典，查找 O(1)；当前**全局一套**权重，
  不按场地/箱子分层；模型输入也不包含场地/箱子。
- 预置权重文件格式：JSON 对象 `{ "item_id": weight }`，缺失项默认权重 1；
  初始权重复用旧版先验粗校准，用户可直接替换资源内容。
- 单格均价模型权重资源：`resources/models/valuation/single_cell_average/weights.json`。
- **权重摘要**：`WeightTable.digest_sha256()` 对显式权重映射按 `item_id` 升序编码为
  紧凑 JSON（`json.dumps(sorted(items), separators=(",", ":"), ensure_ascii=False)`，
  UTF-8）后取 SHA-256，输出 64 位小写 hex；与插入顺序、文件路径、时间戳无关。
  单格均价快照保存该摘要与显式项数（`weights_count`），**不回放裸权重**；P6/P7
  顶层 `RunProvenance.weights_digest` 必须与模型快照的 `weights_digest` 一致，
  复盘/重放需对应同一权重资源版本（算法与示例见
  [`valuation/single_cell_average/README.md`](valuation/single_cell_average/README.md)）。

### 4.2 模型接口

模块：`nte_auction.models.base.ForwardModel` / `BaseModel`、
`nte_auction.models.valuation.model.EstimationModel`、
`nte_auction.models.bidding.base.BiddingModel`、
`nte_auction.models.bidding.simple_linear.model.SimpleLinearBiddingModel`。

```python
class ForwardModel(ABC, Generic[ModelInputT, ModelOutputT]):
    def forward(self, model_input: ModelInputT) -> ModelOutputT: ...

class BaseModel(ForwardModel[ModelInputT, ModelOutputT], ABC):
    def config_apply(self, config_name: str) -> None: ...
    def config_list(self) -> list[str]: ...

class EstimationModel(BaseModel[EstimationModelInput, EstimationModelOutput], ABC):
    def forward(self, model_input: EstimationModelInput) -> EstimationModelOutput: ...
    def config_apply(self, config_name: str) -> None: ...
    def config_list(self) -> list[str]: ...
    def config_snapshot(self) -> ModelSnapshot: ...

class BiddingModel(ForwardModel[BiddingModelInput, BiddingModelOutput], ABC):
    def config_snapshot(self) -> ModelSnapshot: ...

class SimpleLinearBiddingModel(BiddingModel):
    def forward(self, model_input: BiddingModelInput) -> BiddingModelOutput: ...
    def config_snapshot(self) -> ModelSnapshot: ...

class SingleCellAverageModel(EstimationModel):
    def config_snapshot(self) -> ModelSnapshot: ...
```

框架约定：

- **无参构造可用**：估价模型默认加载共用图鉴/权重与默认配置；为测试/打包允许可选注入
  `catalog` / `weights` / `config_dir` / `config_name` / `parameters`。
- **公平/纯函数**：`forward` 不修改隐藏对局状态；同一完整输入产生相同输出；
  模型持有只读图鉴/配置/权重。
- **配置切换**：`config_apply(config_name)` 按名称切换；名称不存在抛 `ConfigError`；
  不接收路径；不支持用户自定义配置目录。
- **`config_list()`**：返回排序后的预制配置名；配置目录不可读/默认配置缺失导致没有
  可用配置时返回 `[]`，此时 `forward` 抛 `ConfigError`。
- **线程安全**：配置切换、`forward` 与 `config_snapshot` 的读取由锁保护，配置快照
  不可变。
- **估价模型参数快照**：`EstimationModel` 在 `forward` / `config_apply` /
  `config_list` 之外要求实现 `config_snapshot() -> ModelSnapshot`；
  `PlaceholderEstimationModel` 与 `SingleCellAverageModel` 均返回当前激活配置的
  只读快照——`model_id` 分别为 `placeholder_estimation` / `single_cell_average`，
  `config_name` 为激活配置名，`parameters` 取自实际配置/参数/权重。没有可用配置
  时抛 `ConfigError`，不返回空快照。用途：P5 `RunProvenance.valuation_model` 与
  P6/P7 运行快照；`SingleCellAverageModel` 的 `inference_rules` 按原顺序展开为
  扁平参数，权重只记录 `weights_digest`（同 `WeightTable.digest_sha256()`）与
  `weights_count`，不是裸权重表。完整字段映射见
  [`valuation/single_cell_average/README.md`](valuation/single_cell_average/README.md)。
- **出价模型接口**：公共抽象基类 `BiddingModel` 继承 `ForwardModel`，要求实现
  `forward` 与 `config_snapshot() -> ModelSnapshot`，不提供 `config_apply` /
  `config_list`；参数通过构造时的只读设置注入。`config_snapshot` 返回模型装配时
  实际生效的只读参数快照，用于 P5 历史库与 P6/P7 运行快照；快照契约
  （`ParameterKind` / `ModelParameter` / `ModelSnapshot`）位于 `models/snapshot.py`，
  从 `nte_auction.models` 与 `nte_auction.models.bidding` 均可导入。共享契约、通用
  预算与价值视图见 [`bidding/README.md`](bidding/README.md)；具体模型在
  `bidding/<model_name>/`，当前 `simple_linear` 通过只读 `SimpleLinearSettings`
  注入参数，详见
  [`bidding/simple_linear/README.md`](bidding/simple_linear/README.md)。

占位实现 `PlaceholderEstimationModel`：汇总已知身份藏品价值（金色 buff 由模型读取
`buff` 后处理）；`distribution` 为已知价值退化分布，`unknown_expected_value=0`；
`reliability=NOT_IMPLEMENTED`；只用于打通框架/配置/日志/调试链路，不是真实估值结果。

### 4.3 配置规范

- 位置：`src/nte_auction/resources/models/valuation/configs/*.json`；
- 名称：`standard`（默认，报告均值）、`conservative`（P25 占位）、`aggressive`（P75 占位）；
- 字段示例：

  ```json
  {
    "schema_version": 1,
    "name": "standard",
    "display_name": "标准型",
    "description": "标准型：报告后验均值（全部藏品条件期望总价值）。",
    "report": {"point_estimator": "mean", "quantile": 0.5},
    "bounds": {"min_estimate": 1314, "max_estimate": 50000000},
    "prior": {"calibration_version": "pending_data"}
  }
  ```

- `point_estimator` 支持 `mean` / `quantile`；`quantile ∈ [0,1]`；
  保守/激进阈值当前为占位值（0.25/0.75），后续实战调整。
- `bounds` 必须在全局硬边界 `[MIN_PRICE_ESTIMATE, MAX_PRICE_ESTIMATE]` 内且 `min <= max`
  （当前 `MIN_PRICE_ESTIMATE=1314`，`MAX_PRICE_ESTIMATE=50_000_000`）。
- 所有档位共享同一后验分布；切换配置不改变 `distribution`。
- 配置 JSON 解析/校验失败抛 `ConfigError`；加载器跳过损坏/重名配置并记录警告。

### 4.4 日志与调试

公共日志与 `DebugTrace`（ContextVar 传递、JSONL 落盘）能力见
[`../common/README.md`](../common/README.md)。模型约定：
`valuation.forward.start/finish`、`model.config.apply` 以及具体模型的步骤类别
（如单格均价 `valuation.sca.*`）；出价模型使用 `bidding.forward.start/finish`、
`bidding.context`、`bidding.budget`、`bidding.opponent`、`bidding.candidates`、
`bidding.select`、`bidding.exit`、`bidding.fallback`；关键异常/矛盾使用
`WARNING/ERROR` 级别。

## 5. 后续结构化贝叶斯模型方向与抽样似然（待数据）

当前单格均价模型是简单基线；长期模型方向为**结构化贝叶斯拆分 + 条件推断**，
不是神经网络式堆训练集：知识主要来自规则、图鉴与生成模型（按先验刷件数/权重、
贪婪左上落位、金色 ×2 等），真实数据用于先验校准、验证与回测；合成数据可按先验 +
规则大量生成用于算法开发与测试。

待数据阶段需遵循/验证的**状态级观测似然**：

- 建模目标为 `P(list[GridItem] | 仓库假设)`，不捕获 `reveal_events`/来源事件；
- 已确认抽样假设：
  1. 展示格在藏品轮廓内**均匀随机**选取，概率约 `1/藏品格数`；
  2. 同一藏品重复揭示保持同一展示格；
  3. 随机展示无偏好、完全随机采样（无需额外抽样偏好参数）。
- 似然因素：
  1. 属性/位置/展示格/轮廓一致性（每个观测匹配仓库假设中一件藏品）；
  2. 粗粒度属性下按兼容藏品数量/先验权重匹配求和（抽到弱样本时降低富仓权重）；
  3. 展示格 `1/藏品格数` 因子；
  4. 均匀抽样的总体归一化因子（如 `1/C(N,m)` 及匹配归一化）；
  5. 与总数/品质计数/总格数/均价总额等确定性约束联合；
  6. 贪婪左上落位与隐藏空隙/未揭示藏品补全。
- **已知近似**：无法仅凭最终状态精确还原事件级抽样参数（不同机制但最终状态相同的
  观测无法区分）；作为已知近似记录，用合成/真实数据验证；若某类机制差异导致关键误差，
  再考虑最小化补充信息。
- 目标输出：`known_value`（已揭盲身份）+ `unknown_expected_value`（空隙/未知部分）
  的条件期望/分位数，与当前 `EstimationModelOutput` 契约一致；约束冲突不挂死，
  返回 `CONTRADICTORY`/说明。
- 数据计划：至少 50 局（场地/箱子/buff、每回合技能/道具后的完整网格、结算完整网格），
  存储设计见 [`../storage/README.md`](../storage/README.md)；性能优化放到全部模块完成后再统一评估。

## 6. 阶段状态

- **Phase A（框架调优，已完成）**：契约命名/类型统一（`GridItem`、`GridPos`/`GridShape`、
  `value` 统一、`EstimationModelInput.round`）、图鉴对象池与 `filter_collection` 单一入口、
  占位模型/测试/文档同步。
- **Phase B（单格均价模型，已完成）**：见
  [`valuation/single_cell_average/README.md`](valuation/single_cell_average/README.md)。
- **第一版出价模型 `simple_linear`（已完成）**：预算/对手 H 三档场景/候选与
  期望利润选择/黏人/装糖/观望/天黑了固定比例/退出建议/异常兜底，见
  [`bidding/simple_linear/README.md`](bidding/simple_linear/README.md)；公共层见
  [`bidding/README.md`](bidding/README.md)；对手先验为默认参数，待数据校准。
- **后续阶段已完成**：P3 感知、P4 真实手、P5 SQLite 历史库与 `RunProvenance`、
  P6 桌面 UI 与模型目录/运行宿主均已交付；真实眼睛/手/会话接线、实机联跑与打包
  仍属 P7（当前进度见根 [README](../../../README.md)）。
- **后续**：P7 实机验收/打包；真实数据积累后做出价模型对手先验/阈值校准与回测。
