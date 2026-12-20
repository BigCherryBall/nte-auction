"""P7 真实运行环境预检：管理员权限、游戏窗口、标定与可注入的只读自检。

只做只读检查（OCR 预热只读计算），不切窗口、不点击、不修改游戏状态。
实际的窗口身份/客户区/前台会在每次输入前由 ``WindowGuard`` 再核对。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from nte_auction.agent.layout import DEFAULT_CALIBRATION, CALIBRATION_VERSION, CalibrationProfile
from nte_auction.domain.config import RunConfig
from nte_auction.domain.observations import PreflightReport
from nte_auction.perception.window import IS_WINDOWS, LocatedWindow, find_game_window

from .live_platform import is_process_elevated


class LiveEnvironment:
    """真实 ``EnvironmentPort`` 实现；预检不通过直接给出可执行的中文原因。"""

    _calibration: CalibrationProfile
    _elevation_probe: Callable[[], bool]
    _window_probe: Callable[[], LocatedWindow | None]
    _readiness_probes: tuple[Callable[[], str | None], ...]

    def __init__(
        self,
        *,
        calibration: CalibrationProfile = DEFAULT_CALIBRATION,
        elevation_probe: Callable[[], bool] = is_process_elevated,
        window_probe: Callable[[], LocatedWindow | None] = find_game_window,
        readiness_probes: Sequence[Callable[[], str | None]] = (),
    ) -> None:
        if not isinstance(calibration, CalibrationProfile):
            raise TypeError("calibration 必须是 CalibrationProfile")
        if not callable(elevation_probe) or not callable(window_probe):
            raise TypeError("elevation_probe/window_probe 必须可调用")
        for probe in readiness_probes:
            if not callable(probe):
                raise TypeError("readiness_probes 元素必须可调用")
        self._calibration = calibration
        self._elevation_probe = elevation_probe
        self._window_probe = window_probe
        self._readiness_probes = tuple(readiness_probes)

    def preflight(self, config: RunConfig) -> PreflightReport:
        if not isinstance(config, RunConfig):
            raise TypeError("config 必须是 RunConfig")
        blockers: list[str] = []
        if not IS_WINDOWS:
            blockers.append("自动拍卖实机运行仅支持 Windows 桌面")
        if self._calibration.version != CALIBRATION_VERSION:
            blockers.append(
                f"界面标定版本 {self._calibration.version} 与当前 {CALIBRATION_VERSION} 不一致"
            )
        try:
            elevated: bool = bool(self._elevation_probe())
        except Exception as exc:
            elevated = False
            blockers.append(f"无法确认管理员权限：{type(exc).__name__}: {exc}")
        if not elevated and not any("管理员权限" in text for text in blockers):
            blockers.append(
                "本程序未以管理员身份运行；游戏若以管理员身份运行将无法输入。"
                "请用管理员身份启动本程序后重试。"
            )

        window: LocatedWindow | None = None
        try:
            window = self._window_probe()
        except Exception as exc:
            blockers.append(f"查找游戏窗口失败：{type(exc).__name__}: {exc}")
        if window is None:
            blockers.append(
                "未找到异环游戏窗口（HTGame.exe）。请先启动游戏并保持 1920×1080 窗口化。"
            )
        elif window.minimized:
            blockers.append("游戏窗口已最小化，请恢复为 1920×1080 窗口化页面后重试")
        else:
            actual = window.client_rect
            expected = self._calibration.client_size
            if actual.width != expected.width or actual.height != expected.height:
                blockers.append(
                    f"游戏客户区为 {actual.width}×{actual.height}，与标定 "
                    f"{expected.width}×{expected.height} 不一致；请使用 1920×1080 窗口化"
                )
            if not window.foreground:
                blockers.append(
                    "游戏窗口不在前台，程序不会向其它窗口发送输入；请切回游戏后重试"
                )

        for index, probe in enumerate(self._readiness_probes, start=1):
            try:
                problem: str | None = probe()
            except Exception as exc:
                problem = f"只读自检 #{index} 异常 {type(exc).__name__}: {exc}"
            if problem:
                blockers.append(problem)
        return PreflightReport(ok=not blockers, blockers=tuple(blockers))


__all__: list[str] = ["LiveEnvironment"]
