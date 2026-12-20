# 出价模型公共规范（bidding）

状态：**所有出价模型共用的要求、契约与工具**。具体模型的算法、默认参数和示例放在各自的
子目录与 README 中；不要把单个模型的策略写进本文。

相关文档：

- 模型架构与框架：[`../README.md`](../README.md)
- 单格均价估价模型：[`../valuation/single_cell_average/README.md`](../valuation/single_cell_average/README.md)
- 游戏规则：[`../../../../docs/游戏规则.md`](../../../../docs/游戏规则.md)
- 代码规范：[`../../../../docs/代码规范.md`](../../../../docs/代码规范.md)
- 文档规范：[`../../../../docs/文档规范.md`](../../../../docs/文档规范.md)

## 1. 目录约定与模型列表

```text
src/nte_auction/models/bidding/
├─ README.md            # 本文：所有出价模型公共要求/契约/共享工具
├─ __init__.py          # 共享层导出（契约、BiddingModel、快照类型、BudgetRule/ValueView）
├─ contracts.py         # 共享契约：AssistantRole/BiddingIntent/Player/Input/Output
├─ base.py              # 共享抽象基类 BiddingModel（要求 forward + config_snapshot）
├─ budget.py            # 通用预算：BudgetRule / BudgetView / compute_budget
├─ value_view.py        # 通用价值视图：ValueView / 下行风险近似
└─ simple_linear/       # 当前模型：simple_linear
   ├─ README.md         # 该模型专属设计、默认参数、公式与示例
   ├─ __init__.py
   ├─ model.py          # SimpleLinearBiddingModel（实现 forward + config_snapshot）
   ├─ settings.py       # SimpleLinearSettings（模型只读参数）
   └─ context / opponent / candidates / selection / exit_policy
```

- 只读参数快照契约（`ParameterKind` / `ModelParameter` / `ModelSnapshot`）位于公共层
  [`../snapshot.py`](../snapshot.py)，由 `BiddingModel.config_snapshot()` 返回，见 §4.1。
- **本层只放所有出价模型通用的内容**：要求、契约、抽象基类、通用预算与价值视图。
- **单个模型放在 `bidding/<model_name>/`**：目录名用 `lower_snake_case`；必须有
  `README.md`、`__init__.py`、模型实现与模型专属设置/算法；测试放
  `tests/test_bidding_<model_name>.py`。不要把某模型的默认参数、先验或策略类放进本层。
- 模型类命名与目录名对应；当前模型为 `simple_linear`，类名
  [`SimpleLinearBiddingModel`](simple_linear/README.md)，可执行
  `from nte_auction.models.bidding.simple_linear import SimpleLinearBiddingModel`。
- 共享层导出：`from nte_auction.models.bidding import (...)`（契约、`BiddingModel`、
  `ParameterKind`/`ModelParameter`/`ModelSnapshot`、`BudgetRule`/`BudgetView`/
  `compute_budget`、`ValueView`）。具体模型请从各自子包导入。

### 当前模型

| 模型 | 状态 | 说明 | 文档 |
|---|---|---|---|
| `simple_linear` | 第一版已实现 | 有明确目的（拿下/黏人/装糖/观望）的启发式期望利润模型 | [`simple_linear/README.md`](simple_linear/README.md) |

新模型必须在本表登记；新增/改名后同步更新根 README、`models/README.md` 与测试命令。

## 2. 所有出价模型的共同要求

### 2.1 输入输出边界与异常

- 每次 `forward` 接收 **1 个** `BiddingModelInput`（构造时已通过契约校验），返回
  **1 个** `BiddingModelOutput`。
- 正常输出的 `bid_decision` 必须 **`>= 1`**；`0` 表示退出/放弃，是严重异常，不允许
  由模型正常输出。`BiddingModelOutput` 构造时会拒绝 `< 1`、非 `int` 等非法值。
- `forward` 内的**运行错误不得向外抛异常**：必须记录日志/trace，并返回兜底输出：
  `bid_decision = 本人上回合有效实际出价（R1 或无效时取最小合法正数 1）`、
  `suggest_exit = False`、`intent = BiddingIntent.FALLBACK`、`reason` 写错误摘要。
  输入对象本身的构造失败由契约校验负责，不在兜底范围内。
