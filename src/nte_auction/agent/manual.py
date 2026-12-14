# -*- coding: utf-8 -*-
"""手动补录：任何一项读数自动失败时，用热键弹一个轻量的表单补进去。

设计：**通用表单**，不在代码里写死具体字段；调用方给字段定义。默认值会预填上一次的值，
所以最常见的操作是"看一眼、回车"。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


def ask_form(title: str, fields: list[tuple[str, str, str]], hint: str = "") -> dict[str, str] | None:
    """弹出一个表单。fields: [(key, 标签, 默认值)]；返回 {key: 文本} 或 None（取消）。"""
    win = tk.Toplevel()
    win.title(title)
    win.configure(bg="#101318")
    win.attributes("-topmost", True)
    win.resizable(False, False)
    tk.Label(win, text=title, bg="#101318", fg="#e6e9ef",
             font=("Microsoft YaHei UI", 11, "bold")).grid(row=0, column=0, columnspan=2,
                                                           sticky="w", padx=12, pady=(10, 2))
    if hint:
        tk.Label(win, text=hint, bg="#101318", fg="#8b95a7", wraplength=340, justify="left",
                 font=("Microsoft YaHei UI", 8)).grid(row=1, column=0, columnspan=2,
                                                      sticky="w", padx=12, pady=(0, 6))
    entries: dict[str, tk.Entry] = {}
    for i, (key, label, default) in enumerate(fields):
        tk.Label(win, text=label, bg="#101318", fg="#c8d0dd",
                 font=("Microsoft YaHei UI", 9)).grid(row=2 + i, column=0, sticky="w",
                                                      padx=12, pady=4)
        e = tk.Entry(win, width=26, bg="#1b2230", fg="#e6e9ef", insertbackground="#e6e9ef",
                     font=("Consolas", 11))
        e.insert(0, default)
        e.grid(row=2 + i, column=1, padx=12, pady=4)
        entries[key] = e
    result: dict[str, str] = {}

    def ok(_ev=None):
        result.update({k: e.get().strip() for k, e in entries.items()})
        win.destroy()

    def cancel(_ev=None):
        win.destroy()

    row = 2 + len(fields)
    ttk.Button(win, text="确定(Enter)", command=ok).grid(row=row, column=0, padx=12, pady=10,
                                                        sticky="e")
    ttk.Button(win, text="取消(Esc)", command=cancel).grid(row=row, column=1, padx=12, pady=10,
                                                          sticky="w")
    win.bind("<Return>", ok)
    win.bind("<Escape>", cancel)
    if fields:
        win.after(50, lambda: entries[fields[0][0]].focus_set())
    win.grab_set()
    win.wait_window()
    return result or None


def ask_number(title: str, label: str, default: str = "") -> int | None:
    """只要一个整数（金额/件数都适用）。"""
    r = ask_form(title, [("v", label, default)])
    if not r:
        return None
    digits = "".join(ch for ch in r["v"] if ch.isdigit())
    return int(digits) if digits else None
