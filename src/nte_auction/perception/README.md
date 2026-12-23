# 感知层（眼睛）——P3/P4 实现与使用说明

> 状态：**P3 已完成并验收；P4 的感知读出补强已完成待验收（2026-12-20）**。只读获取
> 并组装模型输入；不点击、不滚动、不激活窗口、不写对局历史库。真实手（输入）见
> [agent/README.md](../agent/README.md)，存储与 UI 分别属于 P5/P6。
>
> **2026-12-20 23:xx 简化（现行口径）**：live 程序只支持游戏客户区**恰好 1920×1080**，
> 不再做 cover 归一化/缩放/裁剪/坐标变换；网格只保留**固定切片直拼**（顶 R1–R8、
> 中 R9–R18、底 R19–R25 → 566×1409），不再自动对齐中页、不做 coverage/重复页/空页
> 拦截、无旧 fallback。旧实现说明见 §4.4 与各节“历史”标注；现行入口见 §4、§8。
>
> 相关文档：[领域对象](../domain/README.md)、[适配器](../adapter/README.md)、
> [自动化中枢](../automation/README.md)、[模型契约](../models/README.md)、
> [游戏规则](../../../docs/游戏规则.md)、[代码规范](../../../docs/代码规范.md)。

## 1. 边界与目录

`perception` 把“当前版本游戏窗口/截图”变成有类型、有质量标记的观测：

- 严格 1920×1080 的客户区帧（不缩放/不裁剪）、页面识别、OCR token、回合/准备/结算/举报 HUD；
- 顶/中/底三页固定切片（R1–R8 / R9–R18 / R19–R25）→ 25×10 整仓 → 轮廓/品质/揭盲/身份 → `GridItem`；
- 与游戏“当前估价”对账；截断/越界/重叠/低置信等转换问题显式表达；
- 离线回放和只读观察 CLI。
- 它**不**实现按钮点击、滚轮、数字输入、窗口激活，也不需要 SQLite/UI。

```text
src/nte_auction/perception/
├─ __init__.py             # 公开符号（见 §8）
├─ frame.py                # Frame、FrameQuality、frame_from_image（严格 1920×1080 校验）
├─ window.py               # Win32 窗口定位（只读）
├─ capture.py              # 只读客户区抓屏（前台守卫）
├─ ocr.py                  # RapidOCR 封装：全图 token + 固定区域 rec-only
├─ textutil.py / parsing.py# 文本清洗、金额/倒计时/历史/公示值等纯解析
├─ page.py                 # 页面分类、主页弹层/回合弹层、回合号
├─ observations.py         # RoundHud 等观测与中央情报 → InfoObservation
├─ hud.py                  # ReadOnlyInterpreter；玩家、结算、举报、准备页解析
├─ catalog_bridge.py       # 旧模板名 → 新图鉴、最低价索引
├─ grid.py                 # 固定切片直拼、GridItem 转换、对账
├─ observe.py              # 只读观察/回放 CLI 与文本记录
├─ vendor/                 # 第三方旧识别器/模板/旧 items_cache（不改）
├─ README.md               # 本文
```

`vendor/grid_recognizer.py` 只作为被内部桥接的第三方算法/资源，不是本仓契约；
新代码不通过 vendor 的类型/字典外泄，来源/许可元数据随原文件保留。未被引用的
旧 `vendor/ocr.py` 已于 2026-12-21 删除。P4 新增内容见 §10。

## 2. 一帧与抓屏（`frame.py` / `window.py` / `capture.py`）

### 2.1 `Frame` 与质量

`Frame(frame_id, batch_id, captured_at, image, quality)`（**无 `transform`**）：

- `image`：必须为 RGB、恰好 1920×1080（构造校验）；`captured_at` 为 timezone-aware UTC；
- 本类型不做缩放、裁剪或设计坐标映射；尺寸/模式不符直接抛 `ValueError`；
- `quality: FrameQuality(window_ok, foreground, stable, source, notes)`：
  - `frame_from_image` 的默认值为全 True、`source=UNKNOWN`（离线回放可自行标 `FILE`）；
  - **`capture_client` 单次实时抓屏的默认 `stable=False`**（`window_ok=True`,
    `foreground=window.foreground`）：单帧不能证明页面稳定，调用方必须重复确认；
  - 只读观察 CLI `observe_live` 已做两次抓屏（间隔 0.15 秒）：平均绝对像素差
    ≤0.75/255 才置 `stable=True`，否则保留 False 并在 notes 说明；
  - P4/P7 的真实 `EyePort.sample_page` 也必须用重复稳定确认（可复用这两条规则），
    不能只信一次抓屏。离线截图 `source=FILE`，实机 `source=SCREEN`。

### 2.2 严格 1920×1080（不做 cover 归一化/缩放/裁剪）

2026-12-20 23:xx 简化后，live 程序只支持客户区**恰好 1920×1080**：

- `frame_from_image(image, ...)`：要求 PIL 图像尺寸恰好 1920×1080；不裁剪、不缩放、
  不 resize，尺寸不符直接抛 `ValueError`。RGB 原样保留；RGBA/灰度/调色板等非 RGB
  只做 `convert("RGB")`（像素位置不变，不改变宽高）。
- `Frame` 只保存 `image` 与质量/时间信息；不再有 `transform`、`content_rect`、
  `client_origin`、`design_to_*` / `image_to_*` 等坐标映射 API。`FrameTransform`、
  `normalize_frame`、`load_frame_file` 已删除。
- 任意分辨率 cover 裁剪、居中缩放、16:9 适配与旧 1922×1112 / 2560×1440 截图的自动
  归一化均已删除；非 1920×1080 客户区在抓屏前失败（§2.3），离线截图在加载时失败。
- 旧离线夹具的裁剪/缩放只保留在测试辅助 `tests/perception_fixture_support.py`
  （供 `test_perception_frames` / OCR 回放等测试把旧截图变成 1920×1080 后调用
  `frame_from_image`），**不属于生产代码**。

`PixelPoint/PixelSize/PixelRect` 仍供窗口定位与抓屏描述屏幕/客户区矩形（`PixelPoint`/
`PixelRect` 要求非负整数坐标，因此左侧副屏/负屏幕原点暂不支持，见 §9）；它们不参与帧缩放。

### 2.3 窗口定位与只读抓屏

`window.find_game_window()` 用 ctypes 调 Win32：进程名可读时要求
`HTGame.exe`，并在标题命中“异环”时也以进程名为准；只有进程名查询不到时才退回
标题匹配（避免浏览器/同名标题误命中）。`client_rect` 严格来自 `GetClientRect` +
`ClientToScreen`（不是用 `GetWindowRect` 推算，`GetWindowRect` 含不可见边框）。
`LocatedWindow` 带 `foreground`、`minimized`、`process_name` 等。会尝试启用
per-monitor DPI awareness；不激活窗口。

`capture.capture_client(window, ...)`：

- 默认 `require_foreground=True`：窗口不在前台 / 最小化 / 客户区不是恰好 1920×1080
  时**在抓屏前**返回 `CaptureOutcome(ok=False, error=...)`，绝不拿可能被遮挡的桌面
  画面冒充游戏画面；
- 客户区必须恰好 1920×1080（宽高任一不符即在调用抓屏源之前失败；
  `require_foreground=False` 也一样）；正常时仅用
  `PIL.ImageGrab.grab(bbox=客户区, all_screens=True)` 只读抓客户区，抓屏结果必须与
  该客户区尺寸一致（否则失败）；经 `frame_from_image` 校验（非 RGB 仅 `convert("RGB")`，
  像素不变）直接构造 `Frame`。**不做 resize、裁剪、坐标映射，也没有 `client_origin`**；
- 不激活、不移动、不发输入。`find_and_capture_game()` 是“定位+抓一帧”的便利入口。
- 实机 1920×1080 窗口化验证时 `client_rect` 为 1920×1080；抓屏失败时 `error` 带
  明确原因（窗口未开、后退前台、最小化、尺寸不一致、抓屏异常）。

## 3. 页面识别与 HUD（`page.py` / `ocr.py` / `hud.py` / `observations.py`）

### 3.1 OCR 封装

`RapidOcrReader`：

- `read_image(image) -> tuple[OcrToken,...]`：全图检测+识别；坐标转为 1080p
  设计像素，按 y/x 排序，外部弱类型（None/缺字段/长度不一致）在入口校验。
- `read_region(image, OcrRegion) -> str`：固定区域**关闭检测**的 rec-only，实测约
  20ms/区域，用于读金额/等级/小槽位等。
- **RapidOCR 3.x 会记住上次调用参数**：`use_det=False` 后不显式传参会让下一次
  全图漏检。本封装每次调用都显式传 `use_det/use_cls/use_rec`，并用锁串行化。
- 全图约 3~4 秒/张（CPU）；P3 的轮询接口尚未做像素指纹/局部检测优化，实机实时性
  属于后续工作；P3 只读观察单帧可接受。

### 3.2 页面分类（`classify_page(tokens)`）

按优先级：`EXIT_CONFIRM` → `REPORT` → `AUCTION_SETTLEMENT` → `AUCTION_ROUND` →
`AUCTION_HOME` → `GAME_MAIN` → `UNKNOWN`。主要依据：