- 模型**不考虑当前资产**，只按已知信息与公共预算规则出价；若最终报价超过可用资产，
  由框架在提交前显式截断到可用上限并记录，模型不读钱包。
- 出价可自由升降，没有“必须高于上回合”的限制。
- 出价失败不花钱但会公开（`天黑了` 除外）并传递信息，这是模型做信息判断的背景；
  第一版不建模对手心理反应。
- **无隐藏状态 / 无在线训练**：不保存“上回合计划”等跨回合策略状态；模型每回合只根据
  完整输入决定；同一完整输入输出确定。参数只在局外离线校准或在构造时注入。
- 实现 `forward` 与 `config_snapshot`：出价模型**不提供 `config_apply` /
  `config_list`**（那是可配置估价模型的接口）；参数用构造时的只读设置对象传入，
  并通过只读参数快照暴露装配时实际生效的值（见 §4.1）。
- 只消费估价模型公开输出（`value_distribution` 与透传字段）与公开历史，不反向依赖
  估价模型内部实现。

### 2.2 出价必须有明确目的

`BiddingIntent` 是共享枚举：`WIN`（拿下）/ `STICK`（黏人）/ `DECOY`（装糖）/
`WAIT`（观望）/ `ESTIMATE_RATIO`（天黑了按估价比例）/ `FALLBACK`（异常兜底）。
每个正常输出必须能说明其目的（`intent` + `reason`）；“出价一定要有确切的目的”，
不能用无解释的 `f(x)=mx+n` 脚本代替决策。各模型如何生成/选择这些目由模型 README 定义。

`suggest_exit` 是模型给出的退出建议，**不改变 `bid_decision`，模型自己也不执行退出**；
是否采用由编排层的 `ExitPolicy` 决定（已批准计划中，`MODEL_SUGGESTION` 模式会在
`suggest_exit=True` 时不出价并执行退出）。第一版出价模型不计算补偿收益，也不考虑赢家诅咒。

### 2.3 通用预算与特殊物品预算修正（所有出价模型通用）

```text
special_adjust = Σ adjustment.get(item_id, 0)   # 遍历 high_value_item_ids，重复项重复计算
adjusted_warehouse_value = max(1, floor(mean + mean × budget_ratio
                                     + budget_offset + special_adjust))
bid_cap = adjusted_warehouse_value
```

- `mean = value_distribution.mean`。`budget_ratio` 为比例（如 0.2 表示 +20%），
  `budget_offset` 为绝对值；`special_item_budget_adjustments` 按高价值藏品 `item_id`
  配置（初始全 0，缺失视为 0），`high_value_item_ids` 中每出现一次累加一次，**重复出现
  重复计算**。
- 计算用 `Decimal`（浮点比例经 `Decimal(str(...))`），向下取整并至少为 1；
  `bid_cap == adjusted_warehouse_value` 是出价硬上限，也是期望利润公式中的仓库价
  （期望利润以**修正后仓库价**计算，第一版允许亏损预算已包含在修正中）。
- 共享实现：[`budget.py`](budget.py) 的 `BudgetRule` / `BudgetView` / `compute_budget` /
  `compute_special_adjust`。**界面预算通过 `BiddingModelInput.budget_rule` 传入所有
  出价模型**，不从某个模型的私有设置中读取；模型自己的设置只保留算法参数。
- 界面的“预估价”是 `value_distribution.mean`；“出价修正系数/值”对应
  `budget_ratio` / `budget_offset`。“特别关注藏品预算”是自定义清单，逐件累加，
  与游戏里价值 ≥ 500 万的“大红件”概念不同。

### 2.4 第一版的共同边界（已确认）

- 第一版**不考虑角色/仪器修正**，但契约中保留 `assistant` / `instrument_history` 字段；
  模型算法不得使用它们（除非未来新模型明确声明升级）。
- 不计算补偿收益，不考虑赢家诅咒；只最大化拿下时的期望利润（目标函数的具体形式由
  模型文档定义）。
