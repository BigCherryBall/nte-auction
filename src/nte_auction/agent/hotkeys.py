# -*- coding: utf-8 -*-
"""全局热键（Windows，ctypes RegisterHotKey，无第三方依赖、不需要管理员）。

用法：
    hk = Hotkeys({"capture": "F7"}, on_hotkey=lambda name: print(name))
    hk.start(); ...; hk.stop()

注意：RegisterHotKey 会**独占**该组合键（游戏就收不到了）。所以只注册我们真正要用的键，
并且允许配置里把它改成带 CTRL/ALT 的组合（比如 "CTRL+F7"）以避开游戏自身按键。
"""

from __future__ import annotations

import ctypes
import sys
import threading

if sys.platform == "win32":
    from ctypes import wintypes
else:  # 仅导入时保持可用；实际注册热键只在 Windows 上支持
    wintypes = None

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_VK = {
    "ESC": 0x1B, "ESCAPE": 0x1B, "TAB": 0x09, "SPACE": 0x20, "ENTER": 0x0D,
    "INSERT": 0x2D, "DELETE": 0x2E, "HOME": 0x24, "END": 0x23,
    "PAGEUP": 0x21, "PAGEDOWN": 0x22,
    "UP": 0x26, "DOWN": 0x28, "LEFT": 0x25, "RIGHT": 0x27,
    "NUMPAD0": 0x60, "NUMPAD1": 0x61, "NUMPAD2": 0x62,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
    "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73, "F5": 0x74, "F6": 0x75,
    "F7": 0x76, "F8": 0x77, "F9": 0x78, "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
}


def _parse(spec: str) -> tuple[int, int] | None:
    """'CTRL+ALT+F7' / 'F7' / 'ESC' → (modifiers, vk)。"""
    if not spec:
        return None
    parts = [p.strip().upper() for p in spec.split("+") if p.strip()]
    mod = MOD_NOREPEAT
    vk = None
    for p in parts:
        if p in ("CTRL", "CONTROL"):
            mod |= MOD_CONTROL
        elif p in ("ALT",):
            mod |= MOD_ALT
        elif p in ("SHIFT",):
            mod |= MOD_SHIFT
        elif p in _VK:
            vk = _VK[p]
        elif len(p) == 1 and p.isalnum():
            vk = ord(p)
        elif p.startswith("NUMPAD") and p[-1].isdigit():
            vk = 0x60 + int(p[-1])
        else:
            return None
    return (mod, vk) if vk else None


class Hotkeys:
    def __init__(self, specs: dict[str, str], on_hotkey):
        self.specs = dict(specs)
        self.on_hotkey = on_hotkey
        self.registered: dict[int, str] = {}
        self.substituted: dict[str, str] = {}      # 原键被占用 → 实际生效的组合
        self.failed: list[tuple[str, str]] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._thread_id: int | None = None

    def start(self) -> list[tuple[str, str]]:
        self._thread = threading.Thread(target=self._run, name="nte-auction-hotkeys", daemon=True)
        self._thread.start()
        # 给注册线程一点时间
        for _ in range(50):
            if self.registered or self._thread_id:
                break
            self._stop.wait(0.02)
        return self.failed

    def stop(self) -> None:
        self._stop.set()
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT

    def _run(self) -> None:
        u = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        hid = 1
        for name, spec in self.specs.items():
            parsed = _parse(spec)
            if parsed is None:
                self.failed.append((name, spec))
                continue
            mod, vk = parsed
            if u.RegisterHotKey(None, hid, mod, vk):
                self.registered[hid] = name
                hid += 1
                continue
            # 被别的程序占了：自动退化成 CTRL+该键（并记下实际生效的组合）
            if not (mod & MOD_CONTROL) and u.RegisterHotKey(None, hid, mod | MOD_CONTROL, vk):
                self.registered[hid] = name
                self.substituted[name] = "CTRL+" + spec
                hid += 1
                continue
            self.failed.append((name, spec))
        msg = wintypes.MSG()
        while not self._stop.is_set():
            r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r == 0 or r == -1:
                break
            if msg.message == WM_HOTKEY:
                name = self.registered.get(int(msg.wParam))
                if name:
                    try:
                        self.on_hotkey(name)
                    except Exception:
                        pass
        for hid2 in list(self.registered):
            u.UnregisterHotKey(None, hid2)
        self.registered.clear()
