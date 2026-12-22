"""新神经中枢（new_app）：与旧 ``app`` 并存的独立实现。

阶段 3.1 只包含包骨架、真实只读视觉端口适配器与只读页面诊断入口：

- 不修改、不导入旧 ``app.live_*`` / 旧 ``automation`` 流程；
- 不发送游戏输入、不写动作账本、不接入旧运行期路径；
- 页面识别与等待复用独立 ``navigation`` 静态页面网络。

详细边界与使用方式见同目录 ``README.md``。
"""

from .vision import LiveNavigationVision

__all__: list[str] = ["LiveNavigationVision"]