- `FieldBuff` 是整局游戏级信息；全局回合范围为 `[1, 6]`；R6 系数 `1.0`，R6 仍并列
  则流拍。`天黑了` 时对手 `bidding_history` 是名次而非金额。
- 参数全部只读、可在构造时替换；不放预制配置档（出价模型没有配置切换）。

## 3. 共享数据契约

模块：`nte_auction.models.bidding.contracts`。共享 `FieldBuff`、`MIN_ROUND = 1`、
`MAX_ROUND = 6`、`ROUND_FACTORS = (2.0, 1.6, 1.3, 1.1, 1.0, 1.0)` 位于
`nte_auction.models.contracts`；估价契约继续导出同名对象以保持兼容。
`ValueDistribution` / `Reliability` 沿用估价契约。

### 3.1 枚举

- `AssistantRole`：阿德勒 / 哈尼娅 / 九原 / 小吱 / 哈索尔 / 埃德嘉 / 达芙蒂尔 / 浔 /
  黑羽 / 未知。`UNKNOWN` 用于未来新角色与 2/3 人局未进入玩家（`has_exited=True`）。
- `BiddingIntent`：见 §2.2；`BiddingModelOutput.intent` 默认 `WAIT`。

### 3.2 `Player`

```python
@dataclass(frozen=True, slots=True)
class Player:
    name: str
    assistant: AssistantRole
    is_myself: bool
    has_exited: bool
    bidding_history: tuple[int, ...]      # 长度 6
    instrument_history: tuple[int, ...]   # 长度 6，第一版占位、不参与计算
```

`players` 为长度 **4** 的 tuple（按楼层 1~4 排序，包含自己，恰好一个 `is_myself=True`）。
未进入/已退出的玩家用 `has_exited=True`（`assistant` 通常为 `UNKNOWN`）占位。

### 3.3 `BiddingModelInput`

```python
@dataclass(slots=True)
class BiddingModelInput:
    round: int                             # 1..6
    factor: float                          # 当前回合系数（float；内部转 Decimal）
    value_distribution: ValueDistribution  # 估价模型输出的总价值分布摘要
    system_estimate: int                   # 游戏「当前估价」，>= 0；0 表示未提供；仅记录/诊断
    players: tuple[Player, ...]            # 长度 4，按楼层顺序，含自己
    buff: FieldBuff
    high_value_item_ids: tuple[int, ...]   # 可重复；重复出现重复累加预算修正
    budget_rule: BudgetRule                # 公共预算：出价修正系数/值、特别关注藏品预算
    own_bidding_history: tuple[int, ...]   # 长度 6；本人实际出价金额（不受天黑了影响）
    grid_total_estimate: int               # >= 0；总格数估计（退出判断等）
    known_value: int                       # >= 0；已揭盲身份藏品的确定价值（透传）
    unknown_expected_value: int            # >= 0；未知/隐藏部分的后验期望（透传）
    reliability: Reliability               # 估价可靠性（透传）
```

**历史字段语义（构造时校验）：**

- 所有固定长度历史都是长度 6 的不可变 `tuple`，索引 `round - 1` 对应 R1~R6。
- 只表示**已发生**的回合：已完成回合由外部识别程序保证有值；当前/未来回合必须占位 `0`。
- 非 `天黑了`：`bidding_history` 的已完成回合是出价金额（`>= 0`）；`天黑了`：名次
  （`0..4`，可并列）。已完成回合的 `0` 表示该玩家已强制退出；`has_exited` 给出当前状态。
- `own_bidding_history` 始终是本人实际出价金额（已完成回合；当前/未来占位 0），不受
  `天黑了` 名次影响；用于观望、装糖与异常兜底。
- `instrument_history` 当前全部占位 `0`，第一版不参与计算。
- 校验：`round ∈ [1,6]`；`factor` 为有限正 `float`（不接受 `int`）；`players` 长度 4
  且恰好一名自己；`system_estimate`、`grid_total_estimate`、`known_value`、
  `unknown_expected_value` 非负；`high_value_item_ids` 为正整数；`bidding_history` 元素
  非负且 `天黑了` 时已完成回合不超过 4；当前/未来回合占位必须为 0；`budget_rule`
  必须是 `BudgetRule`。
