"""P4 手部离线测试替身：假时钟、假窗口后端、记录型输入驱动。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from nte_auction.agent import (
    DEFAULT_CALIBRATION,
    CalibrationProfile,
    ClientSize,
    DesignPoint,
    GameHand,
    InputDriverError,
    ScreenPoint,
    WindowGuard,
    WindowIdentity,
    WindowSnapshot,
)
from nte_auction.domain.enums import InstrumentGroup


@dataclass(slots=True)
class FakeClock:
    now: float = 100.0
    sleeps: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_snapshot(
    *,
    handle: int = 4242,
    process_id: int = 2020,
    origin: ScreenPoint = ScreenPoint(100, 200),
    size: ClientSize = ClientSize(1920, 1080),
    foreground: bool = True,
    minimized: bool = False,
    visible: bool = True,
    dpi_aware: bool = True,
) -> WindowSnapshot:
    return WindowSnapshot(
        identity=WindowIdentity(handle=handle, process_id=process_id),
        client_origin=origin,
        client_size=size,
        foreground=foreground,
        minimized=minimized,
        visible=visible,
        dpi_aware=dpi_aware,
    )


class FakeWindowBackend:
    """可变窗口状态；支持模拟失焦、改尺寸、换身份、窗口消失、查询异常。"""

    snapshot: WindowSnapshot
    dpi_ready: bool
    present: bool
    inspect_raises: bool
    find_raises: bool
    find_calls: int
    ensure_calls: int
    inspect_calls: int

    def __init__(self, snapshot: WindowSnapshot | None = None) -> None:
        self.snapshot = snapshot if snapshot is not None else make_snapshot()
        self.dpi_ready = self.snapshot.dpi_aware
        self.present = True
        self.inspect_raises = False
        self.find_raises = False
        self.find_calls = 0
        self.ensure_calls = 0
        self.inspect_calls = 0

    def ensure_dpi_awareness(self) -> bool:
        self.ensure_calls += 1
        return self.dpi_ready

    def find_game_windows(self) -> tuple[WindowSnapshot, ...]:
        self.find_calls += 1
        if self.find_raises:
            raise RuntimeError("模拟 EnumWindows 失败")
        if not self.present:
            return ()
        return (self.snapshot,)

    def inspect_handle(self, handle: int) -> WindowSnapshot | None:
        self.inspect_calls += 1
        if self.inspect_raises:
            raise RuntimeError("模拟 GetClientRect 失败")
        if not self.present or handle != self.snapshot.identity.handle:
            return None
        return self.snapshot

    def set_foreground(self, foreground: bool) -> None:
        self.snapshot = replace(self.snapshot, foreground=foreground)

    def set_size(self, width: int, height: int) -> None:
        self.snapshot = replace(
            self.snapshot, client_size=ClientSize(width, height)
        )

    def set_process_id(self, process_id: int) -> None:
        self.snapshot = replace(
            self.snapshot,
            identity=WindowIdentity(
                handle=self.snapshot.identity.handle, process_id=process_id
            ),
        )

    def set_dpi(self, ready: bool) -> None:
        self.dpi_ready = ready
        self.snapshot = replace(self.snapshot, dpi_aware=ready)


@dataclass(slots=True)
class RecordingDriver:
    """记录每个原语到 ``events``；事件形如 ``(kind, x_or_vk, y, notches)``。"""

    events: list[tuple[str, int, int, int]] = field(default_factory=list)
    after_call: Callable[[str, int], None] | None = None
    fail_on_call: int = -1
    fail_dispatched: bool = False
    fail_on_kind: str | None = None
    call_count: int = 0

    def _record(self, kind: str, a: int, b: int, c: int = 0) -> None:
        self.call_count += 1
        index: int = self.call_count
        self.events.append((kind, a, b, c))
        if self.after_call is not None:
            self.after_call(kind, index)
        if self.fail_on_call == index or self.fail_on_kind == kind:
            raise InputDriverError(
                f"模拟驱动失败：{kind} #{index}",
                dispatched=self.fail_dispatched,
            )

    def click(self, screen_x: int, screen_y: int) -> None:
        self._record("click", screen_x, screen_y)

    def scroll(self, screen_x: int, screen_y: int, notches: int) -> None:
        self._record("scroll", screen_x, screen_y, notches)

    def press_key(self, virtual_key: int) -> None:
        self._record("key", virtual_key, 0)


@dataclass(slots=True)
class HandRig:
    hand: GameHand
    backend: FakeWindowBackend
    driver: RecordingDriver
    clock: FakeClock

    def kinds(self) -> list[str]:
        return [event[0] for event in self.driver.events]

    def clicked(self, point: DesignPoint) -> tuple[str, int, int, int]:
        """按默认客户区原点 (100,200) 把设计点换成期望的点击事件。"""
        return ("click", 100 + point.x, 200 + point.y, 0)


def make_hand(
    *,
    backend: FakeWindowBackend | None = None,
    driver: RecordingDriver | None = None,
    clock: FakeClock | None = None,
    group: InstrumentGroup | None = InstrumentGroup.GENERAL_ADVANCED,
    calibration: CalibrationProfile = DEFAULT_CALIBRATION,
) -> HandRig:
    effective_backend: FakeWindowBackend = (
        backend if backend is not None else FakeWindowBackend()
    )
    effective_driver: RecordingDriver = (
        driver if driver is not None else RecordingDriver()
    )
    effective_clock: FakeClock = clock if clock is not None else FakeClock()
    guard: WindowGuard = WindowGuard(effective_backend, calibration=calibration)
    hand: GameHand = GameHand(
        calibration=calibration,
        guard=guard,
        driver=effective_driver,
        clock=effective_clock,
        instrument_group=group,
    )
    return HandRig(
        hand=hand,
        backend=effective_backend,
        driver=effective_driver,
        clock=effective_clock,
    )