| 页面 | 关键标记 |
|---|---|
| `EXIT_CONFIRM` | “确认退出” / “是否退出当前竞拍…退出将视为放弃竞拍” |
| `REPORT` | “玩家列表” 或 ≥2 个“举报”+≥2 个 `UID:` |
| `AUCTION_SETTLEMENT` | “竞拍结束” / “最终成交价”+“实际价值” |
| `AUCTION_ROUND` | `竞拍第[1-6]回合`（中文数字也接受）；出价面板/公示动画仍是本页 |
| `AUCTION_HOME` | “开始匹配”“请选择一个拍卖场”“仪器组合”“一键补全”“当前：X场”等；确认弹窗仍归本页 |
| `GAME_MAIN` | “都市闲趣”“新赫兰德区/足迹点”“进入慢走模式”“异象委托”“大亨计划激励金”等；**不因没匹配到拍卖词就归此页**，其余为 UNKNOWN |

`HomeOverlay`：`NONE / VENUE_SELECT / INSTRUMENT_GROUP / REFILL_CONFIRM /
START_CONFIRM`。`RoundOverlay`：`NONE / BID_ENTRY`（“确认出价”+“请输入你愿意出的价格”）。
`PageMatch(page, round_no, confidence, signals)` 的 `round_no` 仅回合页为 1..6。

### 3.3 `ReadOnlyInterpreter`

`interpret(image: RGB 1920×1080) -> ScreenRead`：输入是**严格 1920×1080 客户区图**，
不做缩放/抓屏/输入；缓存最近一张相同字节图的全图 token。`ScreenRead` 包含
`page`、`tokens`、按页面填充的 `round_hud/setup_hud/settlement_hud/report_hud`
（对应页面之外为 `None`）与汇总 `issues`。`issues` 是“未读到/不一致”的诚实说明，
不代表一定阻断（例如局内画面无法映射官方角色名时 assistant=UNKNOWN 是已知边界）。

### 3.4 回合 HUD（`RoundHudObservation`）

| 字段 | 口径 |
|---|---|
| `round_no` | “竞拍第N回合” |
| `buff` | 标准对局 / 天黑了 / 一首情报 / 加倍！/加倍！！！/ 闪耀之心 / 福利多多；感叹号优先 NFKC 后数，无法判定不猜 |
| `box` / `venue` | 16 个 `BoxType` 完整名匹配；由盒子容器字推导会场（保险箱→真珠场，宝箱→珊瑚场，包裹→海贝场）；box 读不到 venue=None |
| `system_estimate` | 右上“当前估价”的数字区域；只裁数字做 rec-only（不匹配“估价”字样），取开头合法金额并忽略区域边缘背景噪声；0=未读到 |
| `assets` | 右上“我的资产” |
| `countdown_seconds` | 顶部 `mm:ss`；0=未读到 |
| `infos` | 中央情报窗口 → 现有 `InfoObservation` 子类（见下） |
| `players` | 固定 4 人、按 1~4 楼；`Player(name, assistant, is_myself, has_exited, bidding_history[6], instrument_history[6])` |
| `display_mode` | `NORMAL` / `BID_REVEAL_PARTIAL` / `BID_REVEAL_COMPLETE` |
| `history_complete` | 正常槽位布局且已完成回合的 `bidding_history` 全读到= True；公示动画=False |
| `revealed_bids` | 长度 4 的 `RevealedBid | None`（`kind=AMOUNT/RANK`，0 金额是合法值，None 才是未揭示） |
| `overlay` | `RoundOverlay` |
| `issues` | 读取缺失/不一致等 |

**玩家识别与历史**：

- 自己是**橙色名牌**像素判定（x130..430，各行 y 带；橙色占比阈值 0.05；实测自己
  19~26%、其他人 0%），不按固定行；找不到时 `RoundHudObservation` 仍有 4 人但
  无 `is_myself=True`，adapter 会拒绝组装。
- 昵称可含数字（如 `614`）、长数字昵称和徽章（`218022109070#39`）、全角括号；
  逐行 rec-only + 全图 token 兜底。OCR 漏半边括号等只影响显示名，不参与模型。
- 普通布局：每行 1~5 个槽位，只有 `round_no-1` 之前的已完成回合写进
  `bidding_history`；当前/未来保持 0。普通局读金额（`700K`/`1.25M`/`888.89K` →
  整数近似；旧规则：缩写有 ±1K 级误差，不伪称精确）。
- **`天黑了` R2+ 的正常槽位**（2026-12-20 21:51 实机确认）：上一回合槽显示仪器
  图标，槽下是**彩色药丸 + 白字名次**（如蓝底 3 / 橙底 2 / 红底 1 / 绿底 4），
  不是金额，也不是公示动画的“第N名”。`_read_dark_rank_pill` 按高饱和药丸 +
  白字 mask 读出 1..4 并置 `is_rank=True`，只在 `buff=DARK` 时启用；全图漏检
  3/1、rec-only 把红底 1 读成 0、把绿底 4 读成 6 的帧均按名次药丸纠正。药丸
  存在但数字读不清时 fail-closed，不退回单次 rec-only 猜。真实 DARK 已退出
  的 0 尚无夹具，当前会按未读全拒绝，不伪造成名次。公示动画仍是居中大号
  “第N名”/金额，走 `revealed_bids`；正常槽位中 0=已退出。
- 槽位完整读取失败，或全图/局部历史读数冲突、且黑底白字药丸字形复核也不能
  确认任何一方时，`history_complete=False` 并记 issue；不伪造历史，**adapter
  不放行带此类 issue 的 HUD**（见 §5）。冲突仲裁：
  - K/M 缩写：全图优先（局部 rec-only 常丢前导数字，如 `888.89K`→`88.89K`），
    不因局部不一致否掉历史完整；
  - 非缩写（如 `0`、小整数）：调用 `_read_history_glyph_value` 重建黑底白字
    药丸字形再读，只有与全图或局部一方一致才采用并放行；复核不一致仍拒绝。
    2026-12-21 22:44 实机：R2 第 2 位玩家 R1 已退出槽显示「0」，全图 0、局部
    rec-only 四次都读成「1」，旧逻辑因 `0` 非缩写直接 `history_complete=False`
    卡住 R2；字形重建读回 0，采用全图后历史为
    `[580690, 0, 790000, 444440]`，退出状态 `[False, True, False, False]`。
    原始置信度：全图 token「0」为 0.99958，旧局部 rec-only 的「1」只有 0.23185
    （同帧另外三行 rec 置信度 0.889/0.916/0.743）；`read_region` 只返回文本、
    不返回 score，故该低置信误读此前被当成正常局部读数。旧 `rec` 传入的是
    85×50 的整条历史带（含上方藏品格下缘与下方分隔），`use_det=False` 没有文字
    行检测框，也是 rec-only 失真更重的原因；黑底白字药丸字形重建可稳定读回 0。
  - **局部 rec-only 裁切收紧**：`_history_value_region` 只取纯黑底数值条，
    实测五个连通框为 x=`146+78×col`..`214+78×col`（68px 宽）、y=行带顶
    +16..+36（20px 高）；正好切在圆角/抗锯齿边缘会读成「0)」，四边各内缩
    1px 后为 66×18。失败帧 row2 从旧 `[140,225)×[440,490)` 85×50 收紧为
    `[147,213)×[457,475)`，`read_region` 直接读回 `0`（同帧另外三行及历史
    缩写/含1出价/R3 夹具也仍全对）；`_read_history_glyph_value` 与全图/局部
    冲突仲裁继续保留作安全网。
- **天黑了第 2 回合起**：`Player.bidding_history` 是名次，不能用来填
  `BiddingModelInput.own_bidding_history`（契约要求它始终是本人实际出价金额）。
  感知可构造 `RoundObservation` 供估价，但 `bidding_input_from_read` 必须收到
  调用方另行给出的 `own_bidding_history`（来自本人出价记录/动作上下文），否则
  拒绝——绝不把“第 1 名”当 1 金贝铢。
- `instrument_history` 当前只置占位 0（现行模型不参与计算）；`assistant` 局内
  无法映射 → UNKNOWN（见 §9）。`has_exited`：已完成历史出现 0，或公示金额 0。
- 当前/未来回合历史占位非 0 会被 adapter 拒绝。

**公示动画（出价/名次展示）**：用户确认 1~4 楼依次动画展示；只接受完整展示帧。

- 有槽位数字 → `NORMAL`；无槽位且为居中大号金额/`第N名` → 公示模式；
- 四个玩家都有效 → `BID_REVEAL_COMPLETE`；不足 → `BID_REVEAL_PARTIAL` 并记 issue；
- 公示布局**没有历史槽**，`history_complete=False`，`bidding_history` 保持 0，
  当前回合值只放 `revealed_bids`；**partial/complete 公示都不能当完整回合快照**。
- 实测：`出价完全展示` = [888888, 320000, 890000, 0]；`出价展示中` = [1350000,
  590000, None, None]；`天黑了-名次完全展示` = [1,4,2,3]（第1/第4/第2/第3名）；
  `天黑了-名次展示中` = [3,4,2,None]。
- 出价输入面板（`BID_ENTRY`）会遮住底部 buff/box/venue，故这些字段=None 并记
  issue；其历史槽仍可读（用于观察，不能组装完整回合观测/模型输入）。