- `reliability` 在第一版仅记录/trace，不改变主逻辑；各模型可据此在日志中提示。

### 3.4 `BiddingModelOutput`

```python
@dataclass(frozen=True, slots=True)
class BiddingModelOutput:
    bid_decision: int                    # 最终出价，必须 >= 1
    suggest_exit: bool                   # 退出建议；模型不执行，是否采用由 ExitPolicy 决定
    intent: BiddingIntent = BiddingIntent.WAIT
    reason: str = ""
```

输出不可变；`intent` / `reason` 为通用扩展字段，所有模型保留。

## 4. 共享模型接口（`forward` 与 `config_snapshot`）

```python
# nte_auction.models.bidding.base
class BiddingModel(ForwardModel[BiddingModelInput, BiddingModelOutput], ABC):
    """所有出价模型的抽象基类：子类实现 forward 与 config_snapshot。"""

    @abstractmethod
    def forward(self, model_input: BiddingModelInput) -> BiddingModelOutput: ...

    @abstractmethod
    def config_snapshot(self) -> ModelSnapshot:
        """返回模型装配时生效的只读参数快照。"""
```

- 继承 `nte_auction.models.base.ForwardModel`（要求 `forward`），并要求实现
  `config_snapshot`；没有 `config_apply` / `config_list`。只实现 `forward` 的子类
  不能实例化（`TypeError`）。
- 各模型在自身子包导出实现类，例如 `simple_linear.__init__` 导出
  `SimpleLinearBiddingModel`；模型可由 `isinstance(model, BiddingModel)` 检查。
- 模型构造时可注入模型自己的只读设置与可替换组件（如对手先验预测器）；这些属于
  各模型子包的公开接口，不是公共层契约。

### 4.1 只读参数快照 `config_snapshot()`

**用途**：P5 历史库必须固化所选出价模型**实际生效的参数**，供历史复盘/重放；P6/P7
装配时也通过同一接口取得只读参数快照写入运行记录。快照描述“这一局选中的模型与
参数是什么”，不是新建的默认值，也不是界面草稿。

**何时调用**：模型装配完成（选定模型与参数已注入）后、开始对局/落库之前调用；
存储层、回放/复盘侧或测试可在任意时刻再次调用。多次调用不得改变 `forward` 行为。

**只读要求**：

- 返回冻结 dataclass + tuple 组成的不可变对象；调用方只能读取，不得修改。
- 必须确定性、无副作用、不读屏、不做任何 IO；不得依赖环境/时间/随机数/文件。
- 每次调用可返回新对象；调用方不得依赖对象同一性（`is`），只按值比较（`==`）。
- 模型仍不提供 `config_apply` / `config_list`；参数只在构造时通过只读设置注入。

**契约类型**：`nte_auction.models.snapshot`，同时从 `nte_auction.models` 与
`nte_auction.models.bidding` 导出（`__all__` 同步）。

```python
class ParameterKind(Enum):
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    STRING = "string"
    INT_TUPLE = "int_tuple"
    FLOAT_TUPLE = "float_tuple"

@dataclass(frozen=True, slots=True)
class ModelParameter:
    name: str
    kind: ParameterKind
    int_value: int = 0
    float_value: float = 0.0
    bool_value: bool = False
    string_value: str = ""
    int_values: tuple[int, ...] = ()
    float_values: tuple[float, ...] = ()

@dataclass(frozen=True, slots=True)
class ModelSnapshot:
    model_id: str
    config_name: str = ""
    parameters: tuple[ModelParameter, ...] = ()
```

- 工厂：`ModelParameter.from_int / from_float / from_bool / from_string /
  from_int_tuple / from_float_tuple`，均返回 `ModelParameter`；直接构造等价。
- 构造校验（非法均抛 `ValueError`）：`name` 非空；`kind` 必须是 `ParameterKind`；
  **只允许当前 `kind` 对应的值字段非默认**，其余五个值字段必须保持默认值（含类型），
  避免“多余字段”导致存读不等值。`INT` / `INT_TUPLE` 元素为非 `bool` 的 `int`；
  `FLOAT` / `FLOAT_TUPLE` 只接受有限 `float`（不接受 `int`/`bool`）；`BOOL` 仅
  `bool`；`STRING` 仅 `str`（允许空串）；tuple 允许为空。
