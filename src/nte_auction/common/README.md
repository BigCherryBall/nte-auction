# 公共基础设施（common）

本目录提供与业务模型无关的公共能力，不依赖 `models`/感知/应用模块：
包内资源定位（`resources.py`）、仪器目录 JSON 加载/校验（`instrument_catalog.py`）、
日志（`log.py`）、调试轨迹（`debug.py`）。

## 1. 资源定位（`resources.py`）

统一通过 `importlib.resources` 读取 `nte_auction/resources/` 下的数据，避免在业务代码中
写死源码目录路径：

- `resources_root() -> Traversable`：返回 `nte_auction/resources` 根对象；
- `read_resource_text(relative_path: str) -> str`：读取资源文本，
  `relative_path` 相对 `resources/`（使用 `/` 分隔）；
- `list_resource_json_names(relative_dir: str) -> list[str]`：列出资源目录下
  `*.json` 文件名（排序；目录不存在返回 `[]`）。

随包分发的资源（图鉴、模型配置、模型权重等）需在 `pyproject.toml` 的
`[tool.setuptools.package-data]` 中声明；数据库/日志/调试轨迹等运行期数据放运行目录
（如 `data/`），不放包资源目录。

### 1.1 仪器目录（`instrument_catalog.py`）

- 唯一数据源：`resources/database/instruments.json`（2026-12-20 官方 6 组 /
  20 仪器；含 `schema_version`/`catalog_version`/`updated_at`、组内顺序、费用、
  对象、说明、全部使用最高费用）。旧 `仪器.txt` 已删除。
- `load_instrument_catalog()`（带缓存）→ `InstrumentCatalog`；严格校验 JSON：
  版本支持、id/名称唯一、费用正整数、组引用存在且组内不重复、`full_use_cost ==`
  明细合计、不允许未归属仪器；错误在启动/导入时直接暴露。
- `domain/enums.py` 用它生成 `InstrumentId`/`InstrumentGroup` 与费用/顺序/
  `.instruments`/`.full_use_cost`；UI 下拉、配置校验、感知映射共用同一 JSON。
  更新游戏清单只改 JSON 的 `catalog_version`/内容，不要手改枚举或解析文本。

## 2. 日志（`log.py`）

- 获取 logger：`get_logger(name: str) -> logging.Logger`，自动加 `nte_auction` 前缀
  （如 `get_logger("models.valuation")` → `nte_auction.models.valuation`）。
- 配置：

  ```python
  from nte_auction.common.log import configure_logging

  configure_logging(level="DEBUG", log_file=Path("data/agent/agent.log"), json_lines=False)
  ```

  - 始终输出到 stderr；传入 `log_file` 时追加写入该文件（自动创建父目录）；
  - `json_lines=True` 时文件和 stream 均输出单行 JSON
    （字段：`timestamp`、`level`、`logger`、`message`，异常附加 `exception`）；
  - 重新配置是线程安全的，旧 handler 会被关闭，避免重复输出。
- 环境变量初始化 `configure_logging_from_env()`：
  `NTE_AUCTION_LOG_LEVEL`（DEBUG/INFO/WARNING/ERROR）、
  `NTE_AUCTION_LOG_FILE`、`NTE_AUCTION_LOG_JSON`（`1/true/yes/on`）。
- 约定：
  - 模块级/类内 logger 使用 `get_logger(...)`，不直接 `print`；
  - 高频计算细节用 `DEBUG`，配置切换/降级/异常用 `INFO/WARNING/ERROR`；
  - 日志中不要写入账号敏感信息/完整画面数据，只写摘要与标识；
  - 异常在边界捕获并记录 traceback，不要静默吞掉。

## 3. 调试轨迹（`debug.py`）

目标：在不改变模型 `forward(model_input)` 签名的前提下，记录模型/框架关键步骤，
支持内存查看与 JSONL 落盘；默认没有激活 trace 时模型不产生额外开销。

```python
from nte_auction.common.debug import DebugTrace, TraceLevel, trace_scope

trace = DebugTrace(name="session", max_events=10000, jsonl_path=Path("data/agent/trace.jsonl"))
with trace_scope(trace):
    output = model.forward(model_input)
for event in trace.events:
    ...  # TraceEvent(seq, timestamp, level, category, message, data)
```

接口：

- `DebugTrace(name="trace", enabled=True, max_events=10000, jsonl_path=None, logger_name="debug")`；
- `emit(category, message, level=TraceLevel.DEBUG, data: Mapping[str, str] | None = None)`：
  - `data` 统一为字符串键值（便于 JSONL/日志/严格类型）；
  - 同时写标准 logger（`nte_auction.debug` 下）与可选 JSONL；
  - JSONL 每条为单行 JSON，`seq/timestamp/level/category/message` 为字符串，
    `data` 为 JSON 编码后的字符串；
  - 写文件失败只告警不抛异常；`enabled=False` 为空操作；
    `max_events` 限制内存事件数量；线程安全（内部锁）。
- `current_trace() -> DebugTrace | None`、
  `trace_scope(trace)`（ContextVar，支持嵌套/恢复）、
  `emit_current(category, message, level=..., data=...)`（无激活 trace 时为空操作）。
- 事件类别约定：
  - `valuation.forward.start` / `valuation.forward.finish`（输入规模/输出摘要/耗时）；
  - `model.config.apply`（配置切换）；
  - 具体模型步骤类别（如单格均价 `valuation.sca.special_strip/.normal/.total_cells/.f1/.f2/.distribution`）；
  - 后续结构化模型可加 `valuation.observation.normalize`、`valuation.prior.build`、
    `valuation.likelihood`、`valuation.gap.infer`、`valuation.posterior.summary` 等；
  - 关键异常/降级/矛盾使用 `TraceLevel.WARNING/ERROR`。

原框架离线单测（`tests/test_framework.py`）已按 [测试规范](../../../docs/测试规范.md)
于 2026-12-21 删除；公共设施（资源定位/日志/调试轨迹）在实机运行与 P7 自检/运行日志中
直接验证。
