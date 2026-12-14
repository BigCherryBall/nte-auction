"""运行时数据类型：一局从开始到结算的全部输入/输出契约。

这是整个模型核心的"接口规范"：眼睛（感知/录入）负责把游戏画面变成
RoundIntel/BidsReveal/Settlement，手（UI/自动化）负责消费 Recommendation。
两侧都只依赖本模块，不依赖内部实现。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .catalog import Item
from .observations import Observation


@dataclass(frozen=True)
class PlayerSeat:
    """一名玩家（座位）。"""

    seat: int
    character: str
    name: str = ""


@dataclass(frozen=True)
class MatchSetup:
    """开局信息：只在会话创建时输入一次。"""

    venue: str
    players: tuple[PlayerSeat, ...]
    my_seat: int
    my_character: str
    conditions: tuple[str, ...] = ()
    my_instruments: tuple[str, ...] = ()
    my_assets: int = 10_000_000
    crate: str = ""


@dataclass
class RoundIntel:
    """一轮内新到的信息（公开 + 我的私有），以及我看到的"当前估价"。"""

    round: int
    public: list[Observation] = field(default_factory=list)   # 拍卖师情报等
    private: list[Observation] = field(default_factory=list)  # 我的角色技能/仪器结果
    system_estimate: int | None = None                        # 屏幕上的「当前估价」读数


@dataclass
class BidsReveal:
    """一轮结束后公示的出价（「天黑了」时只有名次）。"""

    round: int
    bids: dict[int, int] | None = None   # 座位 -> 出价
    ranks: dict[int, int] | None = None  # 座位 -> 名次（出价保密时）


@dataclass
class Settlement:
    """结算回填：真值仓库与结果（数据闭环的起点）。"""

    true_items: list[Item] | None = None
    true_value: int | None = None
    final_price: int | None = None
    winner_seat: int | None = None


@dataclass
class ValueSummary:
    """价值后验摘要。"""

    n_particles: int
    mean: float
    p10: int
    p25: int
    p50: int
    p75: int
    p90: int
    p_rich: float          # P(V >= rich_threshold)
    info_score: float      # 1 - 后验std/先验std（0=一无所知, 1=完全确定）
    rich_threshold: int


@dataclass
class Recommendation:
    """每轮输出：估值摘要 + 建议出价（含意图与预案）。"""

    round: int
    amount: int                  # 最终建议价（已过尾数处理；>= 摆烂价下限，永不为 0）
    raw_amount: int              # 引擎原始最优价（尾数处理前）
    intent: str                  # 摆烂/跟价/威慑/秒杀/压线拿下…
    value: ValueSummary
    win_prob: float              # 本口直接拿下的概率（rollout 估计）
    expected_profit: float       # 期望净收益（rollout 估计）
    alternatives: list[tuple[int, float]] = field(default_factory=list)  # (价, 期望效用) 降序
    contingency: list[str] = field(default_factory=list)                  # 预案（若…则…）
    rationale: str = ""
