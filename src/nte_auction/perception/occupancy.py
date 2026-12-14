# -*- coding: utf-8 -*-
"""占用范围推算：从"看见的藏品"反推仓的总格数。

游戏生成规则（用户确认）：**贪婪左上优先**——新藏品总是找最靠上、其次最靠左的空位
（行优先扫描，先试上面一行能不能横向放下）。于是"某件藏品出现在 (r,c)"本身携带信息：

    1×1 出现在 (r,c)  ⇒  它前面的 r*10+c 格必然是满的（1×1 在任何空格都放得下）
    5×5 出现在 (11,1) ⇒  第 0~10 行放不下 5×5，但**不等于**它们满了
                          （可能 7~10 行 7~10 列有个 4×4 缺口）

所以这里给两个数：
    lower : **确定的**下界（只有 1×1 的观测能给出严格下界；其它形状给保守下界）
    est   : **经验估计**（"最远那件藏品的脚印必须放得下"，即 r*10+c+格数）
    extent: 已揭示区域的最远行（用于"后面还有没有东西"的判断）

这些都是"大概值"，正如用户所说：大多数时候总格数只能估个范围。
喂给模型时用 est（走 TotalCells 的 DP 条件采样），并在界面上标明"这是估算"。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Occupancy:
    lower: int          # 确定的下界（格）
    est: int            # 经验估计（格）
    revealed: int       # 已揭示的格数
    far_row: int        # 已揭示的最远行（0 起）
    far_col: int
    items: int          # 已识别出的藏品件数

    @property
    def ratio(self) -> float:
        """已揭示格数 / 估计总格数 —— "我看清了多少"的信息量指标。"""
        return 0.0 if self.est <= 0 else self.revealed / self.est

    def describe(self) -> str:
        return (f"占用：已揭示 {self.revealed} 格 / 估计总量 {self.est} 格"
                f"（下界 {self.lower}，看清 {self.ratio:.0%}，最远到第 {self.far_row + 1} 行）")


def occupancy(regions, cols: int = 10) -> Occupancy:
    """从已识别的矩形列表推算占用情况。"""
    revealed = 0
    lower = 0
    est = 0
    far_r = far_c = -1
    items = 0
    for r in regions:
        cells = r.rows * r.cols
        revealed += cells
        items += 1
        idx = r.y * cols + r.x                      # 左上角在行优先序里的位置
        if (r.rows, r.cols) == (1, 1):
            lower = max(lower, idx + 1)             # 1×1：前面必须全满
        else:
            # 保守下界：它前面至少有"放不下它"的区域，用同一行之前的格数做弱下界
            lower = max(lower, r.y * cols)
        est = max(est, idx + cells)                 # 它的脚印必须能装进仓里
        far_r = max(far_r, r.y + r.rows - 1)
        far_c = max(far_c, r.x + r.cols - 1)
    lower = max(lower, revealed)
    est = max(est, lower, revealed)
    return Occupancy(lower=lower, est=est, revealed=revealed,
                     far_row=far_r, far_col=far_c, items=items)
