# -*- coding: utf-8 -*-
"""置顶悬浮窗（stdlib tkinter，无第三方依赖）。

形态：无边框、可拖动、半透明、永远置顶；只显示"这一轮该出多少钱 + 为什么"。
不抢焦点、不点游戏、不模拟输入 —— 手只到"给你看"为止。
"""

from __future__ import annotations

import ctypes
import tkinter as tk
from tkinter import font as tkfont

WDA_EXCLUDEFROMCAPTURE = 0x00000011     # Win10 2004+：窗口照样显示，但截屏里看不到


def exclude_from_capture(win: tk.Misc) -> bool:
    """让悬浮窗"人看得见、截图看不见"。

    这一步很关键：我们靠截游戏画面做识别，如果悬浮窗盖住货仓/情报窗口，
    截出来就是悬浮窗的像素，读数会直接错。加上这个标志后，ImageGrab 抓不到它。
    （实测：窗口区域截图像素从纯红变成背景色。）
    """
    try:
        hwnd = int(win.frame(), 16) if str(win.frame()).startswith("0x") else int(win.frame())
        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
    except Exception:
        return False

BG = "#101318"
BG_HEAD = "#1b2230"
FG = "#e6e9ef"
DIM = "#8b95a7"
BIG = "#7fd1ff"
OK = "#5ddc7a"
BAD = "#ff6b6b"
WARN = "#ffc24b"

STYLE_COLOR = {"": FG, "dim": DIM, "big": BIG, "ok": OK, "bad": BAD, "warn": WARN}
STYLE_SIZE = {"": 10, "dim": 9, "big": 26, "ok": 9, "bad": 9, "warn": 9}


class Overlay:
    """一个可拖动的置顶小窗。update(status) 由 UI 线程定期调用。

    顶部有 4 个按钮（采集/出价/公示/结算）：**热键被系统屏蔽时（游戏提权运行很常见）
    仍然可以用鼠标点**，这是热键失效时的兜底入口。
    """

    ACTIONS = (("采集", "capture"), ("出价", "my_bid"),
               ("公示", "reveal"), ("结算", "settle"))

    def __init__(self, root: tk.Tk, width: int = 360, on_action=None):
        self.root = root
        self.width = width
        self.on_action = on_action
        root.title("即刻落槌 · 辅助")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", 0.93)
        except Exception:
            pass
        root.configure(bg=BG)
        self._drag = (0, 0)
        self._last_sig: tuple | None = None

        bar = tk.Frame(root, bg=BG_HEAD)
        bar.pack(fill="x")
        self.head = tk.Label(bar, text="即刻落槌 · 辅助", bg=BG_HEAD, fg=DIM,
                             anchor="w", padx=6, pady=3,
                             font=tkfont.Font(family="Microsoft YaHei UI", size=9))
        self.head.pack(side="left")
        for label, name in reversed(self.ACTIONS):
            tk.Button(bar, text=label, command=lambda n=name: self._act(n),
                      bg="#2a3446", fg=FG, activebackground="#3a4a63",
                      activeforeground="#ffffff", relief="flat", bd=0, padx=5, pady=1,
                      font=tkfont.Font(family="Microsoft YaHei UI", size=8)
                      ).pack(side="right", padx=1, pady=2)
        self.body = tk.Frame(root, bg=BG, padx=10, pady=8)
        self.body.pack(fill="both", expand=True)
        self._labels: list[tk.Label] = []
        for w in (root, self.head, self.body):
            w.bind("<Button-1>", self._on_press)
            w.bind("<B1-Motion>", self._on_drag)
        root.bind("<Escape>", lambda e: self.hide())
        self._place_default()
        root.update_idletasks()
        self.capture_excluded = exclude_from_capture(root)
        if not self.capture_excluded:
            # 老系统没有这个接口：退而求其次，把窗口放到不挡读数的位置（左下角）
            print("⚠ 系统不支持「悬浮窗不进截图」，已放到左下角；若识别异常请把悬浮窗拖开")

    def _act(self, name: str) -> None:
        if self.on_action:
            try:
                self.on_action(name)
            except Exception:
                pass

    # ---- 位置/显隐 ----
    def _place_default(self) -> None:
        """默认放左下角：那块是背景和"表情/短语"按钮，不挡货仓/情报窗口/玩家列表。

        位置按屏幕比例算（不写死像素），换分辨率也不会跑到画面中间去。
        """
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, int(sw * 0.015))
        y = int(sh * 0.60)
        self.root.geometry(f"{self.width}x260+{x}+{y}")

    def hide(self) -> None:
        self.root.withdraw()

    def show(self) -> None:
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        exclude_from_capture(self.root)

    def toggle(self) -> None:
        if self.root.state() == "withdrawn":
            self.show()
        else:
            self.hide()

    # ---- 拖动 ----
    def _on_press(self, ev) -> None:
        self._drag = (ev.x_root, ev.y_root)

    def _on_drag(self, ev) -> None:
        dx = ev.x_root - self._drag[0]
        dy = ev.y_root - self._drag[1]
        x = self.root.winfo_x() + dx
        y = self.root.winfo_y() + dy
        self.root.geometry(f"+{x}+{y}")
        self._drag = (ev.x_root, ev.y_root)

    # ---- 内容 ----
    def update(self, status) -> None:
        lines = status.as_lines()
        sig = tuple(lines)
        if sig == self._last_sig:
            return
        self._last_sig = sig
        for lb in self._labels:
            lb.destroy()
        self._labels = []
        for text, style in lines:
            fg = STYLE_COLOR.get(style, FG)
            size = STYLE_SIZE.get(style, 10)
            lb = tk.Label(self.body, text=text, bg=BG, fg=fg, anchor="w", justify="left",
                          wraplength=self.width - 24,
                          font=tkfont.Font(family="Consolas" if style == "big" else "Microsoft YaHei UI",
                                           size=size, weight="bold" if style in ("big", "warn", "bad") else "normal"))
            lb.pack(fill="x", pady=0)
            self._labels.append(lb)
        self.root.update_idletasks()
        h = self.head.winfo_reqheight() + self.body.winfo_reqheight() + 6
        self.root.geometry(f"{self.width}x{max(120, h)}")
