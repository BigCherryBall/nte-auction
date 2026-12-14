# -*- coding: utf-8 -*-
"""找游戏窗口 + 截屏。只做像素搬运，不含业务逻辑。

不依赖第三方截屏库（用 Pillow 自带的 ImageGrab，Windows 下走 GDI）：
- DPI 感知必须开，否则 125%/150% 缩放下窗口坐标会错位；
- 只截游戏**客户区**（无边框全屏时 = 整屏）；
- 找不到窗口时退化为整屏截图，并把 client_rect 记为整屏（标定时用户可手动指定）。
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

if sys.platform == "win32":
    from ctypes import wintypes
else:  # Linux/macOS 开发机上仍可导入本模块；实时截屏/窗口 API 仅 Windows 可用
    wintypes = None


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)     # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


if sys.platform == "win32":
    enable_dpi_awareness()


@dataclass
class Rect:
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)

    def __str__(self) -> str:
        return f"({self.left},{self.top}) {self.width}×{self.height}"


@dataclass
class Window:
    hwnd: int
    title: str
    client: Rect

    def __str__(self) -> str:
        return f"[{self.title}] {self.client}"


def _enum_windows():
    u = ctypes.WinDLL("user32", use_last_error=True)
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    u.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    out = []

    def cb(hwnd, _):
        try:
            if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd):
                return True
            n = u.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            r = wintypes.RECT()
            u.GetClientRect(hwnd, ctypes.byref(r))
            pt = wintypes.POINT(0, 0)
            u.ClientToScreen(hwnd, ctypes.byref(pt))
            w, h = r.right - r.left, r.bottom - r.top
            if w >= 640 and h >= 360:
                out.append((hwnd, buf.value, Rect(pt.x, pt.y, w, h)))
        except Exception:
            pass
        return True

    u.EnumWindows(EnumProc(cb), 0)
    return out


def find_window(titles=("异环", "Neverness", "NTE"), blacklist=None) -> Window | None:
    """按标题关键字找最大的可见窗口（兼容老调用）。选窗逻辑见 window_candidates。"""
    cands = window_candidates(titles, blacklist)
    return cands[0] if cands else None


# 明显不是游戏的窗口（浏览器/编辑器/聊天工具……）。这些窗口标题里也可能带"异环"
# （比如本项目自己的 Web 界面标题就叫"异环竞拍小游戏画面识别集成"），必须排除，
# 否则会抓到它们的画面 —— 表现就是"程序没反应、一直是待机"。
WINDOW_BLACKLIST = ("deepseek", "harness", "chrome", "edge", "firefox", "opera",
                    "visual studio", "code", "notepad", "记事本", "word", "excel",
                    "photoshop", "qq", "wechat", "微信", "telegram", "discord",
                    "obs", "terminal", "powershell", "cmd.exe", "explorer")


def window_candidates(titles=("异环", "Neverness", "NTE"), blacklist=None) -> list[Window]:
    """按"像不像游戏"排序的候选窗口。

    评分优先级：标题以关键字开头 > 含关键字；然后按面积从大到小。
    再**排除黑名单**（浏览器/编辑器这类，标题里碰巧带关键字的）。
    最后一步（由调用方做）还得用画面内容验证 —— 只有真游戏窗口才读得出"竞拍第N回合"。
    """
    bl = tuple(x.lower() for x in (blacklist or WINDOW_BLACKLIST))
    cands = _enum_windows()
    scored = []
    for hwnd, title, rect in cands:
        low = title.lower()
        if any(b and b in low for b in bl):
            continue
        hit = None
        for i, t in enumerate(titles):
            if t and t in title:
                hit = (0 if title.strip().startswith(t) else 1, i)
                break
        if hit is None:
            continue
        scored.append((hit[0], hit[1], -rect.width * rect.height, Window(hwnd, title, rect)))
    scored.sort(key=lambda s: (s[0], s[1], s[2]))
    return [s[3] for s in scored]


def list_windows(limit: int = 20) -> list[tuple[str, Rect]]:
    """列出所有可见大窗口（排错用：看看程序到底能看见哪些窗口）。"""
    out = [(title, rect) for _h, title, rect in _enum_windows()]
    out.sort(key=lambda t: -t[1].width * t[1].height)
    return out[:limit]


def screen_rect() -> Rect:
    u = ctypes.windll.user32
    return Rect(0, 0, u.GetSystemMetrics(0), u.GetSystemMetrics(1))


def foreground_hwnd() -> int:
    try:
        return int(ctypes.windll.user32.GetForegroundWindow())
    except Exception:
        return 0


def is_foreground(win: Window | None) -> bool:
    """游戏窗口是不是当前前台窗口（或其子窗口）。

    为什么重要：**截屏抓的是屏幕像素**，游戏被别的窗口盖住时，抓到的其实是上层窗口，
    识别出来全是垃圾。所以采集前要确认游戏真的在最前面。
    """
    if win is None:
        return False
    fg = foreground_hwnd()
    if not fg:
        return False
    if fg == win.hwnd:
        return True
    try:                                    # 前台可能是游戏的全屏/子窗口
        root = ctypes.windll.user32.GetAncestor(fg, 2)   # GA_ROOT
        return int(root) == win.hwnd
    except Exception:
        return False


def grab(rect: Rect | None = None) -> Image.Image:
    """截取屏幕的一块（默认整屏），返回 RGB 图。"""
    from PIL import ImageGrab
    r = rect or screen_rect()
    img = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom), all_screens=True)
    return img.convert("RGB")


def grab_window(win: Window | None = None, titles=None) -> tuple[Image.Image, Rect, str]:
    """截游戏客户区；找不到窗口就整屏。返回 (图, 实际区域, 说明)。"""
    win = win or find_window(titles or ("异环", "Neverness", "NTE"))
    if win is None:
        r = screen_rect()
        return grab(r), r, "整屏（没找到游戏窗口）"
    return grab(win.client), win.client, f"[{win.title}] 客户区"


def save_frame(img: Image.Image, tag: str, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{tag}.png"
    img.save(p)
    return p


# ---------------------------------------------------------------------------
# 画面归一化：不管游戏跑什么分辨率/窗口大小，先变成 1920×1080 再识别。
#
# 为什么这么做（比"把模板放大到屏幕尺寸"严格更好）：
# - 素材库 227 张图标模板是 1080p 原生截图 → 归一化后模板缩放系数恒为 1.0，**零插值**；
# - 高分辨率（1440p/2160p）是**下采样**，用真实像素信息；而放大模板是凭空造像素；
# - 格宽恒为 56.29px → 网格标定只剩"平移"两个未知量（拟合格宽正是之前把整仓切碎的元凶）；
# - OCR 区域 1:1 命中，彻底消掉 scale/offset 的歧义（越界崩溃的根源）；
# - 别人用任何分辨率都能跑，程序内部只有一种尺寸。
# ---------------------------------------------------------------------------
RESAMPLE_ALIASES = {
    "nearest": "NEAREST", "box": "BOX", "bilinear": "BILINEAR", "bicubic": "BICUBIC",
    "hamming": "HAMMING", "lanczos": "LANCZOS", "area": "LANCZOS", "antialias": "LANCZOS",
}


def resample_filter(name: str) -> int:
    """配置里的插值算法名 → PIL 常量。未知名字退回 LANCZOS（质量最好）。"""
    key = RESAMPLE_ALIASES.get(str(name or "").strip().lower())
    if key is None:
        return Image.LANCZOS
    return getattr(Image, key, Image.LANCZOS)


def normalize(img: Image.Image, target: tuple[int, int] = (1920, 1080),
              resample: str = "LANCZOS") -> tuple[Image.Image, tuple[float, float, float]]:
    """把截好的**客户区**画面归一化成 target 尺寸。

    做法：游戏 UI 按 `s = min(宽/1920, 高/1080)` 等比缩放并居中（黑边/留白），
    所以先按 s 算出"内容区"矩形、居中裁掉黑边，再缩放到 target。
    返回 (归一化图, (s, tx, ty))；tf 用于把 1080p 基准坐标换算回**屏幕像素**
    （整仓采集的滚轮落点、将来可能的自动填价都用它）。
    """
    W, H = int(target[0]), int(target[1])
    w, h = img.size
    if (w, h) == (W, H):
        return img, (1.0, 1.0, 0.0, 0.0)
    s = min(w / W, h / H)
    cw, ch = max(1, int(round(W * s))), max(1, int(round(H * s)))
    tx = (w - cw) // 2
    ty = (h - ch) // 2
    crop = img.crop((tx, ty, tx + cw, ty + ch))
    out = crop.resize((W, H), resample_filter(resample))
    return out, (s, float(tx), float(ty))


def base_to_client(point: tuple[int, int], tf: tuple[float, float, float, float]
                   ) -> tuple[int, int]:
    """1080p 基准坐标 → 客户区像素（用 normalize 返回的 tf）。"""
    s, tx, ty = tf[0], tf[1], tf[2]
    return (int(round(tx + point[0] * s)), int(round(ty + point[1] * s)))


def signature(img: Image.Image, size: tuple[int, int] = (48, 12)) -> bytes:
    """画面指纹：缩到极小灰度图后取字节。用来"画面没变就别做 OCR"。

    OCR 一次 0.3~1 秒（本机实测），而轮询一秒一次 —— 不做指纹的话 CPU 会被吃满。
    缩略图只能区分块状变化，但"回合横幅变化"是整块重绘，足够灵敏。
    """
    g = img.convert("L").resize(size, Image.BILINEAR)
    return g.tobytes()


def grab_region(win: Rect | None, box: tuple[int, int, int, int]) -> Image.Image:
    """按"客户区内的像素框"截一小块（box 是相对客户区的 px）。"""
    base = win or screen_rect()
    x0, y0, x1, y1 = box
    r = Rect(base.left + max(0, x0), base.top + max(0, y0),
             max(1, x1 - x0), max(1, y1 - y0))
    return grab(r)


def sig_diff(a: bytes, b: bytes) -> tuple[float, int]:
    """两张指纹的差异：返回 (平均绝对差, 差异>20 的像素数)。

    实测（本作游戏 UI 的回合横幅，48×12 指纹）：
        同一回合的不同画面 → 均值 0.49、>20 的像素 0 个
        回合号变了         → 均值 1.97、>20 的像素 6 个
    所以用"至少 3 个像素变化超过 20"或"均值 > 1.2"判定"真的变了"，
    背景微光/动画扰动不会触发 OCR。
    """
    import numpy as _np
    x = _np.frombuffer(a, dtype=_np.uint8).astype(_np.int16)
    y = _np.frombuffer(b, dtype=_np.uint8).astype(_np.int16)
    if x.shape != y.shape:
        return 255.0, len(x)
    d = _np.abs(x - y)
    return float(d.mean()), int((d > 20).sum())


def sig_changed(a: bytes, b: bytes, mean_tol: float = 1.2, big: int = 3) -> bool:
    if a is None or b is None:
        return True
    m, n = sig_diff(a, b)
    return n >= big or m > mean_tol


def window_exists() -> bool:
    return find_window() is not None


# ---------------------------------------------------------------------------
# 鼠标滚轮（整仓采集要滚动货仓）。ctypes 调 user32，不需要第三方库。
# ---------------------------------------------------------------------------
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120


def move_mouse(x: int, y: int) -> None:
    try:
        ctypes.windll.user32.SetCursorPos(int(x), int(y))
    except Exception:
        pass


def wheel(notches: int, delay: float = 0.008) -> None:
    """正数向上滚、负数向下滚；逐格发送（游戏一般不会丢）。"""
    u = ctypes.windll.user32
    step = WHEEL_DELTA if notches > 0 else -WHEEL_DELTA
    for _ in range(abs(int(notches))):
        u.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, ctypes.c_ulong(step & 0xFFFFFFFF), 0)
        time.sleep(delay)


def scroll_at(point: tuple[int, int], notches: int, settle: float = 0.35,
              restore_cursor: tuple[int, int] | None = None) -> None:
    """把鼠标移到 point 上滚 notches 格，等画面稳定；可选把光标还回去。"""
    move_mouse(*point)
    time.sleep(0.02)
    wheel(notches)
    time.sleep(settle)
    if restore_cursor:
        move_mouse(*restore_cursor)


if __name__ == "__main__":      # 手工冒烟：python -m perception.screen
    w = find_window()
    print("窗口:", w if w else "未找到")
    img, rect, note = grab_window(w)
    print("截图:", note, img.size)
    p = save_frame(img, "smoke", Path(os.environ.get("TEMP", ".")))
    print("已存:", p)
