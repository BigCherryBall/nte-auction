"""P7 管理员/聚焦前置逻辑的离线测试（注入探针，不操作真实桌面）。"""

from __future__ import annotations

import unittest

from nte_auction.app.live_platform import (
    FocusOutcome,
    is_process_elevated,
    prepare_game_for_run,
)
from nte_auction.perception.frame import PixelPoint, PixelRect, PixelSize
from nte_auction.perception.window import LocatedWindow


def _window(
    *,
    minimized: bool = False,
    foreground: bool = True,
    width: int = 1920,
    height: int = 1080,
) -> LocatedWindow:
    return LocatedWindow(
        handle=101,
        title="异环  ",
        process_id=202,
        process_name="HTGame.exe",
        window_rect=PixelRect(0, 0, 1922, 1112),
        client_rect=PixelRect(0, 0, width, height),
        foreground=foreground,
        minimized=minimized,
    )


class PrepareGameTests(unittest.TestCase):
    def test_non_elevated_is_blocked_before_focusing(self) -> None:
        focused: list[object] = []
        message = prepare_game_for_run(
            elevation_probe=lambda: False,
            window_finder=lambda: _window(),
            focuser=lambda window: focused.append(window) or FocusOutcome(True, ""),
        )
        self.assertIsNotNone(message)
        if message is not None:
            self.assertIn("管理员", message)
            self.assertIn("UAC", message)
        self.assertEqual(focused, [])

    def test_elevation_probe_exception_is_a_blocker(self) -> None:
        def broken() -> bool:
            raise OSError("token denied")

        message = prepare_game_for_run(
            elevation_probe=broken,
            window_finder=lambda: _window(),
            focuser=lambda window: FocusOutcome(True, ""),
        )
        self.assertIsNotNone(message)
        if message is not None:
            self.assertIn("无法确认管理员权限", message)
            self.assertIn("token denied", message)

    def test_missing_game_window_is_reported_without_focus(self) -> None:
        called: list[bool] = []
        message = prepare_game_for_run(
            elevation_probe=lambda: True,
            window_finder=lambda: None,
            focuser=lambda window: called.append(True) or FocusOutcome(True, ""),
        )
        self.assertIsNotNone(message)
        if message is not None:
            self.assertIn("未找到异环游戏窗口", message)
            self.assertIn("1920×1080", message)
        self.assertEqual(called, [])

    def test_window_finder_exception_is_reported(self) -> None:
        def broken_window() -> LocatedWindow | None:
            raise RuntimeError("enum failed")

        message = prepare_game_for_run(
            elevation_probe=lambda: True,
            window_finder=broken_window,
            focuser=lambda window: FocusOutcome(True, ""),
        )
        self.assertIsNotNone(message)
        if message is not None:
            self.assertIn("查找异环游戏窗口失败", message)
            self.assertIn("enum failed", message)

    def test_focus_failure_message_is_returned(self) -> None:
        focused: list[object] = []
        message = prepare_game_for_run(
            elevation_probe=lambda: True,
            window_finder=lambda: _window(minimized=True, foreground=False),
            focuser=lambda window: focused.append(window)
            or FocusOutcome(False, "请手动 Alt+Tab 到游戏窗口"),
        )
        self.assertEqual(message, "请手动 Alt+Tab 到游戏窗口")
        self.assertEqual(len(focused), 1)

    def test_successful_focus_returns_none_and_passes_window(self) -> None:
        focused: list[object] = []
        target = _window(minimized=True, foreground=False)

        def focuser(window: LocatedWindow | None) -> FocusOutcome:
            focused.append(window)
            return FocusOutcome(True, "已切换到游戏窗口")

        message = prepare_game_for_run(
            elevation_probe=lambda: True,
            window_finder=lambda: target,
            focuser=focuser,
        )
        self.assertIsNone(message)
        self.assertEqual(focused, [target])

    def test_elevation_probe_returns_bool_in_current_process(self) -> None:
        self.assertIsInstance(is_process_elevated(), bool)


if __name__ == "__main__":
    unittest.main()
