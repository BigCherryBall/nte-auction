# -*- coding: utf-8 -*-
"""程序入口：`python -m nte_auction.agent.app` / `nte-auction` / `python -m nte_auction`

组成：感知层（perception）+ 会话编排（runtime）+ 悬浮窗（overlay）+ 全局热键（hotkeys）。
主线程 = tkinter 事件循环；runtime 在后台线程跑；热键回调经 UI 队列切回主线程。
"""

from __future__ import annotations

import queue
import sys
import time
import traceback
from pathlib import Path

from nte_auction.perception.settings import RUNTIME, Settings


class Logger:
    """同时写 stderr 和日志文件；保留最近 300 行供 UI/诊断。"""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.lines: list[str] = []
        self._fh = open(path, "a", encoding="utf-8")

    def __call__(self, msg: str) -> None:
        line = time.strftime("%H:%M:%S ") + str(msg).rstrip()
        self.lines.append(line)
        del self.lines[:-300]
        try:
            print(line, flush=True)
        except Exception:
            pass
        try:
            self._fh.write(line + "\n")
            self._fh.flush()
        except Exception:
            pass

    def tail(self, n: int = 12) -> list[str]:
        return self.lines[-n:]

    def close(self) -> None:
        try:
            self._fh.close()
        except Exception:
            pass


def single_instance(name: str = "nte-auction-agent") -> bool:
    """同一时间只允许跑一个实例：否则两个实例会抢全局热键（后启动的那个会报注册失败）。"""
    try:
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, name)
        ERROR_ALREADY_EXISTS = 183
        return ctypes.windll.kernel32.GetLastError() != ERROR_ALREADY_EXISTS
    except Exception:
        return True


def is_elevated() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    settings = Settings.load()
    log = Logger(RUNTIME / "agent.log")
    if not single_instance():
        log("已经有一个实例在跑了（热键同一时间只能被一个进程占用）。"
            "请先在任务管理器里结束 python.exe，或直接切到那个窗口。")
        return 2

    from nte_auction.agent.runtime import MatchRuntime
    from nte_auction.agent.overlay import Overlay
    from nte_auction.agent.hotkeys import Hotkeys
    import nte_auction.agent.manual as manual

    rt = MatchRuntime(settings, log=log)
    log(f"启动：runtime={RUNTIME}")
    log(f"区域 {len(settings.regions)} 个；热键 {settings.hotkeys}")

    # —— 只做诊断，不启动 UI ——
    if "--probe" in argv:
        rt.probe()
        dt = 0.0
        while rt.status.phase == "capturing" and dt < 30:
            time.sleep(0.1)
            dt += 0.1
        for line in rt.status.readouts[:20]:
            log("  " + line)
        return 0

    import tkinter as tk
    root = tk.Tk()
    ui_calls: queue.Queue = queue.Queue()

    def to_ui(fn):
        ui_calls.put(fn)

    # —— 动作表：热键和悬浮窗按钮走同一套（热键被系统屏蔽时按钮还能用）——
    def do_capture():
        rt.post("capture")

    def do_reveal():
        rt.post("reveal")

    def do_settle():
        rt.post("settle")

    def do_reset():
        rt.post("reset")

    def do_toggle():
        overlay.toggle()

    def do_bid():
        default = str(rt.status.amount or "")
        v = manual.ask_number("记录我方出价", "实际出价（影子模式=建议价）", default)
        if v is not None:
            rt.post("my_bid", amount=v)

    def do_manual():
        r = manual.ask_form(
            "手动补录读数",
            [("condition", "场地条件", rt.status.hud.split("条件=")[-1].split()[0]
              if "条件=" in rt.status.hud else ""),
             ("estimate", "当前估价（数字）", str(rt.status.estimate or "")),
             ("intel", "情报 key=值（逗号分隔，如 tier_count:金色=3）", "")],
            hint="留空 = 不补。填完会重新采集并把这几个值并入本轮观测。")
        if not r:
            return
        manual_intel: dict[str, int] = {}
        for part in (r.get("intel") or "").replace("，", ",").split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                digits = "".join(c for c in v if c.isdigit())
                if digits:
                    manual_intel[k.strip()] = int(digits)
        rt.post("capture", manual_intel=manual_intel or None)

    ACTIONS = {"capture": do_capture, "reveal": do_reveal, "settle": do_settle,
               "reset": do_reset, "toggle": do_toggle, "hide": None,
               "my_bid": do_bid, "manual": do_manual}

    overlay = Overlay(root, on_action=lambda name: on_action(name))

    def on_action(name: str) -> None:
        """悬浮窗按钮（已经在 UI 线程里）。"""
        log(f"按钮 {name}")
        fn = ACTIONS.get(name)
        if fn:
            fn()

    def on_hotkey(name: str) -> None:
        log(f"热键 {name}")          # 记一笔：热键到底有没有送达，日志里一眼能看出来
        if name == "hide":
            to_ui(overlay.hide)
            return
        fn = ACTIONS.get(name)
        if fn:
            to_ui(fn)

    hk = Hotkeys(settings.hotkeys, on_hotkey)
    failed = hk.start()
    for name, spec in failed:
        log(f"⚠ 热键 {name}={spec} 注册失败（被别的程序占用）。"
            f"可改用悬浮窗上的按钮，或在 calibration.json 里换一个键")
    for name, real in hk.substituted.items():
        log(f"ℹ 热键 {name} 原键被占用，已自动改用 {real}")

    elevated = is_elevated()
    log("权限：管理员" if elevated else
        "权限：普通用户 —— 如果游戏是以管理员身份启动的，Windows 会屏蔽本程序的全局热键"
        "（此时请用悬浮窗上的「采集/出价/公示/结算」按钮，或右键以管理员身份重新运行）")

    rt.start()

    def pump() -> None:
        while True:
            try:
                ui_calls.get_nowait()()
            except queue.Empty:
                break
            except Exception:
                log(traceback.format_exc(limit=2))
        try:
            overlay.update(rt.status)
        except Exception:
            log(traceback.format_exc(limit=2))
        root.after(150, pump)

    def bye() -> None:
        rt.stop()
        hk.stop()
        log.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", bye)
    root.after(200, pump)
    log("就绪。F7 采集并计算 / F8 记录出价 / F9 读公示 / F10 显隐 / F11 补录 / F12 结算 / Esc 隐藏")
    try:
        root.mainloop()
    finally:
        rt.stop()
        hk.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
