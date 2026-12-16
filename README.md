# nte-auction（异环《即刻落槌》竞拍辅助）

《异环》「即刻落槌」竞拍玩法的辅助工具。当前处于 **新模型框架阶段**：
旧模型/感知/应用代码已清理，正在按新规范重建估价模型、出价模型及后续感知/UI。

## 当前完成部分

- **规范文档**
  - [docs/估价模型方案评估.md](docs/估价模型方案评估.md)：方案评估与设计决策记录
  - [docs/估价模型规范.md](docs/估价模型规范.md)：估价模型数据契约、接口、配置、日志/调试规范
- **模型框架** `src/nte_auction/models/`
  - 共用图鉴：`resources/models/catalog.json`（227 件，稳定 id）+ `CatalogView` / `JsonCatalog`
  - 估价模型契约：`Collection`（平铺字段）、`InfoObservation`、`NteAuctionModelInput` / `NteAuctionModelOutput`
  - 模型基类与配置：`BaseModel`、`NteAuctionModel`、`PlaceholderValuationModel` 及预制配置 `standard/conservative/aggressive`
  - 出价模型占位：`models/bidding/`
- **公共基础设施** `src/nte_auction/common/`
  - 资源定位（`importlib.resources`）
  - 日志：`get_logger` / `configure_logging` / JSON Lines
  - 调试轨迹：`DebugTrace` / `trace_scope` / JSONL 落盘
- **预留模块**：`perception/`（眼睛）、`agent/`（手）、`ui/`、`adapter/`
  - 第三方识别资源保留在 `src/nte_auction/perception/vendor/`（来源见 [docs/perception.md](docs/perception.md)）

## 目录结构

```text
src/nte_auction/
├─ common/                 公共基础设施（资源、日志、调试）
├─ models/
│  ├─ base.py              模型泛型抽象基类
│  ├─ geometry.py          25×10 网格几何常量/类型
│  ├─ catalog.py           共用图鉴接口与 JSON 加载器
│  ├─ valuation/           估价模型契约、配置、接口与占位实现
│  └─ bidding/             出价模型占位
├─ perception/             眼睛（占位；vendor 资源保留）
├─ agent/                  手（占位）
├─ ui/                     UI（占位）
├─ adapter/                感知/记录 ↔ 模型输入适配（占位）
└─ resources/
   ├─ database/            原始图鉴/技能/仪器文本资料
   └─ models/              共用图鉴 JSON 与估价模型配置
```

## 测试

```bash
PYTHONPATH=src python3 -m unittest tests.test_framework -q
```

## 规则与规范

- [docs/游戏规则.md](docs/游戏规则.md)
- [docs/代码规范.md](docs/代码规范.md)
- [docs/ok-nte-analysis.md](docs/ok-nte-analysis.md)

## 下一步

1. 采集数据（至少 50 局：场地、箱子、场地 buff、每回合技能/道具后的网格完整图、结算网格图）；
2. 实现「结构化贝叶斯拆分 + 条件推断」真实估价模型；
3. 回填先验校准与回测；
4. 重建出价模型、眼睛、手、UI。
