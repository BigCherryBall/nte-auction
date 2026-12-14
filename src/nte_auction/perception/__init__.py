# -*- coding: utf-8 -*-
"""感知层（眼睛）：游戏画面 → 模型可消费的结构化信息。

分层：
    screen.py      找窗口、截屏（像素级；不含任何业务逻辑）
    layout.py      1080p 基准坐标 ↔ 截图像素（分辨率无关）
    vision.py      调 vendor 识别核心：标定网格 / 分割 / 颜色 / 模板匹配
    frame_grid.py  识别结果 → 25×10 的"已知货仓视图"，跨帧合并（信息只升不降）
    observe.py     FrameGrid + HUD 读数 → observations.Observation 列表（增量）
    hud.py         OCR：回合/场地条件/货箱/当前估价/情报窗口/玩家列表/结算
    selfcheck.py   用游戏「当前估价」给识别结果对账（自动发现误读）

第三方代码全部隔离在 vendor/ 下（来源与许可说明见 docs/perception.md §10）。
"""