**中央情报 → `InfoObservation`**：按现有子类：`TotalCount`（总件数）、
`TotalCells`（总格数）、`TierCount`（紫色/金色等总数量）、`TierAvg`、`TierSum`、
`TierCells`、`TierSetCount`（紫/金/红合计）、`CellsAvg`（9 格/2 格平均）。
“本局内…”拍卖师公开情报 `is_public=True`，角色/仪器私有 `False`；只输出当前
可见条目，可重复/可合并（`merge_info_observations` 供跨回合累积）。OCR 漏标点
的容错在 `parse_info_statement`；不认识的“本局内…”句不冒充某类情报，记 issue。
`CellsAvg` 的格数匹配同时接受阿拉伯数字与中文数字（如“九格藏品”“二格藏品”，
以及“9格/2格”）；2026-12-21 R3 实机原文为“本局内九格藏品的平均价值为51,372。”。

### 3.5 准备页、结算页、举报页

- **准备页**（`SetupHudObservation`）：`overlay`、`venue`、`assistant`、
  `instrument_group`、`assets`。主页实测：真珠场 / 小吱 / 至尊仪器组 /
  228,251,331。`选择会场` 弹层只判 overlay 与资产（当前选中项无可靠标记→None）。
  `仪器栏` 弹层：P7（2026-12-20）更新后 `初级泛用仪器组` 已录入并可完整确认
  （GENERAL_BASIC）；已使用版顶部 `至尊仪器组`→SUPREME；旧清单里未录入的
  `初级数据/中级泛用/中级价值/中级数量` 仍为 `group=None`。两个确认弹层
  （一键补全/开始匹配）背景被模糊，只
  判 overlay。**可用仪器清单**需要仪器栏“已使用”语义；P3 没有从弹层可靠读取
  `available_instrument_ids`；P4 曾用 `adapter.setup_observation_from_read` 接收，
  该适配器已随旧准备路径于 2026-12-21 删除，现行真实准备由 `LiveSetupController`
  通过 `quick_probe` + `GameHand` 分步动作完成。
- **结算页**（`SettlementHudObservation`）：`winner_name`、`deal_price`、
  `actual_value`、`profit_loss`（可负）、`bonus`、`system_estimate`、`assets`、
  `assistant`、`issues`。会校核 `actual-deal == profit` 以及
  `actual == system_estimate`。实测：我拿下 1,170,000/628,180/-541,820/bonus 0；
  别人拿下 2,888,888/1,773,092/-1,115,796/bonus 111,579；结算大图
  5,200,000/12,984,511/7,784,511/bonus 0。**`result` 必须由 adapter 用
  `self_name` 判定**（本项目截图/上下文中读取；不猜），当前版本没有流拍截图。
  adapter 会再校验利润等式、实际价值=估价、拒绝任何“不一致/矛盾”告警，并按
  标点/空白归一化后**精确**比较 winner 与 self_name（不靠子串模糊猜）。
- **举报页**（`ReportHudObservation`）：当前版本**只有 3 行对手，不含自己**，
  每行 `uid/name/level/level_read_ok`。实测三行：(入,216003401031,59)、
  (再睡一觉,215029475034,59)、(愿卿顺遂无忧,215087316011,0)。全图 OCR 会漏等级
  和昵称，必须逐行 rec-only；`level_read_ok` 区分“真 0（退出）”与“没读到”，
  adapter 任一行未读成功就拒绝映射为退出证据。等级只接受纯数字：`O/o/〇/○`
  不猜成 0；数字 0 还需同一框独立重读仍为 0。`ReportObservation` 的
  `player_index` 由 adapter 用上一回合**非自己玩家昵称唯一匹配**（见 §5）。

## 4. 完整网格采集（`grid.py` / `catalog_bridge.py`）

### 4.1 输入协议（采集责任在调用方）

```text
merge_grid_pages(pages, *, system_estimate, buff, frame_ids=(), round_no=0,
                 bridge=None) -> GridCaptureResult
```

- `merge_grid_pages` 是网格合并的**唯一入口**（无 `layout` 参数）；
  `observe.merge_observed_grid` 只是把 3 个 `Frame` 转成 `pages` 并做校验的薄包装（§6）。
- 输入必须恰好 3 张 **1920×1080 RGB**：依次为**滚到最顶、中间、滚到最底**，同一
  回合、无弹窗；感知层不滚动/不点击。P4/P7 负责把滚动条准确点到这些位置（见
  [agent/README.md](../agent/README.md) §6）；非 1920×1080、非 RGB 或页数不符直接抛
  `GridCaptureError`。
- **固定切片直拼（2026-12-20 23:xx 起的现行实现）**：三张 1920×1080 原页按固定框裁切：

  | 页 | 切片框（左闭右开） | 行（1 基） | 尺寸 |
  |---|---|---|---|
  | 顶（TOP） | `(1313, 212, 1879, 665)` | R1–R8 | 566×453 |
  | 中（MIDDLE） | `(1313, 212, 1879, 774)` | R9–R18 | 566×562 |
  | 底（BOTTOM） | `(1313, 381, 1879, 775)` | R19–R25 | 566×394 |

  三片**无重叠**依次直拼为 **566×1409**，再贴到 `1920×1622` 黑色画布 `(1313,212)` 处，
  以 `GRID_ORIGIN_X=1313.86`、`GRID_ORIGIN_Y=212.25`、`GRID_CELL_SIZE=56.29`、
  `rows=25`（`row_offset=0, check_phase=False, refine=False`）调
  `vendor.grid_recognizer.recognize_frame` 做识别（内部细节，新代码不直接调 vendor）。
  常量：`GRID_SLICE_BOXES`、`GRID_SLICE_ROW_RANGES`（`(0,8)/(8,18)/(18,25)`）、
  `GRID_STITCHED_BOX=(1313,212,1879,1621)`、`GRID_CANVAS_SIZE=(1920,1622)`、
  `GRID_VIEW_BOX=(1313,212,1879,776)`。
  2026-12-21 R1 实测按用户 PS 逐像素比对修正：顶页下边界 +2px（663→665，补齐上缝
  行界框）；中页下边界 -2px（776→774，避开 y=775 视窗底边暗行及下方边线）；
  底页下边界 -1px（776→775）。原 564px 中页会把一条 1px 暗边粘在 row17/18 接缝，
  将跨缝的 4×4、2×3 切成 2×4、1×3；修正后原失败帧回放 14 件、EXACT 179,142。
- **不做**中页偏移搜索/自动对齐、coverage/缺行检查、重复页/空页拦截；也不再有“固定优先 +
  旧自动对齐 fallback”。三页由固定滚动点击产生，**小仓（中/底页几乎相同）或空仓（全黑）
  也信任抓图、照常直拼识别**；空仓结果为 0 件、`complete=True`，无估价时 `NO_ESTIMATE`。
  `complete` 仅由识别转换结构（`conversion.complete`）决定；`verified` 仍严格要求
  `complete=True`、`reconciliation.status is EXACT` 且 `conversion.issues` 为空。
- 纯网格裁切：`GRID_VIEW_BOX` 是 10 行可视窗 **566×564**（右边框 +2），
  `GRID_STITCHED_BOX` 是 25 行整仓 **566×1409**；`live_eye` 只用前者
  比较帧稳定性与保存 debug 单页图，debug 拼接图取后者，不含 HUD/倒计时/滚动条。
- 历史（**旧实现，已在 2026-12-20 23:xx 简化中删除**）：`merge_fixed_grid_pages`、
  `grid_fixed_slice_boxes`、`grid_view_crop_box`、`grid_canvas_crop_box`、
  `merge_grid_pages(layout=...)`、中页自动对齐（如旧 289/563/559px 偏移）、coverage
  检查与旧自动对齐 fallback 均不再存在，不得作为现行 API 使用。

### 4.2 转换、结构完整性与截断

- 无“覆盖重建”步骤：25 行直接来自三片固定切片。`complete` 只表示识别转换结构完整
  （`conversion.complete`），不代表识别全对；小仓/空仓不因页间重复或内容为空而失败。
- vendor 识别 → `RecognizedBlock` → `grid_items_from_recognized`：
  - 已知身份：`pos + shape + item_id + value + quality + item_type`（shape 用实际
    检测 w/h = cols/rows）；
  - 灰色轮廓（品质未知）：`pos + shape`；
  - 彩色但身份未知：`pos + shape + quality`；
  - 1×1 彩色无图标（`no_shape=True`）：`display + quality`（不冒充 1×1 藏品）；
- debug JSON 的位置键为 `pos` / `display`，两者**语义互斥**：两个键始终都输出，
  但只有一个非 `null`、另一个为 `null`。非空值均为 `{"row": r, "col": c}` 的
  **0 基网格坐标**（`row+1`/`col+1` 即 1 基）：
  - 轮廓已知：`pos` 是占位矩形左上角、`display=null`，`shape=[rows, cols]`；
  - 仅 1×1 品质彩格：`pos=null`、`display` 是彩格所在格，`shape=None`
    （真实轮廓/左上角未知）。
  同一项的 `pos` 与 `display` 不会同时非空；统一由 `grid_item_debug_dict` 生成。
  旧的 `row/col`/`anchor` 字段已移除。
- 令 `complete=False` 的结构问题：`truncated=True`（不输出该块，记 issue 并跳过）、
  越界/尺寸超过 5×5、`no_shape=True` 但非 1×1、颜色文字不可识别、形状已知藏品的轮廓
  重叠（重叠区域按 `INCOMPLETE` 保守对账）。