- `ModelSnapshot.model_id`：稳定模型标识（非空 str，与模型登记名一致，如
  `simple_linear`）。`config_name`：命名配置档（预制配置）名；**出价模型没有命名
  预设，当前固定用空串 `""`**；未来模型若引入命名预设则写对应名称。
  `parameters`：`ModelParameter` 的有序 tuple，参数名不得重名；保持模型给出的固定
  业务顺序（不排序、不去重），空 tuple 合法。
- 快照**不包含**预算规则（`budget_rule` 已属于 `BiddingModelInput`，随输入传入）、
  运行期输入或可替换组件；只记录模型设置参数。

`simple_linear` 默认模型示例与全部 11 个字段的映射见
[`simple_linear/README.md`](simple_linear/README.md)。

## 5. 共享工具

### 5.1 预算（`budget.py`）

- `BudgetRule(budget_ratio=0.0, budget_offset=0, special_item_budget_adjustments={})`：
  冻结只读；构造时校验并复制/只读化特殊物品映射（映射键为正 `item_id`，值为整数修正）。
- `compute_special_adjust(high_value_item_ids, adjustments)`：逐项累加、重复重复计算。
- `compute_budget(mean, high_value_item_ids, rule) -> BudgetView`：按 §2.3 公式计算，
  `BudgetView` 提供 `mean / budget_ratio / budget_offset / special_adjust /
  adjusted_warehouse_value / bid_cap`。

### 5.2 价值视图（`value_view.py`）

- `ValueView(distribution)`：`mean`、`potential_price`（第一版潜力价口径 `p90`）、
  `loss_probability(bid)`（用 `p10/p25/p50/p75/p90` 分段线性插值近似 `P(V < bid)`）。
- 下行风险近似是摘要分布带来的限制，**不是真实尾部概率**，只能用于诊断/平手参考，
  不改变“最大化期望利润”的主目标；使用它的模型应在日志/trace 中注明近似性质。

## 6. 新模型接入清单

1. 新建 `src/nte_auction/models/bidding/<model_name>/`，至少包含 `README.md`、
   `__init__.py`、`model.py`（实现类名 `<ModelName>BiddingModel`，继承共享 `BiddingModel`）
   与模型专属设置/算法模块。
2. 模型文档写清定位、模型专属默认参数、公式/流程、文件职责、测试与已知限制；
   **不要**在子目录重复公共要求/契约全文，链接到本文即可。
3. 新增 `tests/test_bidding_<model_name>.py`；共享契约测试在 `tests/test_bidding.py`。
4. 在本文“当前模型”表、根 `README.md`、`models/README.md` 与测试命令中登记新模型。
5. 实现 `config_snapshot()`：返回装配时实际生效参数的只读 `ModelSnapshot`（字段取自
   实际设置、按模型固定顺序、无 IO/副作用），并在模型 README 列出全部参数映射。
6. 确认：只提供 `forward` 与 `config_snapshot`，不提供 `config_apply` /
   `config_list`；输入输出符合共享契约；同一输入确定性；异常兜底不抛异常；
   `bid_decision >= 1`；不使用被第一版禁止的信息（角色/仪器等）。

## 7. 测试

```bash
PYTHONPATH=src python3 -m unittest tests.test_framework tests.test_single_cell_average tests.test_model_snapshot tests.test_bidding tests.test_bidding_simple_linear -q
```

- `tests/test_model_snapshot.py`：快照契约（六种工厂、校验、不可变、顺序与导出）。
- `tests/test_bidding.py`：共享契约校验、`BiddingModel` 抽象约束、`BudgetRule`/
  `compute_budget`/`ValueView`。
- `tests/test_bidding_simple_linear.py`：`simple_linear` 模型算法、示例、边界、兜底与
  参数快照（默认 11 字段、自定义设置反射、重复调用确定性与不可变）。
- `tests/bidding_test_helpers.py`：出价模型测试共用输入构造辅助（非产品代码）。
