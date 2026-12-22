# 新神经中枢（new_app）

> 状态：**阶段 3.1 已实现（2026-12-22）**：`new_app` 包骨架、真实只读视觉端口适配器
> 与只读页面诊断入口。尚未实现业务观察、手部动作层、新流程/引擎/会话，也**没有**
> 接入旧神经中枢或桌面入口，**不会发送任何游戏输入**。

相关文档：

- 界面状态机网络（静态页面图/观察器/解释器/执行器/导航服务）：[`../navigation/README.md`](../navigation/README.md)
- 新中枢路线计划：[`../../../docs/界面状态机网络阶段3计划（临时）.md`](../../../docs/界面状态机网络阶段3计划（临时）.md)
- 感知层：[`../perception/README.md`](../perception/README.md)
- 旧神经中枢（保持原样）：[`../automation/README.md`](../automation/README.md)

## 1. 边界（强制）

1. **所有新的神经中枢代码放在本目录 `src/nte_auction/new_app/`**；已有
   `src/nte_auction/navigation/` 作为静态页面网络底层继续独立复用，不视为旧神经中枢。
2. **完成整个新神经中枢前，不修改旧神经中枢代码**。旧 `app`/`automation`/旧
   `live_*` 编排、旧 `GameEye`/`GameHand`、动作账本与桌面入口保持原样可运行；
   两套中枢代码同时存在。
3. **不在旧中枢中加影子钩子或逐路径替换**；新中枢独立完成后，只在入口处做新旧
   互斥切换测试，并保留切回旧版的退路。
4. 本阶段依赖方向：
   - 允许依赖：`navigation`、底层只读 `perception`、`common`（后续按计划可复用
     `agent` 的守卫/输入原语、`domain`/`models`/`storage` 等底层能力）；
   - 禁止依赖：旧 `automation` 流程/引擎、旧 `app.live_*` 编排、旧
     `GameEye`/`LiveScreenObserver` 编排；页面跳转统一走 `navigation` 的静态
     页面图与元动作列表，不恢复多步骤页面跳转函数。
5. 阶段 3.1 只读：不导入、不调用任何键鼠输入；不写动作账本；不修改静态页面图。
   发送真实不可逆动作前，动作账本/回执/事件/`UNCERTAIN`/停止语义需先与用户确认。

## 2. 当前文件职责

| 文件 | 职责 |
|---|---|
| `__init__.py` | 包级说明与公开导出（当前仅 `LiveNavigationVision`） |
| `vision.py` | `LiveNavigationVision`：真实环境只读 `NavigationVisionPort` 适配器 |
| `diagnose.py` | 阶段 3.1 只读页面诊断：`observe_once()`、`wait_for_target()` 与 CLI 入口 |
| `README.md` | 本文 |

## 3. 真实只读视觉适配器（`vision.py`）

`LiveNavigationVision` 结构上满足 `navigation.ports.NavigationVisionPort`：

- `capture_frame() -> CaptureOutcome`
  - 每次调用先 `find_game_window()` 定位窗口，再调用 `capture_client(...)` 抓取
    **单帧** 1920×1080 客户区画面；
  - 固定 `require_foreground=True`、`validate_current=CurrentWindowCheck.ALWAYS`：
    窗口不在前台、最小化、客户区尺寸不符、抓屏前后窗口状态变化都拒绝/丢弃该帧；
  - **不等待整帧 `stable`**（单帧 `quality.stable=False`），不重试，不自动激活窗口；
  - 每次窗口定位成功后的抓屏尝试令 `frame_id`、`batch_id` 同步递增（从 1 开始）；
  - 窗口定位异常、未找到窗口、抓屏异常或失败都返回 `CaptureOutcome.failure(...)`，
    不向调用方抛出异常。
- `ocr -> OcrReader`
  - 默认使用一个共享的 `RapidOcrReader`；也允许构造时注入其他 `OcrReader`；
  - 供 `PageNetworkObserver.observe_local()` 做锚点局部区域 rec-only。
- `read_screen(image) -> ScreenRead`
  - 使用与 `ocr` **同一读取器**构造的 `ReadOnlyInterpreter(ocr=...)` 对单帧执行
    全图 OCR/解释；
  - 供 `PageNavigationInterpreter` 超时兜底调用 `observe_full(screen)`；
  - OCR/解释异常向上抛出，由解释器转成 `PageWaitStatus.ERROR`。

## 4. 只读页面观察诊断入口（`diagnose.py`）

用于在 Win10 实机单独验证新视觉适配器与 `PageNavigationInterpreter`，不接入旧中枢。

```powershell
$env:PYTHONPATH='src'

# 单帧：抓一帧 + 局部锚点 rec-only 观察
python -m nte_auction.new_app.diagnose

# 单帧 + 全图 OCR/解释 + observe_full 兜底观察（全图 OCR 约数秒）
python -m nte_auction.new_app.diagnose --full

# 等待模式：正常阶段局部 rec-only 轮询；超时后一次全图 OCR 兜底
python -m nte_auction.new_app.diagnose --wait-for auction_home --timeout 10
python -m nte_auction.new_app.diagnose --wait-for auction_round_1 --timeout 30 --poll-interval 0.10
```

输出内容：

- 窗口信息（标题/句柄/进程/客户区/前台/最小化）；
- 抓屏结果、`frame_id`/`batch_id`、图像尺寸/模式、画质标记、抓屏时间；
- 单帧模式：局部观察命中的 `PageVisit`（或未命中）；`--full` 时额外打印旧
  `perception` 页面分类参考（`ScreenRead.page`）、issue 摘要与 `observe_full`
  命中的 `PageVisit`；
- 等待模式：`PageWaitResult.status`（`reached` / `timeout_known_page` /
  `timeout_unknown` / `stopped` / `error`）、`poll_count`、耗时、命中 `PageVisit`
  或错误原因。

退出码：单帧模式抓屏成功且 OCR/观察无异常返回 `0`，抓屏失败/诊断异常返回 `1`；
等待模式仅在 `status=reached` 返回 `0`，其余返回 `1`；参数错误返回 `2`。
本阶段诊断入口不注册停止信号，使用 `Ctrl+C` 中断。

## 5. 当前已知限制

1. `--wait-for` 目标页若只有全图锚点或仍是 `【待人工核对】` 占位锚点，局部轮询不会
   命中，只会在超时后做一次全图兜底（占位锚点始终不会命中）；这是静态配置待人工
   补齐的已知状态，不由本模块猜测识别点。
2. 单帧诊断的局部观察同样只匹配局部锚点；需要查看全图兜底结果时请加 `--full`。
3. 本阶段没有业务 HUD 读取、手部固定动作、业务流程、会话/引擎/入口切换；这些在
   阶段 3.2、3.3、3.4 实现。
4. 诊断入口仅依赖 `perception` 与 `navigation`，不依赖旧 `automation`/`app.live_*`；
   若游戏不在前台或客户区不是 1920×1080，抓屏会按安全规则直接失败。