- 只记 issue、不令 `complete=False` 但会令 `verified=False` 的问题：低置信身份
  （`score<0.65`）、`partial=True`（vendor 的局部匹配，仍输出但计 issue）、图鉴 shape
  mismatch、模板身份无法桥接（保守降级为形状+品质）、颜色品质与图鉴不一致。
- `verified = complete and status is EXACT and not conversion.issues`；任何 conversion
  issue（含上面只记 issue 的项）或对账 issue 都会令 `verified=False`，adapter 默认不放行。
  输出按位置稳定排序；形状已知藏品不重叠。
- `catalog_bridge`：旧 227 个模板名全部映到新图鉴（214 归一化同名 + 11 品质/价值/
  形状 + 2 名称包含）。**`自由数据线` 旧模板/旧缓存为 3 宽×1 高，新图鉴
  `shape=[3,1]`（rows=3,cols=1），方向不一致**；bridge 返回 `shape_matches=False`
  并记 issue，身份仍按同名——需在图鉴/模板数据上最终裁定。最低价用返回结果对象
  `MinValueResult(found,value,item_ids)`（非 `int|None`）。

### 4.3 与“当前估价”对账

`reconcile_grid(items, system_estimate, buff, *, bridge, grid_complete, ...)`；对每件：
- 已确认身份 → 图鉴 `value`；对应品质的加倍 buff ×2；
- 有 shape+quality（已确认轮廓与品质）→ 同品质同形状图鉴最低价，再按品质 ×2；
- 只有 shape（灰轮廓）→ 同形状任意品质最低价，品质未知不叠倍率；
- 只有 quality（display，1×1 品质彩格）→ 同品质 **1×1** 图鉴最低价**原值**，
  不叠场地倍率，也不是该品质全形状最低价（2026-12-21 R2 实测：2 个红色彩格各
  50,000，不是 29,977；差额 40,046 正来自旧口径）。同日第二局 R2 实测：紫色彩格
  按原值 1,988 计入；若按 “加倍！” ×2 成 3,976，下界会多 1,988、复现
  `delta=-1,988`。`display` 仍不冒充已知形状的 1×1 藏品；
- 无值可算 → 计入 `uncounted`，状态 `INCOMPLETE`。
`PURPLE_DOUBLE` 对已确认身份或形状+品质的紫色藏品 ×2、`GOLD_DOUBLE` 对金色同理；
只有品质的 1×1 彩格最低价不翻倍，其它 buff 不加成。
`lower_bound=known_value+unknown_value`；`delta=system_estimate-lower_bound`（有符号）。

| `GridReconciliationStatus` | 含义 |
|---|---|
| `EXACT` | 结构完整、system_estimate>0 且 lower_bound 完全相等 |
| `MISMATCH` | 结构完整、estimate>0 但两者不等，detail 给 delta 与原因 |
| `NO_ESTIMATE` | 结构完整且 system_estimate==0（未读到），不强行对账；即使有不可计价件也先归此状态 |
| `INCOMPLETE` | 转换结构不完整（`grid_complete=False`）→ 始终 INCOMPLETE（即使 estimate==0）；或结构完整、estimate>0 但有不可计价件 |

`GridCaptureResult.verified = complete and status is EXACT and not conversion.issues`；
**`NO_ESTIMATE`/`MISMATCH`/`INCOMPLETE` 永不 verified**。`complete` 只由
`conversion.complete` 决定（识别转换结构完整，不含覆盖率判断）；
低置信身份、`partial=True` 局部匹配、图鉴 shape 冲突等会进入 `conversion.issues`，
即使总和对上也令 `verified=False`。`verified` 是 adapter 默认放行条件。
`GridCaptureResult` 含 `items/pages/complete/verified/reconciliation/issues/
conversion_issues/round_no/system_estimate/buff/canvas`（**无 `layout`**；
`conversion_issues` 与合并后的 `issues` 分开保留转换阶段问题）。
`GridPageObservation` 只有
`page_index/role/sampled_rows/frame_id/has_frame_id`；固定切片下三页 `sampled_rows`
分别为 `0..7`（顶 R1–R8）、`8..17`（中 R9–R18）、`18..24`（底 R19–R25）。
单页诊断 `recognize_single_grid_page` 已删除；`merge_grid_pages` 要求三页完整输入。

### 4.4 真实图实测（旧实现历史证据 + 2026-12-20 固定切片现状）

> **历史证据（旧实现，已在 2026-12-20 23:xx 简化中删除）**：下表
> 2026-12-19 的“中间/底 offset”列来自已删除的自动中页对齐/覆盖重建；
> `旧三页（2560×1440→1080p）` 还依赖已删除的 cover 归一化与旧 2560 截图三页测试。
> 这些旧路径/旧测试不再属于现行实现，数值仅作为当时记录保留，不得当作现行流程或
> 回归门槛。

| 组 | 中间/底 offset | 件数 | known + unknown = lower_bound | 估价 | delta | 状态 | complete/verified |
|---|---|---:|---|---:|---:|---|---|
| 旧三页（对局2，2560×1440→1080p） | 289.0 / 844.35 | 12 | 107,395 + 912 = **108,307** | 108,307 | 0 | EXACT | True/True |
| 新网格三页（R1 天黑了） | 563.0 / 844.35 | 17 | 162,545 + 3,451 = **165,996** | 165,996 | 0 | EXACT | True/True |
| 结算三页（全揭盲 R1，S 评级） | 559.0 / 844.35 | 57 | 12,982,926 + 6,063 = **12,988,989** | 12,984,511 | **-4,478** | MISMATCH | True/False |

- （旧实现时期）旧/新三页 `issues=()`、无重叠/越界/截断，可放行到模型输入（新三页
  已实跑真实 `single_cell_average` + `simple_linear`；旧三页回归已随旧对齐删除）。
- （旧实现时期）**结算全揭盲网格 1×1 被粉色勾选遮罩覆盖**，当时有 4 件无身份 1×1
  （3 紫 + 1 白，最低价合计 6,063）和 4 件低置信身份（score 0.600~0.632）；下界
  反而高于实际价值 4,478，按规则如实报 `MISMATCH`、`verified=False`，未用估价反推
  身份。该旧结果已被 P7 的勾选徽章遮罩匹配修正（§11.3）：当前固定切片结算三页
  57 件、EXACT 12,984,511、`verified=True`。
- `出现大红` 等单页只能用于页面/HUD/诊断，不是完整整仓：`merge_grid_pages` 要求
  恰好三页；旧单页诊断 `recognize_single_grid_page`（恒不完整）已删除。

**固定切片现状（2026-12-20 23:xx 起）**：旧中间页已重排为
`tests/fixtures/p7_extra/固定切片-回合-中.png` 与 `固定切片-结算-中.png`（固定
R9–R18 中间页；**仅网格区有效，网格外为黑**，只用于三页网格合并/识别回归，
页面/HUD 仍读原始截图），顶/底页与 HUD 沿用原图。当前 `test_perception_grid` +
`test_p7_fixed_grid` 共 34 项：回合三页 17 件 EXACT **165,996** / `verified=True`；
结算三页 57 件 EXACT **12,984,511** / `verified=True`（P7 勾选徽章遮罩匹配，见
§11.3）；小仓 12 件 EXACT **30,936**；三页全黑空仓 0 件、`complete=True`、
`NO_ESTIMATE`。以上全部走固定切片，无自动对齐/覆盖/重复页/单页路径。

## 5. 适配器（`adapter/perception.py`）

- `round_observation_from_read(read, grid, *, assistant=None, require_verified=True,
  used_instrument_this_round=None)` → `RoundObservation`。拒绝：非回合页、页面/
  HUD 回合不一致、任何弹层（含 `BID_ENTRY`）、**除已知无害
  `assistant: …（置 UNKNOWN）` 外的所有 HUD issue**（历史/全图局部冲突、多行
  橙名牌、情报解析失败、字段未读等一律 fail-closed）、公示模式/历史不完整、
  round 不一致、网格 incomplete/（默认）未 EXACT 或 `verified=False`、buff/venue
  缺失、页面估价与网格估价/buff 冲突、玩家 4/自己数不对、当前/未来历史占位
  非 0、instrument_history 非 0。可选 `assistant` 由上一帧 Setup 的 `小吱` 等
  补齐本人角色；`used_instrument_this_round` P3 默认 None（画面无可靠字段，
  P4/P7 可由本人动作回执显式提供；不猜）。
- `estimation_input_from_read` / `bidding_input_from_read`：复用 `adapter.inputs`
  的 `build_estimation_input`/`build_bidding_input`（预算/总格数/高价值身份规则
  不重写；`players` 可传经过举报/退出合并后的玩家）。**天黑了 R2+** 时
  `bidding_input_from_read` 必须传 `own_bidding_history=本人实际出价金额`；
  P2 的 `build_bidding_input` 同样拒绝缺失该参数，绝不把名次当金额。
- `report_observation_from_read(report_read, round_read)` → `ReportObservation`：
  3 行必须全有 `level_read_ok=True`；**每行昵称必须唯一匹配到上一回合的非自己
  玩家**；匹配不了、有歧义、行数不符或等级未读一律拒绝，**不再按位置/顺序猜**。
  实测 4 楼局→`[(1,59),(2,59),(3,0)]`。当前版本 UI 只显示 3 名对手；若以后
  昵称被修改/重名/UI 变更，需要复核（不会静默误挂退出）。
