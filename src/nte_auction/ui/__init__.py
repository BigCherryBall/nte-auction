"""P6 桌面 UI（PySide6）：主界面、自动拍卖、对局数据。

UI 仅通过 ``app`` 层提交命令与读取只读服务/快照，不直接创建眼睛/手、不操作
游戏窗口、不调用模型内部实现。入口见 ``nte_auction.ui.entry`` 与
``python -m nte_auction``。
"""
