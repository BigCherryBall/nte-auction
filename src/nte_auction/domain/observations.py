"""眼睛/手/环境/存储端口的只读观测与回执类型。"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.bidding import AssistantRole, Player
from nte_auction.models.contracts import MAX_ROUND, MIN_ROUND, FieldBuff
from nte_auction.models.valuation.contracts import GridItem, InfoObservation

from .enums import (
    BoxType,
    GameResult,
    InstrumentGroup,
    InstrumentId,
    PageKind,
    Venue,
)


@dataclass(frozen=True, slots=True)
class PageObservation:
    """一帧页面识别结果；带独立的稳定/前台/窗口质量标记。"""

    page: PageKind
    round_no: int = 0
    stable: bool = True
    foreground: bool = True
    window_ok: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.page, PageKind):
            raise ValueError(f"非法 PageKind：{self.page!r}")
        if (
            not isinstance(self.round_no, int)
            or isinstance(self.round_no, bool)
            or not 0 <= self.round_no <= MAX_ROUND
        ):
            raise ValueError(f"PageObservation.round_no 必须在 0..6：{self.round_no!r}")
        if self.page is PageKind.AUCTION_ROUND and not (
            MIN_ROUND <= self.round_no <= MAX_ROUND
        ):
            raise ValueError("AUCTION_ROUND 页面必须带 1..6 的回合号")
        for name, value in (
            ("stable", self.stable),
            ("foreground", self.foreground),
            ("window_ok", self.window_ok),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"PageObservation.{name} 必须是 bool")

    @property
    def is_trustworthy(self) -> bool:
        """页面稳定、窗口正常且在前台，才可据此开始任何动作。"""
        return self.stable and self.foreground and self.window_ok


@dataclass(frozen=True, slots=True)
class SetupObservation:
    """拍卖主页/准备页的场地、角色、仪器组与当前可用仪器观测。

    ``instrument_group=None`` 表示已确认当前**未装备**仪器组（主页显示
    「请选择仪器组合」占位；真实状态，不是读取失败）。此时
    ``available_instrument_ids`` 必为空；中枢据此进入选择仪器组分支。

    ``needs_refill=True``：P7 bug1 情况2（主页有组、仪器栏出现“一键补全”）。
    用户口径是“不需要判断哪件已使用、不需要滑动读取”，因此此时
    ``available_instrument_ids`` 为空且不做逐件可用性声明；中枢直接对当前组
    执行一次“一键补全 → 确认”，随后重新读取，只有确认完整后才允许开局。
    """

    venue: Venue
    assistant: AssistantRole
    instrument_group: InstrumentGroup | None
    available_instrument_ids: tuple[InstrumentId, ...]
    assets: int = 0
    needs_refill: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.venue, Venue):
            raise ValueError(f"非法 setup venue：{self.venue!r}")
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 setup assistant：{self.assistant!r}")
        if self.instrument_group is not None and not isinstance(
            self.instrument_group, InstrumentGroup
        ):
            raise ValueError(f"非法 setup instrument_group：{self.instrument_group!r}")
        if not isinstance(self.available_instrument_ids, tuple):
            raise ValueError("available_instrument_ids 必须是 tuple")
        for instrument in self.available_instrument_ids:
            if not isinstance(instrument, InstrumentId):
                raise ValueError("available_instrument_ids 元素必须是 InstrumentId")
        if len(set(self.available_instrument_ids)) != len(
            self.available_instrument_ids
        ):
            raise ValueError("available_instrument_ids 不能重复")
        if self.instrument_group is None and self.available_instrument_ids:
            raise ValueError(
                "未装备仪器组时 available_instrument_ids 必须为空"
            )
        if not isinstance(self.needs_refill, bool):
            raise ValueError(f"非法 setup needs_refill：{self.needs_refill!r}")
        if self.needs_refill and self.instrument_group is None:
            raise ValueError("needs_refill=True 时必须已装备仪器组")
        if self.needs_refill and self.available_instrument_ids:
            raise ValueError("needs_refill=True 时不得声明逐件可用仪器")
        if (
            not isinstance(self.assets, int)
            or isinstance(self.assets, bool)
            or self.assets < 0
        ):
            raise ValueError(f"非法 setup assets：{self.assets!r}")


@dataclass(frozen=True, slots=True)
class RoundObservation:
    """一个回合的完整累计观测快照（不是本轮增量）。

    ``box`` / ``buff`` / ``used_instrument_this_round`` 允许缺失：条件判断把
    缺失视为不满足；真正构造模型输入前要求 buff 已知。``system_estimate == 0``
    按公共契约表示未读到。
    """

    round_no: int
    venue: Venue
    assistant: AssistantRole
    box: BoxType | None
    buff: FieldBuff | None
    players: tuple[Player, ...]
    grid: tuple[GridItem, ...]
    infos: tuple[InfoObservation, ...]
    system_estimate: int
    assets: int
    used_instrument_this_round: InstrumentId | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.round_no, int)
            or isinstance(self.round_no, bool)
            or not MIN_ROUND <= self.round_no <= MAX_ROUND
        ):
            raise ValueError(f"非法 RoundObservation.round_no：{self.round_no!r}")
        if not isinstance(self.venue, Venue):
            raise ValueError(f"非法 venue：{self.venue!r}")
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 assistant：{self.assistant!r}")
        if self.box is not None and not isinstance(self.box, BoxType):
            raise ValueError(f"非法 box：{self.box!r}")
        if self.buff is not None and not isinstance(self.buff, FieldBuff):
            raise ValueError(f"非法 buff：{self.buff!r}")
        if not isinstance(self.players, tuple):
            raise ValueError("RoundObservation.players 必须是 tuple")
        if len(self.players) != 4:
            raise ValueError("RoundObservation.players 必须恰好 4 人")
        self_count: int = 0
        for player in self.players:
            if not isinstance(player, Player):
                raise ValueError("RoundObservation.players 元素必须是 Player")
            if player.is_myself:
                self_count += 1
        if self_count != 1:
            raise ValueError("RoundObservation.players 必须恰好一名 is_myself=True")
        if not isinstance(self.grid, tuple):
            raise ValueError("RoundObservation.grid 必须是 tuple")
        for item in self.grid:
            if not isinstance(item, GridItem):
                raise ValueError("RoundObservation.grid 元素必须是 GridItem")
        if not isinstance(self.infos, tuple):
            raise ValueError("RoundObservation.infos 必须是 tuple")
        for info in self.infos:
            if not isinstance(info, InfoObservation):
                raise ValueError("RoundObservation.infos 元素必须是 InfoObservation")
        _ensure_non_negative_int("system_estimate", self.system_estimate)
        _ensure_non_negative_int("assets", self.assets)
        if self.used_instrument_this_round is not None and not isinstance(
            self.used_instrument_this_round, InstrumentId
        ):
            raise ValueError("used_instrument_this_round 必须是 InstrumentId 或 None")


@dataclass(frozen=True, slots=True)
class PlayerLevelObservation:
    """举报界面中一名玩家的等级；等级为 0 表示已退出。"""

    player_index: int
    level: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.player_index, int)
            or isinstance(self.player_index, bool)
            or not 0 <= self.player_index < 4
        ):
            raise ValueError(f"非法 player_index：{self.player_index!r}")
        if not isinstance(self.level, int) or isinstance(self.level, bool):
            raise ValueError(f"非法 level：{self.level!r}")
        if self.level < 0:
            raise ValueError("level 不能为负")


@dataclass(frozen=True, slots=True)
class ReportObservation:
    """举报界面读到的四名玩家等级（顺序为玩家列表顺序）。"""

    levels: tuple[PlayerLevelObservation, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.levels, tuple):
            raise ValueError("ReportObservation.levels 必须是 tuple")
        seen: set[int] = set()
        for level in self.levels:
            if not isinstance(level, PlayerLevelObservation):
                raise ValueError("ReportObservation.levels 元素非法")
            if level.player_index in seen:
                raise ValueError("ReportObservation 同一玩家索引不能重复")
            seen.add(level.player_index)


@dataclass(frozen=True, slots=True)
class BidAmountObservation:
    """出价金额回读：输入框读数与当前页面/回合质量。"""

    page: PageKind
    round_no: int
    amount: int
    stable: bool = True
    foreground: bool = True
    window_ok: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.page, PageKind):
            raise ValueError(f"非法 BidAmountObservation.page：{self.page!r}")
        if not isinstance(self.round_no, int) or isinstance(self.round_no, bool):
            raise ValueError("BidAmountObservation.round_no 必须是 int")
        if not 0 <= self.round_no <= MAX_ROUND:
            raise ValueError("BidAmountObservation.round_no 越界")
        _ensure_non_negative_int("BidAmountObservation.amount", self.amount)
        for name, value in (
            ("stable", self.stable),
            ("foreground", self.foreground),
            ("window_ok", self.window_ok),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"BidAmountObservation.{name} 必须是 bool")

    @property
    def is_trustworthy(self) -> bool:
        return self.stable and self.foreground and self.window_ok


@dataclass(frozen=True, slots=True)
class SettlementObservation:
    """结算页观测；只用于正常结算局，退出局没有本对象。"""

    result: GameResult
    winner_name: str
    deal_price: int
    actual_value: int
    profit_loss: int
    bonus: int
    final_grid: tuple[GridItem, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.result, GameResult):
            raise ValueError(f"非法 GameResult：{self.result!r}")
        if not isinstance(self.winner_name, str):
            raise ValueError("SettlementObservation.winner_name 必须是 str")
        for name, value, allow_negative in (
            ("deal_price", self.deal_price, False),
            ("actual_value", self.actual_value, False),
            ("profit_loss", self.profit_loss, True),
            ("bonus", self.bonus, False),
        ):
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"SettlementObservation.{name} 必须是 int")
            if not allow_negative and value < 0:
                raise ValueError(f"SettlementObservation.{name} 不能为负")
        if self.result is GameResult.NO_SALE and self.winner_name:
            raise ValueError("流拍时 winner_name 必须为空")
        if self.result is not GameResult.NO_SALE and not self.winner_name:
            raise ValueError("有胜者时 winner_name 不能为空")
        if not isinstance(self.final_grid, tuple):
            raise ValueError("SettlementObservation.final_grid 必须是 tuple")
        for item in self.final_grid:
            if not isinstance(item, GridItem):
                raise ValueError("final_grid 元素必须是 GridItem")


@dataclass(frozen=True, slots=True)
class PreflightReport:
    """环境/窗口/资源的只读预检结果。"""

    ok: bool
    blockers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise ValueError("PreflightReport.ok 必须是 bool")
        if not isinstance(self.blockers, tuple):
            raise ValueError("PreflightReport.blockers 必须是 tuple")
        for blocker in self.blockers:
            if not isinstance(blocker, str) or not blocker:
                raise ValueError("PreflightReport.blockers 元素必须是非空 str")
        if self.ok and self.blockers:
            raise ValueError("预检通过时 blockers 必须为空")
        if not self.ok and not self.blockers:
            raise ValueError("预检失败时必须给出至少一个 blocker")


@dataclass(frozen=True, slots=True)
class SaveResult:
    """对局记录写入尝试的回执；写库端不自行重试。"""

    ok: bool
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise ValueError("SaveResult.ok 必须是 bool")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error
        ):
            raise ValueError("SaveResult.error 必须是非空 str 或 None")
        if self.ok and self.error is not None:
            raise ValueError("SaveResult.ok=True 时 error 必须为 None")
        if not self.ok and self.error is None:
            raise ValueError("SaveResult.ok=False 时必须给 error")


def _ensure_non_negative_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} 必须是非负 int：{value!r}")