- `settlement_observation_from_read(settlement_read, grid, *, self_name,
  require_verified_grid=True, expected_round=0)`：必须给 `self_name` 才判
  `SELF_WON/OTHER_WON`（归一化后精确相等）；要求必需字段全部读到、利润=
  实际-成交、实际=当前估价、无一致性告警；`actual_value` 与网格估价一致；
  默认要求网格 complete+verified+EXACT+delta=0（`require_verified_grid=False`
  仍要求 complete，仅用于人工复核）；空胜者（无法区分流拍/漏读）拒绝、不猜
  NO_SALE。`self_name` 来自上一回合/运行上下文。
- 旧 `setup_observation_from_read(read, *, ...)`：已随旧准备路径于 2026-12-21 删除；
  真实准备由 `app.live_setup.LiveSetupController` 直接构造 `SetupObservation`。
- `page_observation_from_read(read, quality)` → 中枢 `PageObservation`（把
  FrameQuality 的 stable/foreground/window_ok 传过去）。
- 所有拒绝用 `PerceptionAssemblyError`，带具体原因，不静默修值。

## 6. 只读观察模式与离线回放（`observe.py`）

```powershell
$env:PYTHONPATH='src'
# 单张 1920×1080 客户区截图 → 页面/HUD 文本报告（非该尺寸会拒绝）
python -m nte_auction.perception.observe --image tests/fixtures/p4_extra/拍卖主界面-一键补全确认.png
# 实机只读一帧：要求异环窗口在前台；不在前台/未打开时拒绝抓屏，不激活、不输入
python -m nte_auction.perception.observe --live --record-dir data/p3_live
# 同回合三页网格回放（三张 1920×1080 图都先做页面/回合校验，必须同一回合；固定切片直拼）
python -m nte_auction.perception.observe --grid 顶-1920x1080.png 中-1920x1080.png 底-1920x1080.png
# 网格 + 真实模型重放：RoundObservation → EstimationModelInput → single_cell_average
# → BiddingModelInput → simple_linear
python -m nte_auction.perception.observe --grid 顶-1920x1080.png 中-1920x1080.png 底-1920x1080.png --replay-models --record-dir data/p3_grid
```

- `--image` / `--grid` 的离线截图必须本身就是 **1920×1080**：`load_observation_frame` /
  `observe_image` 只接受该尺寸（`frame_from_image` 尺寸不符抛 `ValueError`），不缩放、
  不裁剪。CLI 已删除 `--content-rect` 选项以及 `infer_content_rect` / `parse_content_rect`；
  旧 1922×1112 / 2560×1440 截图（如 `new_shot/网格-顶/中/底.png`）**不能直接喂给 CLI**，
  需先由测试辅助（`tests/perception_fixture_support.py`）或人工裁成 1920×1080 客户区；
- `--record-dir DIR`：写 `*_frame.png`（原尺寸 1920×1080）、`*_report.txt`；网格另写
  `*_grid_canvas.png`（1920×1622 固定切片拼接 canvas，网格外留黑）；
- 输出只读文本：帧号/批次/UTC 时间、质量、页面/回合/置信度、HUD、对账、
  items/issue。`--live` 失败时退出码 1 并打印窗口状态；无游戏/不在前台不抓屏。
- `--live` 会连续抓两次（间隔 0.15s，前后按句柄重查前台/最小化/客户区几何）：
  平均像素差 ≤0.75/255 才置 `stable=True`，否则保留 `stable=False` 并在 notes
  说明；单次 `capture_client` 默认 `stable=False`。`--grid` 对三帧要求同
  `batch_id`、质量可信且来源一致（库入口校验），并额外逐页 OCR 校验同一回合。
- 本模块不 import 任何输入/点击模块；“能看、能记录、绝不输入”。
- `--grid` 会对三张图逐张 OCR 校验页面/回合，因此约 3 次全图 OCR + 网格识别；
  网格合并走 `merge_observed_grid` → 固定切片 `merge_grid_pages`（§4.1），不做对齐/覆盖推断。
  `--replay-models` 使用当前版本真实模型和默认 `BudgetRule()`（仅供回放验证；
  正式运行由 P7 装配配置预算）。

## 7. 离线夹具与测试（`tests/`）

- 当前版本夹具：`tests/fixtures/new_shot/` 共 30 张 1922×1112 截图：28 张在
  `FullFixtureGalleryTest` 的完整 OCR 回放清单内（含首页/弹层、回合、出价/名次公示、
  举报、退出确认、结算、三页网格、大红、天黑了、大世界/地图/都市闲趣），另 2 张
  `QQ_2026-12-20_21-30-{24,34}.png` 是 §5.7 的仪器卡手测截图。它们都是**离线测试
  夹具**：测试辅助以 `(1,31,1921,1111)` 裁出 1920×1080 客户区后再交给
  `frame_from_image` / `load_observation_frame`；**生产 live 路径既不裁剪也不接受
  1922×1112**。
- 旧夹具：`tests/fixtures/screenshots/真实全屏截图/` 7 张 2560×1440 全屏截图，
  只由测试辅助缩放到 1920×1080 用于旧 OCR 页面分类回放，已不用于网格三页回归。
  `对局网格采样/1~3.png` 是 375×976 的 JPEG 旧调试截片（扩展名*.png、带手写数值），
  不是完整窗口，不纳入整屏回放。
- `tests/perception_fixture_support.py`：旧离线夹具的加载/裁图/缩放测试辅助
  （`load_new_shot*` / `load_old_shot*` / `load_fixture_frame` 等），只在 `tests/`
  使用，**不属于生产代码**；live 程序严格 1920×1080。
- 固定切片夹具：`tests/fixtures/p7_extra/固定切片-回合-中.png`、`固定切片-结算-中.png`
  是把旧手动中间页重排到固定 R9–R18 的 1920×1080 中间页（顶/底页与 HUD 沿用原图）；
  `固定切片-小仓-{顶,中,底}.png` 是 23:01 小仓实机采样。
- 测试（unittest）：

```powershell
$env:PYTHONPATH='src'; $env:PYTHONDONTWRITEBYTECODE='1'; $env:PYTHONIOENCODING='utf-8'
python -m unittest tests.test_perception_frames tests.test_perception_hud `
  tests.test_perception_grid tests.test_perception_replay tests.test_perception_cli `
  tests.test_perception_p4 -q
# 全量 28+7 张真实 OCR 页面分类（约 1.5~2 分钟）
$env:NTE_PERCEPTION_FULL_REPLAY='1'
python -m unittest tests.test_perception_replay.FullFixtureGalleryTest -v
```

**2026-12-21 按 [测试规范](../../../docs/测试规范.md) 清理后**仅保留真实夹具/实机回归
（原纯函数解析、合成 OCR、感知适配器、实时抓屏守卫等局部单测已删除，清理前计数见
[待删除测试清单](../../../docs/待删除测试清单.md)）：

- `test_perception_hud`（22 项）：代表图真实截图 + 真实 RapidOCR 回归。
- `test_perception_grid`（9 项）：固定切片、真实回合/结算三页 EXACT 对账与输入校验；
  含 2026-12-21 标准局与「加倍！」局 R2 真实失败帧回放（后者验证纯品质紫彩格
  不叠倍率，见 §4.3），以及 2026-12-21 21:24 R1 跨 row17/18 拼接缝真实失败帧回放。
- `test_perception_p4`（11 项）：真实 P4 截图（无仪器组主页/仪器面板/出价金额/仪器列表）
  与真实主页→领域观测适配。
- `test_perception_replay`（9 项）：固定切片三页→真实模型输入/输出、举报映射、结算值；
  `FullFixtureGalleryTest` 可选全量页面分类（含旧 2560 截图，由测试辅助缩放）。
- `test_perception_cli`（3 项）：1920×1080 输入校验、`--image` 记录与 `--live` 失败路径。
- `test_perception_frames`（9 项，边界项保留）：真实夹具裁剪/缩放辅助验证。
- P7 真实夹具与实机回归：`test_p7_real_fixtures`、`test_p7_quick_probe`、
  `test_p7_settlement_grid`、`test_p7_fixed_grid`、`test_p7_live_eye`、`test_p7_live_setup` 等。

P4 实机采集截图在 `tests/fixtures/p4_extra/`（21 张 1920×1080 客户区图）。
- **实机只读核对**（2026-12-19，当前版本窗口化 1920×1080；最终版守卫复测时间
  21:32 本地）：
  - 21:12 拍卖主界面：`AUCTION_HOME / 真珠场 / 小吱 / 至尊仪器组 / 资产
    223,146,173`；
  - 21:13 R1：`AUCTION_ROUND 第1回合 / 天黑了 / 奇趣的保险箱 / 真珠场 / 当前
    估价 306,245 / 资产 223,116,173 / 倒计时 34 / 自己=第1行爱愿妖精 / 对手
    愧时、星阳、魂`；
  - 21:32 最终版（新增逐帧前台/几何复检与两帧稳定性后）：第一次连续抓屏因画面
    差异超阈值保持 `stable=False`，随即重试得到 `source=screen`,
    `[window_ok,foreground,stable]` 的 R1：`标准对局 / 古典的保险箱 / 真珠场 /
    当前估价 153,223 / 资产 223,076,173 / 倒计时 26 / 自己=第1行爱愿妖精 /
    对手 纺希、梭哈的时崎狂包、空灵`。
  - 全部只读：未点击、未按键、未滚动、未激活窗口。`--live` 只抓当前单帧（顶部
    网格可见）；完整三页网格、对账与模型重放来自本轮实机拍摄的
    `网格-顶/中/底.png` 离线回放（P3 无滚动输入）。

