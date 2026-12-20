"""应用层：启动、路径、模型装配、单实例锁与自动拍卖工作线程。

P6 只提供桌面界面所需的离线装配与运行宿主；真实眼睛/手与游戏联调属于 P7。
"""

from __future__ import annotations

from .paths import ApplicationPaths
from .version import APP_NAME, APP_VERSION

__all__: list[str] = ["APP_NAME", "APP_VERSION", "ApplicationPaths"]
