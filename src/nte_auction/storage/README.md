# 对局数据持久化（SQLite，规划中）

> 状态：**SQLite 历史库仅方案文档，尚未实现存储代码**（P5）；实现目录为
> `src/nte_auction/storage/`。P2 已实现的运行期安全动作账本是独立的小账本
> （`automation/action_ledger.py`，JSON 文件，不属于对局历史库），见
> [automation/README.md](../automation/README.md)。

## 1. 定位与选型

- 使用 **SQLite（标准库 `sqlite3`）+ 规范化存储**，用于保存对局数据、统计藏品出现次数、
  校准模型先验/权重、回放与回归测试、以及后续 UI 筛选展示。
- 对局对象（如 `AuctionGame`/记录对象）与存储层分离：内存领域对象负责业务结构，
  存取层负责拆行/组装；不 pickle 对象；不保存 Python `Enum` 隐式编号，
  枚举/字段存稳定字符串或显式值。
- 数据文件默认放在**当前运行目录（打包后为 exe 所在目录）下的 `data/`**，按需分级存放，
  例如：

  ```text
  <运行目录>/data/
    auction.sqlite3        # 或按用途分子目录：data/games/...、data/logs/...
  ```

  数据库文件**不放进 Python 包资源目录**；表/数据库带 `schema_version`；
  读取入口校验版本并转换为领域类型。

## 2. 对局数据内容

每局对应一个对局域对象，包含：

- 对局时间、场地、箱子/货箱、场地 buff；
- 四个玩家（有序列表；角色/昵称/出价/道具等）；
- 各回合的**完整累计快照**：截至该回合的 `GridItem` 列表 + `infos` + `system_estimate`；
- 最终全藏品有序列 `real_grid`（结算唯一真值来源）；
- 结算结果字段：`winner_nickname`、`winner_character`、`warehouse_value`、
  `deal_price`、`profit_loss` 等（后续按需要扩展）。

## 3. 表结构 Sketch

```text
games
  game_id(PK), played_at, env, buff,
  winner_nickname, winner_character, warehouse_value, deal_price, profit_loss, ...

players                    # 有序：行顺序即玩家顺序，第一个是第一楼/1 号位；不存 seat 列
  game_id, player_index, character, nickname, is_self, ...

player_rounds              # 给出价模型校准/回测：按回合存出价/名次/道具
  game_id, player_index, round, bid, instrument/道具...

game_rounds                # 每回合快照头
  game_id, round, system_estimate, ...

round_infos
  game_id, round, seq, info_kind, ...负载字段..., is_public

round_grid_items
  game_id, round, seq,
  pos_row, pos_col, display_row, display_col,
  item_id, value, quality, shape_rows, shape_cols, item_type

game_items                 # 对应 real_grid（最终结算全藏品）
  game_id, seq, item_id
```

## 4. 关键存储约定

- **变长列表用子表行表达**（`round_grid_items.seq`/`round_infos.seq` 保证顺序）；
  不用 JSON 字段，也不用 `round_1_vision..round_5_vision` 固定列：
  用 `round` 行可兼容回合数变化和部分回合快照。
- **每回合保存累计完整快照**：`round_n` 对应截至第 n 回合的全部 `GridItem`；
  直接映射模型输入 `EstimationModelInput.grid`（不是只存本位增量）。
- **必须同时存 `infos` 和 `system_estimate`**：否则无法重放完整模型输入
  （总格数、总件数、品质计数、品质总额/均价、格数均价等会丢失）。
- **玩家有序即座位**：列表第一个元素是第一楼/1 号位玩家；不存 `seat`；
  保留 `is_self` 区分本机玩家（若后续不需要可去掉）。
- **不保存 `reveal_events`/来源事件流**：网格变化来源无统计意义；模型只吃最终累计状态。
- **`real_grid`**：按最终网格**从左到右、从上到下**（行优先）有序保存 `item_id`
  列表；用于恢复网格与真值/贪婪摆放复算。若采集端顺序不同，应在入库前校验/转换。
- **藏品出现次数统计只从 `game_items`（`real_grid` 真值）统计**：
  逐件累计出现总次数，一局同一藏品出现多次计多次；**不要**用观测 `GridItem` 集合统计
  （有偏样本，不代表仓库真实构成）。按 `item_id` 建索引；归一化/平滑/是否按场次拆分
  等统计细节后续按需要决定。
- **场地/箱子/buff 等分层信息**：数据库保留以便以后分析；当前单格均价模型权重保持全局一套，
  模型输入不含场地/箱子。枚举/品质/类型存稳定字符串；藏品用图鉴稳定 `item_id`
  （只追加不复用）。
- 旧版/历史数据不要求兼容；新记录格式以当前模型契约为准。

## 5. 后续实施计划（Phase C，尚未开始）

1. **C1 SQLite 存储模块**：
   - 在 `src/nte_auction/storage/` 实现连接/建表/版本迁移、对局写入与读取组装、
     导入校验与按 `item_id` 统计出现总次数（重复出现计多次）；
   - 数据默认放运行目录 `data/`；表结构按本文 §3（含结果字段）。
2. **C2 真实数据校准（目标 ≥50 局）**：
   - 用 `game_items`/`real_grid` 统计更新全局权重表；
   - 用逐回合快照中的 `round`、总格数先验等校准 D 估计与先验密度；
   - 用逐回合快照回测 F1/F2 误差与分位覆盖，决定后续 `Tier*`/`CellsAvg` 修正优先级；
   - 再进入长期「结构化贝叶斯拆分 + 条件推断」模型。

相关文档：

- 模型架构与框架：[`../models/README.md`](../models/README.md)
- 单格均价模型：[`../models/valuation/single_cell_average/README.md`](../models/valuation/single_cell_average/README.md)
- 公共基础设施（资源/日志/调试）：[`../common/README.md`](../common/README.md)