## 8. 公开入口速查

- `frame`: `Frame`, `FrameQuality`, `FrameSource`, `frame_from_image`（严格 1920×1080）,
  `FRAME_WIDTH`/`FRAME_HEIGHT`/`FRAME_SIZE`, `PixelPoint/PixelRect/PixelSize`。
  `FrameTransform`、`DesignPoint`、`normalize_frame`、`load_frame_file` 已删除。
- `window`/`capture`: `find_game_window`, `find_game_windows`, `LocatedWindow`,
  `recheck_located_window`, `capture_client`, `find_and_capture_game`, `CaptureOutcome`。
- `ocr`: `OcrToken`, `OcrRegion`, `OcrReader`, `RapidOcrReader`。
- `page`: `classify_page`, `classify_home_overlay`, `classify_round_overlay`,
  `PageMatch`, `HomeOverlay`, `RoundOverlay`（含 `INSTRUMENT_LIST`）,
  `find_round_number`.
- `hud`: `ReadOnlyInterpreter`, `ScreenRead`, `RoundHudObservation`,
  `RoundDisplayMode`, `RevealedBid`, `RevealedBidKind`, `SetupHudObservation`,
  `SettlementHudObservation`, `ReportHudObservation`, `ReportRowObservation`,
  `detect_self_player`, `read_bid_amount_hud`, `read_instrument_panel_hud`,
  `BidAmountHudObservation`, `InstrumentPanelObservation`,
  `InstrumentPanelRow`。
- `observations`: `INSTRUMENT_UI_LABELS`, `instrument_id_from_ui_text`（P4 仪器
  文案→枚举显式映射）；`RoundOverlay` 等页面枚举由 `page` 导出。
- `grid`: `merge_grid_pages`（唯一合并入口）, `reconcile_grid`,
  `grid_items_from_recognized`, `grid_item_debug_dict`, `GridCaptureError`, `GridCaptureResult`,
  `GridItemConversion`, `GridPageObservation`, `GridPageRole`, `GridReconciliation`,
  `GridReconciliationStatus`, `RecognizedBlock`；常量 `GRID_ORIGIN_X`, `GRID_ORIGIN_Y`,
  `GRID_CELL_SIZE`, `GRID_VIEW_BOX`, `GRID_STITCHED_BOX`, `GRID_CANVAS_SIZE`,
  `GRID_SLICE_BOXES`, `GRID_SLICE_ROW_RANGES`。
  `merge_fixed_grid_pages`、`grid_fixed_slice_boxes`、`grid_view_crop_box`、
  `grid_canvas_crop_box`、`recognize_single_grid_page`、`evaluate_grid_coverage`、
  `GridGeometry`、`DEFAULT_GRID` 均已删除。
- `catalog_bridge`: `LegacyCatalogBridge`, `CatalogLookup`, `MinValueResult`.
- `observe`: `load_observation_frame`（仅 1920×1080）, `observe_image`, `observe_frame`,
  `observe_live`, `merge_observed_grid`, `describe_screen`, `describe_grid`, CLI `main`。
- `adapter.perception`: 见 §5。

## 9. 已知限制与后续（P3 遗留 + P4/P7 更新）

1. **本包仍只读；输入由 `agent` 提供**。`perception` 不点击/滚动/激活，`--live`
   窗口不在前台或客户区非 1920×1080 直接拒绝。`agent.GameHand` 提供滚动条定点采页
   （0/8/15 行）与全部固定动作（见 [agent/README.md](../agent/README.md) §6）；P7 的
   `GameEye` 已通过 `merge_observed_grid` 接入：预滚 中→底→顶 → 顶/中/底抓图 → 回顶。
   本包只接受符合协议的 3 张同回合 1920×1080 图（固定切片直拼）。
2. **（P3 时期历史）实机只读核对的覆盖范围**：`--live` 已成功只读当前拍卖主界面和 R1 回合
   单帧（公开情报面板可见，但该两局只显示“随机展示…”提示，未解析到
   `InfoObservation` 数值条目；顶部网格可见），全程无输入。P3 不滚动，因此**没有**在同一次
   实机进程里连续抓取三页；完整三页网格、对账和模型重放来自本轮在真实游戏里
   拍下的 `网格-顶/中/底.png` 离线回放。若验收要求“同一轮实机三次滚动抓屏”，
   P4 已由 `agent.GameHand.scroll_grid` 提供滚动条定点落点，并在实机单步中验证
   顶/中/底三页（0/8/15 行）；自动整局内“同轮三次抓屏+合并”已由 P7 接线，但简化后
   尚未重新实机复测。
3. **完整网格协议的边界**：首=顶、中=中、末=底且按固定切片直拼是采集协议假设；
   若滚动落点/底页不准确，或页内有弹层，当前实现**不会**用 coverage/对齐自检发现，
   结果可能错拼或对账不一致，只能靠 `verified` 对账门、行号调试图或人工确认。
   截图尺寸/RGB/页数不符则会直接抛 `GridCaptureError`（不会静默缩放）。
   中间页不再要求与其它页重叠（固定取 R9–R18）。`merge_observed_grid`
   只校验同一 batch、质量可信、来源一致；三页回合号由 CLI 逐页 OCR 校验。库调用方
   直接使用 `merge_grid_pages` 时 round/estimate/buff 是声明值，必须自行保证同回合。
4. **结算全揭盲网格**：P3 时期因 1×1 被粉色勾选遮罩覆盖而低置信、`MISMATCH`
   （§4.4 旧结果，历史）；P7 已用勾选徽章遮罩感知匹配修复（§11.3）：固定切片结算
   三页 57 件 EXACT **12,984,511**、`verified=True`。结算流拍（NO_SALE）仍无真实
   截图夹具。
5. **角色/可用于模型字段**：局内画面不提供与本项目 `AssistantRole` 一一对应的
   官方角色名（截图显示“下午茶”等技能名），局内 `assistant=UNKNOWN`；Setup/结算
   可读“小吱”等。adapter 允许由上一帧 Setup 提供本人 assistant。其它玩家的
   assistant 未解析；`instrument_history` 仅占位 0（现行模型不参与计算）。
   **`used_instrument_this_round` 在画面中没有可靠来源，默认 None**；P7 需
   由“刚发出的仪器动作/回执”确认（adapter 已预留显式参数），否则道具效果确认
   无法从真实适配器升级为 CONFIRMED。
6. **天黑了历史槽**：只验证了公示动画里的“第N名”（complete/partial）与正常局
   金额槽；下一回合正常槽位显示“第N名”的历史读取按容错逻辑实现，但没有本轮
   截图夹具，P7 实机需确认。更重要的是：**DARK R2+ 的 `bidding_history` 是
   名次而非金额**，`BiddingModelInput.own_bidding_history` 必须由调用方另行提供
   本人实际出价金额（本人自己的出价记录）；未提供时 `bidding_input_from_read` /
   `build_bidding_input` 直接拒绝，不拿名次冒充金额。估价输入/回归不受影响。
   **集成缺口**：P2 的 `round_flow` 目前仍按原四参调用 `build_bidding_input`，
   尚无实际金额生产者；P7 接线前 DARK R2+ 会安全失败为 `BIDDING_FAILED`，不能
   视为可端到端运行。P2 的 DARK 集成测试只覆盖 R1。P7 应从本人出价计划/
   动作记录建立实际金额列表并传入（不能继续用名次）。
7. **举报映射**：当前举报页只列 3 名对手、不含自己；要求昵称唯一匹配，匹配失败
   或重名一律拒绝（不再按位置猜）。若 UI 调换顺序/允许4行/昵称重复，需要重新
   提供夹具与映射规则。等级 `0` 必须数字且同一框二次重读仍为 0；`O/o/〇/○`
   等歧义字形不猜成 0。
8. **出价面板回读**：P4 已补 `read_bid_amount_hud` / `ScreenRead.bid_amount_hud`
   与适配器 `bid_amount_observation_from_read`，见 §10.4；真实 `EyePort` 接线
   仍属 P7。生产手提交前仍要求中枢完成回读一致。
9. **性能**：全图 OCR ~3~4s/张；三页网格（旧实现时期实测）~1s/4.2s（结算密集勾选图）。
   没有像素指纹轮询、检测区域裁剪优化；实时轮询需 P7 前优化，P3 只读观察
   和离线回放不承诺帧率。
10. **窗口/多屏**：`PixelPoint` 非负，负屏幕坐标（左侧副屏/最大化的不可见边框）
   不支持；只支持并验证了 1920×1080 窗口化 + DPI aware 的当前游戏；其它分辨率
   明确不支持（客户区非 1920×1080 抓屏前失败、`frame_from_image` 尺寸不符拒绝），
   独占全屏/UI 改版未验证；窗口匹配在进程名可读时要求 `HTGame.exe`（只有读不到
   进程名时才退回标题“异环”），防浏览器等同名标题误命中。实时抓屏启用前后
   句柄复核；`--live` 会抓两帧确认 stable。
