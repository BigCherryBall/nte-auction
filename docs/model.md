# 异环《即刻落槌》竞拍辅助 —— 模型核心

目标：面向**资产足够的玩家**（真珠场）的外部出价智能体。先以第二意见/影子模式
辅助人肉出价，验证充分后再考虑自动化。核心 = 概率推断 + 博弈 + 心理建模，
**不使用神经网络做估值/决策**（理由见 [model-design.md](model-design.md) §2）。

## 运行

在仓库根目录，先按 [README](../README.md) 准备虚拟环境并 `pip install -e .`：

```powershell
.venv\Scripts\python.exe tools\import_catalog.py     # 图鉴 → resources/database/catalog.sqlite（含锚定统计）
.venv\Scripts\python.exe -m unittest discover -s tests
.venv\Scripts\python.exe tools\demo_session.py       # 端到端：合成一局 → 会话逐轮 → 结算回填 → 复盘/重放
.venv\Scripts\python.exe tools\demo_session.py --debug    # 同上，另把模型"思路"逐轮讲出来（仓价/建议价怎么来的）
.venv\Scripts\python.exe examples\schema_walkthrough.py   # schema 使用示例：一局游戏的完整信息流怎么输入
.venv\Scripts\python.exe examples\combine_info.py         # 信息组合示例：烂仓识别（总格数+蓝格数） / 金价夹逼（件数+均价）
```

> Linux 上把 `.venv\Scripts\python.exe` 换成 `.venv/bin/python`，路径分隔符换成 `/`。

## 眼睛与手（感知层 / 悬浮窗）

模型内核之外的两侧已经实现，详见 [perception.md](perception.md)：

```powershell
.venv\Scripts\python.exe tools\probe.py --image tests\fixtures\screenshots\对局2-第二回合.png --recommend   # 离线：一张截图 → 建议价
.venv\Scripts\python.exe tools\calibrate.py --image tests\fixtures\screenshots\对局2-路人拍下仓库结算.png --save    # 标定网格（换分辨率后跑一次）
.venv\Scripts\python.exe -m nte_auction.agent.app     # 实战：悬浮窗 + 热键（F7 采集）
```

- **眼睛**：截游戏客户区 → 网格标定 → 双遍识别（+ 逐格判色兜底）→ 25×10 已知视图 → 增量观测；
  同时 OCR 回合 / 场地条件 / 货箱 / 当前估价 / 资产 / 拍卖师情报 / 玩家列表 / 结算画面。
- **自检**：按游戏口径复算「当前估价」并与屏幕读数对账，自动暴露误读。
- **手**：置顶悬浮窗（建议价、意图、E[V]、P(富仓)、胜率、备选价、预案、出价面板键位序列）+ 全局热键。
- **不写死分辨率**：所有 OCR/UI 区域都是 1080p 基准比例，按实际客户区换算；标定结果存 `data/agent/calibration.json`。
- **第三方代码隔离**：识别核心在 `src/nte_auction/perception/vendor/`（来源与许可见 [perception.md](perception.md) §10）。

## 架构（五层认知，见 [model-design.md](model-design.md)）

```
RoundSnapshot ─①解析→ Observation ─②粒子滤波→ P(仓库)/P(V)
              ─③读心→ 对手信念/类型/下一步出价
              ─④前瞻→ 候选价的期望效用    ─⑤表达→ 数字+意图+预案
```

| 模块 | 职责 |
|---|---|
| `schema.py` / `rules.py` / `interfaces.py` | **接口与规范**：输入输出契约、竞拍规则、可替换件协议 |
| `catalog/grid/spawn/match/warehouse/observations` | 世界模型：图鉴、25×10 网格、刷新先验、观测类型 |
| `belief.py` | **信念层**：粒子滤波；结构观测（轮廓/身份）走"条件再生成"（pins/includes） |
| `opponents.py` | **读心层**：6 种行为族（锚定/黏人/防守/赌徒/做局/脚本）+ 类型贝叶斯 + 做局检测 |
| `decision.py` | **博弈层**：候选价 + 蒙特卡洛前瞻（CRN rollout）+ 混合策略选择 |
| `expression.py` | **表达层**：尾数策略（避开指纹 520、抠 1/6）、意图标注、预案 |
| `records.py` | **数据层**：每局一个 JSON、遗憾分析（复盘）、先验校准辅助 |
| `session.py` | **会话壳**：MatchSession 编排单局生命周期；单一 RNG 保证可重放 |
| `debug.py` | **调试与思路输出**：`debug.enable()` / `NTE_AUCTION_DEBUG=1` / `SessionConfig(debug=True)` 三种开关；开启后各层逐轮"讲思路"（belief→tom→decision→输出），另留结构化事件供 dump 排查 |

感知（眼睛）与 UI（手）通过 `nte_auction.perception` / `nte_auction.agent` 调用本包，只经 `schema.py` 口径交互；核心保持与识别、UI 解耦。

## 关键设计决策（对话确认）

- **单局会话为主体**（MatchSession），工具式 = 快照冷启动的退化用法；
- **建议价永不为 0**：极悲观时也给"摆烂价"（下限 `DecisionConfig.floor_bid`，默认 3 万）；
- **结算只回填**：单局不学习；真值回填 → 复盘 + 累积记录 → 周期性重拟合（百局为周期）；
- **确定性可重放**：同种子 + 同输入 = 同输出（demo 里有重放校验）；
- **对手类型含"黏人型"**（用户实测的高频类型：没信息、跟高价）。

## 当前状态与已知占位

- 先验（spawn.py）已按玩家统计**粗校准**：中位仓 ≈108w、均值 ≈130w、大红局 ≈1/148
  （参数：红档权重 0.85、大红惩罚 0.011）；拿到结算截图后正式拟合（M6）。
- **已实现的条件采样**：件数类（单档/组合）、总格数（DP）、
  **总格数 × 某品质格数（二维 DP**，"总格数91+蓝格57"这类烂仓证据可直接入生成）。
- **已知缺口（M1 清单）**：①均价等"数值等式"在件数多时仍靠硬筛（会掉粒子，
  需值域 DP 条件采样）；②品质彩格的似然还缺 "1/物品格数" 因子（大物品推断偏弱）；
  ③"纯空白空腔 → 形状组合"的显式推理未做（隐性经落位约束部分生效）。
- 混合策略随机化有"近最优带"（softmax_band），不会为不可预测性牺牲 >≈5k 期望利润。
- 对手行为族参数是心理学先验占位值，待日志校准；「天黑了」（仅名次）暂不更新类型后验。
- 126 件藏品形状待补全（补全前不参与落位）。
- 眼睛（截图识别）已用传统 CV + OCR 实现；悬浮窗与全局热键已实现；完整 UI、数据统计、自动点击与正式 exe 打包列入后续迭代（见 [architecture.md](architecture.md)）。

## 路线图

M1 观测引擎补强（条件提议/数值观测）→ M2 读心校准 → M3 博弈完善（递归规划）→
M4 人类沙盒全量回测 → M5 感知层（传统 CV/OCR 已落地，后续可升级）→ M6 实战校准。