11. **模型训练/校准**不在 P3；结算/名次等真实数据后续用于 P5 存储与校准。
12. **旧调试截片** `对局网格采样` 是 375×976 JPEG-in-.png，带手写数字，不作为
    当前 UI 输入。
13. **图鉴形状** `自由数据线` 的旧模板/旧缓存与新图鉴方向不一致（§4.2），需要
    最终裁定；P3 仅显式记录 issue，不静默改数据。
14. **OCR 依赖**：需要 `rapidocr`/`onnxruntime`（项目依赖）；缺失时
    `OcrUnavailableError`，不退回假读数。结果有 OCR 固有误差（数字缩写 ±1K、
    漏字、昵称括号等），关键位由 rec-only 补读并先做格式校验，不把猜测当精确值。
15. **页面置信度**：`PageMatch.confidence` 是当前规则先验（0.90~0.99），不是
    OCR 统计置信度，也不作为独立安全门；`PageObservation` 仍以 stable/
    foreground/window_ok 为准。P4/P7 必须用连续多帧同页确认（`observe_live`
    的两帧 stable 只是起点），不要因单帧低/固定置信度把安全页判为可信动作依据。
16. **适配器同回合的证明范围**：`round_observation_from_read` 复核对账 EXACT/
    delta=0/页面回合一致/页面质量；但三页原始像素的“同一回合”由 CLI OCR 或
    调用方保证。未接入高层入口的库调用/伪造 `GridCaptureResult` 不在威胁模型内。
17. **历史/资产等冲突**：历史槽全图与局部冲突已 fail-closed；其它字段优先
    rec-only，全图仅兜底，未逐项记录“两者同时可读但冲突”。adapter 只接受
    HUD 报告的 issues；若未来增强区域 OCR，应为 buff/估价/资产等补冲突规则。

## 10. P4 感知读出补强（2026-12-20）

P4 只补“手里需要、眼睛原来没有”的读出；本包仍不导入输入/不点击。真实夹具见
`tests/fixtures/p4_extra/`（本轮实机采集的 21 张 1920×1080 客户区截图）。

### 10.1 主页/回合弹层与资产修正

- **无仪器组主页不是弹层**：`classify_home_overlay` 不再见到“仪器组合”就判
  `INSTRUMENT_GROUP`。主页正常占位“请选择仪器组合”判 `NONE`；真实仪器组弹层
  需 `内含下列仪器`，或“仪器组合”标题且出现已使用/剩余等弹层元素。
  `拍卖主界面-无仪器组.png` 实测：`AUCTION_HOME / 海贝场 / 小吱 / group=None /
  assets=221,846,547 / issues=()`。`SetupHudObservation` 新增
  `instrument_group_absent_confirmed: bool=False`：`True` 才表示“确认未装备”，
  `False` 且 group=None 仍按未读到处理。
- **资产同行关联**：`_read_setup_assets` / `_read_assets` 改为标签“我的资产”
  同一行右侧的合法精确金额 token（不要求紧邻、不依赖 token 顺序），仍保留
  rec-only 兜底；`低保金`、推荐出价、可输入范围等不会被误当资产。覆盖真实截图
  中 token 顺序为 `我的资产 → 低保金 → 221,846,547` 的情况。
- **局内仪器列表弹层**：`RoundOverlay` 新增 `INSTRUMENT_LIST`；
  `classify_round_overlay` 先判“仪器列表”再判出价输入层。该帧仍会有玩家名被
  面板遮挡等 HUD issues；`round_observation_from_read` 已按 `overlay!=NONE`
  拒绝，绝不把仪器列表帧当完整回合快照。

### 10.2 仪器清单与可用仪器（`read_instrument_panel_hud`）

- `INSTRUMENT_UI_LABELS`（20 项，由 JSON 生成的 `InstrumentId.value` 直接建立）、
  `instrument_id_from_ui_text`。P7 更新后枚举值就是完整官方 UI 文案：
  `金品估值仪器`、`金品均价仪器`、`二格均价仪器`、`九格均价仪器`、`特殊估值仪器`、
  `微型品鉴/尺寸/鉴定仪器` 等；旧简称“金色总额/金色均价/2格均价/9格均价”不再
  映射。仍兼容 OCR 把“二”认成阿拉伯数字的 `2格均价仪器`；其它不做包含/模糊猜。
- 新增 `InstrumentPanelRow(instrument_id, text, used)` 与
  `InstrumentPanelObservation(group, rows, available_instrument_ids, complete,
  can_refill, issues, group_text)`；`read_instrument_panel_hud` 仅在
  `AUCTION_HOME + INSTRUMENT_GROUP` 时解析。规则：
  - **当前组由标题与右侧仪器行共同确认**：列表可滚动，顶部 y≈220–300 的可见
    标题可能是滚上来的普通列表项，不等于当前选中组。右侧行必须能按顺序与
    标题/某一组一致；`拍卖主界面-仪器组弹层-底部.png` 这类“顶部可见高级品鉴、
    右侧仍是初级泛用”的滚动帧现在得到 `group=None`、阻断 issue，不再报错组；
  - **“已使用”同时核验 OCR 同行归属与逐行徽标像素**：已使用行徽标区暗像素
    占比≈0.89/平均亮度≈70，未使用行同区域≈0/≈176；像素无法判定或 OCR 与像素
    矛盾都记 issue、不报 available。OCR 漏掉“已使用”文字时仍能由像素识别该行
    已使用（不再把“没读到文字”当作未使用）；
  - 行顺序与 `InstrumentGroup.instruments` 完全一致、全部行可映射、组可确认、
    每行使用状态均由像素/OCR 确认且无歧义，才 `complete=True`；
  - `available_instrument_ids` **仅 complete 且无阻断 issue** 时给出未使用项，
    否则恒为空，绝不把被遮住的第 6 行猜成可用；**完整面板全部已使用时**
    `complete=True, available=()`、`can_refill=True`；
  - `can_refill` 来自画面是否出现“一键补全”；
  - 未录入组（如旧清单的中级价值仪器组）`group=None, complete=False`，保留可读
    行但不硬映射；官方 6 组（含初级泛用、超级估值）正常映射。
- 实测：
  - `拍卖主界面-仪器组部分使用.png`：`GENERAL_ADVANCED`，5/6 行可见，
    `大型品鉴仪器` used=True，其余可见行未用；`complete=False`、
    `available=()`、`can_refill=True`（隐藏的 `二格均价仪器` 不报可用）；
    面板 issues 也并入 `SetupHudObservation.issues`/`ScreenRead.issues`，顶层不再
    以“干净读取”外观出现。
  - 旧夹具至尊组使用后：5/5 完整，`超级品鉴仪器` 与 `超级鉴定仪器` used=True，
    `available=(SUPREME_IDENTIFY, SUPER_SIZE, NINE_CELL_AVERAGE)`，
    `complete=True`、`can_refill=True`、issues=()。
- `SetupHudObservation` 末尾新增可选
  `instrument_panel: InstrumentPanelObservation | None = None`；
  `read_setup_hud` 在真实仪器弹层填充。`ScreenRead` 仍不自动打开弹层。

### 10.3 未装备仪器组的领域适配

> 2026-12-21：`setup_observation_from_read` 已随旧准备路径删除；以下保留 P4 历史说明。

- 领域 `SetupObservation.instrument_group` 允许 `None`（引用类型；**未装备**
  不是值类型缺失）；此时 `available_instrument_ids` 必须为空。
- `setup_observation_from_read`：要求 `overlay=NONE`；group=None 时必须
  `instrument_group_absent_confirmed=True` 且 `available_instrument_ids` 为空，
  否则拒绝。group 已确认且需要报可用时，可显式传非空 `available_instrument_ids`；
  **完整面板确认全部已使用**时必须传 `instrument_panel=完整 InstrumentPanelObservation`
  （`complete=True`、组与 HUD 一致、无 issue），此时 `available=()` 合法；
  仅传空 tuple 而无限定面板证据仍拒绝（空 tuple 不能区分全已使用与没读到）。
  真实“无仪器组”主页可映射为
  `venue=海贝场, assistant=小吱, instrument_group=None, available=(), assets=
  221,846,547`。P2 `_prepare_setup` 原有的 `setup.instrument_group != config...`
  判断因此可进入选择仪器组分支；真实读取可用仪器的编排仍属 P7（见 §9.1 与
  `agent/README.md` §8）。

### 10.4 出价金额回读（`read_bid_amount_hud`）

- 新增 `BidAmountHudObservation(page, round_no, amount, read_ok, empty, issues)`；
  仅 `AUCTION_ROUND + BID_ENTRY` 可 `read_ok=True`。输入框区域整段严格整数；
  `K/M` 缩写、推荐价、可输入范围、畸形金额、多精确候选/矛盾证据均拒绝。
  合法空输入（看到“可输入范围”空位且无金额）为 `read_ok=True, empty=True,
  amount=0`；未读到为 `read_ok=False, empty=False, amount=0`。“可输入范围”
  必须整段就是 `0~数字` 空位提示；夹带额外金额（如 `... 123,456`）在 token 与
  rec-only 两条路径都拒绝，不再误判为空输入。
- `ReadOnlyInterpreter.interpret` 仅在出价输入层填充 `ScreenRead.bid_amount_hud`；
  `adapter.perception.bid_amount_observation_from_read(read, quality)` 再转成领域
  `BidAmountObservation`（携带帧的 stable/foreground/window_ok，交由中枢
  `is_trustworthy` 判断；读取失败/页回合不符返回 None，不猜金额）。真实读数：
  `已输入123456.png→amount=123456, empty=False`；`打开/已清空→amount=0,
  read_ok=True, empty=True`；绿色 `123.46K`、推荐 `150,000`、范围上限
  `221,854,249` 均未被当精确金额。
- P4 感知仍不比较“回读金额==提交目标”或资产上限（中枢 `_verify_amount` /
  出价安全门负责）；真实 `EyePort.read_bid_amount` 接线属 P7。

### 10.5 测试与 P4 边界

- 新增 `tests/test_perception_p4.py`；2026-12-21 清理后保留 **10 项**真实截图回归
  （无仪器组主页/仪器面板/组分辨/金额）；清理前 59 项及全量 485 项
  为历史计数（见 [待删除测试清单](../../../docs/待删除测试清单.md)）。
- 仍未解决/不属于感知：滚动后顶部可见项不再被当作选中组（现在 fail-closed），
  但单帧不能看到被遮住的仪器行；真实读取可用仪器仍需 P7 打开/滚动/回顶/关闭
  的编排。`used_instrument_this_round` 不从局内日志猜；`read_setup` 自动打开/关闭
  仪器面板与旧 `setup_observation_from_read` 已于 2026-12-21 删除，真实准备由
  `LiveSetupController` 完成。DARK R2+ 金额、真实匹配/加载超时预算见
  `agent/README.md` §8。

## 11. P7 实机感知补强（2026-12-20，实机验收进行中）

### 11.1 快速区域探针（`quick_probe.py`）

- 全图 RapidOCR 实测约 3.2~4.1s（det 2.37s + rec 1.16s + HUD rec 0.38s）；
  P7 不把全图 OCR 当轮询原语：`quick_page_observation` 只读回合标题/结算标题/
  “开始匹配”小区域，实测 **约 0.095s**；`quick_bid_amount` 只读确认出价标记与
  金额区域，实测 **约 0.061s**。读不到/格式不严格一律返回 None，调用方回退
  全图；所有快速结果仍受原有完整读/适配器安全门约束。
- 1920×1080 当前标定；UI 改版或其他分辨率需重标定。
- **准备页小区域探针**（2026-12-20 P7 合入）：`quick_home_texts` 读主页当前组名
  /“开始匹配”/未装备占位；`quick_panel_texts` 读弹层标题与底部按钮
  （一键补全/购买并使用/使用）；`quick_panel_preview_rows` 只截右侧前 5 行标题
  行（与说明行分开，rec-only 可精确读仪器名）并映射为 `InstrumentId`，
  `preview_rows_match_group` 用前 5 行指纹唯一核对 6 个官方组（初级泛用 3 行）。
  小区域 OCR 只用于“确认已出现的目标读数/等待动画”，任何不认识文案都返回空并
  由调用方重试/中止，不盲点。实机：仪器组弹层按钮/预览/滚到底目标组名均在
  100ms 级可读（详见 app/live_setup.py）。
- **当前估价只裁数字**（2026-12-23）：`ESTIMATE_REGION=(1620,145,1840,195)`，
  不再包含“当前估价：”标签；`parse_estimate_number()` 只取第一段合法整数金额，
  忽略区域右沿偶尔带入的背景装饰字，不要求也不匹配“估价”字样。原区域 rec-only
  曾把 `411,843` 漏读成 `41,843`；收紧为数字区域后不再触发。

### 11.2 回合 HUD 与历史补强

- **天黑了 R2+ 彩色名次药丸**：`_DarkRankPillRead` / `_read_dark_rank_pill`
  只在高饱和药丸行（连续 8..28px、宽高比≥2.5）内提取低饱和高亮白字，
  反色放大到 48px 高后 rec-only；`buff=DARK` 时优先于金额路径，全图/局部读数
  只作交叉核对（冲突记 issue 并采用药丸名次）；结构不符时保持旧路径。
  21:51 失败帧 `run-...-f00041/f00044` 现读出 `[3,2,1,4]`、`history_complete=True`，
  退出全 False、唯一 issue 是 assistant；夹具 `局内-第2回合-天黑了名次药丸.png`。
- **固定切片 / 小仓不误判**：2026-12-20 23:01 第 5 次实机“小仓”中/底空白页
  `MAD=1.46` 曾被旧脚本自检误判为重复抓图并中止；现行 `grid.merge_grid_pages`
  （见 §4.1）只做固定切片直拼，**不检查重复页/空页/覆盖率，也无旧自动对齐
  fallback**，生产真实眼睛的唯一路径就是它。夹具 `固定切片-小仓-{顶,中,底}.png`；
  回归 `test_p7_fixed_grid.py`：小仓 12 件 EXACT 30936、三页全黑空仓 0 件不抛错。
  旧 10 行偏移夹具（`网格-中.png` 等）不再由生产对齐处理：回合/结算回归改用重排后
  的 `固定切片-回合-中.png` / `固定切片-结算-中.png`（固定 R9–R18）。
  历史 API（**旧实现，已在 2026-12-20 23:xx 简化中删除**）：`merge_fixed_grid_pages`、
  `grid_fixed_slice_boxes`、`merge_observed_grid(fixed_slices=True)` 及旧自动对齐
  fallback 均不存在。
- **R2 历史 K/M 缩写**：全图 1.01M/888.89K 正确，rec-only 常截断成 1.0M/
  88.89K；全图成功解析为 K/M 缩写时不再因局部不一致否掉 `history_complete`
  （K/M 是游戏正式近似展示；P2 按近似历史使用）。普通精确整数仍保留双读一致
  要求。
- **合法小出价**：`parse_history_value(..., allow_small_int=True)` 仅在 HUD 正常
  历史槽启用 1..999（游戏允许最小出价 1；实机 R2 出现真实「1」）；`0` 表示
  未出价/退出。空槽噪声默认仍拒绝。
- **极小字形兜底**：全图漏掉约 4×13px 的「1」时，`_read_history_glyph_value`
  只取黑底药丸内清晰白字，反色放大到 48px 高后 rec-only；真实 R2 夹具
  `局内-第2回合-含1出价.png` 现在 R1 历史 1.25M/0/1/900.01K 全部读对且
  `history_complete=True`。拒绝无药丸/无清晰白字的情况，不猜。
- **仪器卡识别**：`round_instrument_cards` 从中央情报区识别已用仪器卡标题
  （game3 实机：登记大型尺寸，屏幕实际卡片大型鉴定；P7 据此 fail-closed）。

### 11.3 结算补强

- **勾选徽章遮罩匹配**：全揭示结算 8 个 1×1 藏品被粉色勾选徽章遮挡；采用
  徽章感知的未遮罩模板匹配（≥3 块中心徽章才启用，只统计未遮罩像素的
  NCC/色相，不降阈值/不放宽 verified），真实结算三页 EXACT **12,984,511**、
  57 件、8 个 1×1 恢复身份；普通网格不变。
- **胜者帮手可为不可读**：结算卡的“竞拍帮手”是胜者角色，可能是图标/生僻字
  （实机「浔」被读成单字）；它不是 `SettlementObservation` 字段，P7
  `read_settlement` 只要求必需 HUD 字段（成交价/实际价值/收益/奖励金/估价/
  胜者），`assistant` 告警不阻塞；其他一致性告警仍严格。
- **三页只抓屏**：结算/回合网格不再逐页全图 OCR；只做两帧稳定抓屏（平均
  绝对差 ≤0.75）+ 模板合并（普通三页约 1.15s；结算遮罩三页约 4.68s）。

### 11.4 测试夹具与边界

- 实机新画面夹具：`tests/fixtures/p7_extra/`（R2 历史缩写、含合法小出价 1、
  天黑了 R2 名次药丸、结算胜者帮手不可读、实际仪器卡大型鉴定、固定切片小仓
  顶/中/底、`固定切片-回合-中.png`、`固定切片-结算-中.png`）；新增
  `tests/test_p7_real_fixtures.py`、`test_p7_quick_probe.py`、
  `test_p7_settlement_grid.py`、`test_p7_fixed_grid.py`。
- **2026-12-21 清理后的测试口径**：固定切片回归 `test_perception_grid` 6 +
  `test_p7_fixed_grid` 5 = 11 项、`test_p7_settlement_grid` 11 项、
  `test_perception_replay` 9 项（skip 1）、`test_p7_live_eye` 22 项、
  `test_p7_live_setup` 14 项、`test_perception_frames` 9 项、`test_perception_cli` 3 项、
  `test_perception_hud` 22 项、`test_perception_p4` 11 项。2026-12-20 23:xx 的历史
  定向回归计数（grid 29 / frames 45 等）为清理前记录。
- **实机验证边界**：以上均为离线回归；简化后的采样/合并/严格 1080p **尚未重新实机
  复测**；旧 `dist/妮夏宝贝.exe` **未重建**，仍不包含本次简化与 23:1x 后的改动。
- 只支持客户区恰好 1920×1080（其他分辨率抓屏前/构造帧拒绝）；UI 改版未验证；
  全图检测模型无法达到 100ms 级；快速探针只在小型固定区域有效。
  `used_instrument_this_round` 仍由动作证据 + 屏幕卡片核对，不从中央描述猜。
  结算流拍（NO_SALE）无真实截图，仍不编造。
