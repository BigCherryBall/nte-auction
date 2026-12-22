"""P4 手部的集中布局与标定表。

所有目标都用 1920×1080 设计坐标表示，由 ``GuardedInput`` 依据实时窗口客户区
原点换算到桌面像素。流程代码不再散落坐标常数；界面改版或客户区尺寸不符时
由 ``WindowGuard`` / ``CalibrationProfile`` 拒绝发送输入。

本表来自 2026-12-20 对当前版本游戏经人工监督完成的实机校准。只覆盖 P4 的
固定动作；不声称支持其它分辨率、独占全屏或改版后的界面。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from nte_auction.domain.enums import (
    InstrumentGroup,
    InstrumentId,
    Venue,
)

CALIBRATION_VERSION: str = "2026-12-20.p7.3"
"""布局标定版本；改动任何目标/滚动落点都必须同步递增。"""

DESIGN_WIDTH: int = 1920
DESIGN_HEIGHT: int = 1080
"""标定依据的客户区基准尺寸（1920×1080 物理像素，1:1）。"""

MAX_BID_DIGITS: int = 9
"""当前出价面板输入范围验证到的最大位数（实机范围 0~221,854,249）。"""


@dataclass(frozen=True, slots=True)
class DesignPoint:
    """设计坐标中的一个点击/滚轮点（1920×1080 客户区像素）。"""

    x: int
    y: int

    def __post_init__(self) -> None:
        if not isinstance(self.x, int) or isinstance(self.x, bool):
            raise ValueError(f"DesignPoint.x 必须是 int：{self.x!r}")
        if not isinstance(self.y, int) or isinstance(self.y, bool):
            raise ValueError(f"DesignPoint.y 必须是 int：{self.y!r}")


@dataclass(frozen=True, slots=True)
class ClientSize:
    """客户区像素尺寸。"""

    width: int
    height: int

    def __post_init__(self) -> None:
        for name, value in (("width", self.width), ("height", self.height)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"ClientSize.{name} 必须是非负 int：{value!r}")


DESIGN_SIZE: ClientSize = ClientSize(DESIGN_WIDTH, DESIGN_HEIGHT)


class UiTarget(Enum):
    """集中维护的游戏界面语义目标。"""

    HOME_INSTRUMENT_CARD = "home_instrument_card"
    HOME_INSTRUMENT_GROUP_LIST_SCROLL_AREA = "home_instrument_group_list_scroll_area"
    HOME_SELECT_VENUE = "home_select_venue"
    HOME_VENUE_SELECT_CLOSE = "home_venue_select_close"
    HOME_START_MATCH = "home_start_match"
    HOME_CLOSE = "home_close"
    HOME_INSTRUMENT_PANEL_CLOSE = "home_instrument_panel_close"
    DIALOG_CONFIRM = "dialog_confirm"
    DIALOG_CANCEL = "dialog_cancel"
    INSTRUMENT_GROUP_ACTION = "instrument_group_action"
    ROUND_INSTRUMENT_BUTTON = "round_instrument_button"
    ROUND_INSTRUMENT_LIST_SCROLL_TOP = "round_instrument_list_scroll_top"
    ROUND_INSTRUMENT_LIST_SCROLL_BOTTOM = "round_instrument_list_scroll_bottom"
    ROUND_INSTRUMENT_LIST_CLOSE = "round_instrument_list_close"
    INSTRUMENT_USE_BUTTON = "instrument_use_button"
    ROUND_REPORT_BUTTON = "round_report_button"
    REPORT_CLOSE_BUTTON = "report_close_button"
    ROUND_EXIT_BUTTON = "round_exit_button"
    ROUND_BID_BUTTON = "round_bid_button"
    BID_CLEAR_BUTTON = "bid_clear_button"
    BID_CONFIRM_BUTTON = "bid_confirm_button"
    BID_CLOSE_BUTTON = "bid_close_button"
    SETTLEMENT_SKIP_BUTTON = "settlement_skip_button"
    SETTLEMENT_EXIT_BUTTON = "settlement_exit_button"
    MAP_CITY_LIFE_BUTTON = "map_city_life_button"
    CITY_LIFE_IMMEDIATE_FALL_CARD = "city_life_immediate_fall_card"
    GRID_SCROLL_TOP_ARROW = "grid_scroll_top_arrow"
    GRID_SCROLL_MIDDLE_TRACK = "grid_scroll_middle_track"
    GRID_SCROLL_BOTTOM_ARROW = "grid_scroll_bottom_arrow"


# 2026-12-20 实机校准确认的静态目标（设计坐标，居中点）。
_TARGET_POINTS: dict[UiTarget, DesignPoint] = {
    # 主页：未装备/已装备仪器组两种状态共用（1400,900）在仪器组卡片内。
    UiTarget.HOME_INSTRUMENT_CARD: DesignPoint(1400, 900),
    # 仪器组弹层左侧“仪器组列表”的滚动落点（滚轮只影响指针所在的左侧列表）。
    UiTarget.HOME_INSTRUMENT_GROUP_LIST_SCROLL_AREA: DesignPoint(250, 650),
    # 「选择会场」按钮文字中心；点击后进入三卡片会场选择页。
    UiTarget.HOME_SELECT_VENUE: DesignPoint(1764, 688),
    # 会场选择页右上角关闭 X；点击后返回拍卖主页。
    UiTarget.HOME_VENUE_SELECT_CLOSE: DesignPoint(1833, 64),
    # 「开始匹配」按钮中心；点击后弹出扣入场费确认框。
    UiTarget.HOME_START_MATCH: DesignPoint(1660, 994),
    # 主页右上角关闭按钮（回到大世界）。
    UiTarget.HOME_CLOSE: DesignPoint(1818, 65),
    # 「仪器组合」弹层右上角关闭按钮。
    UiTarget.HOME_INSTRUMENT_PANEL_CLOSE: DesignPoint(1093, 160),
    # 所有二级确认框的「确认」/「取消」中心（补全、购买、开始匹配共用）。
    UiTarget.DIALOG_CONFIRM: DesignPoint(1158, 711),
    UiTarget.DIALOG_CANCEL: DesignPoint(760, 711),
    # 仪器组弹层底部按钮：可能是「使用」「购买并使用」或「一键补全」，中心一致。
    UiTarget.INSTRUMENT_GROUP_ACTION: DesignPoint(733, 965),
    # 回合页底部「仪器」按钮。
    UiTarget.ROUND_INSTRUMENT_BUTTON: DesignPoint(403, 1006),
    # 局内仪器列表滚动条顶部小箭头。2026-12-20 实机截图（1920×1080）实测箭头
    # 三角区域 y=241..250、中心约 (681,246)；旧值 (682,223) 落在列表上方空白，
    # 在 5 件组（无滚动条）还会被游戏当作“点外面”直接关闭仪器窗口（21:38 复现）。
    # 该归零点击只应在 6 件组（列表有滚动条）使用，见 round_instrument_uses_scrollbar。
    UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_TOP: DesignPoint(681, 246),
    # 局内「仪器列表」右侧滚动条底部箭头；向下滚到底以显示第 6 行（高级泛用/高级品鉴）。
    UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_BOTTOM: DesignPoint(682, 899),
    # 局内仪器列表右上角关闭 X；点击后自动关闭列表并回到当前回合。
    UiTarget.ROUND_INSTRUMENT_LIST_CLOSE: DesignPoint(692, 158),
    # 局内仪器列表底部「使用」按钮。
    UiTarget.INSTRUMENT_USE_BUTTON: DesignPoint(390, 965),
    # 回合页顶部「举报」按钮。
    UiTarget.ROUND_REPORT_BUTTON: DesignPoint(1345, 94),
    # 玩家列表（举报页）右上角关闭 X。
    UiTarget.REPORT_CLOSE_BUTTON: DesignPoint(1866, 56),
    # 回合页左上角 ESC 退出图标（不是图标下方的 ESC 文字）。
    UiTarget.ROUND_EXIT_BUTTON: DesignPoint(46, 62),
    # 回合页底部「出价」按钮（打开出价输入层）。
    UiTarget.ROUND_BID_BUTTON: DesignPoint(1741, 1006),
    # 出价输入层：清空 / 确认出价 / 关闭 X。
    UiTarget.BID_CLEAR_BUTTON: DesignPoint(977, 963),
    UiTarget.BID_CONFIRM_BUTTON: DesignPoint(1320, 958),
    UiTarget.BID_CLOSE_BUTTON: DesignPoint(1504, 550),
    # 结算页：先「跳过动画」，再「退出(Ns)」；退出后进入加载/返回主页。
    UiTarget.SETTLEMENT_SKIP_BUTTON: DesignPoint(1450, 1001),
    UiTarget.SETTLEMENT_EXIT_BUTTON: DesignPoint(1745, 1002),
    # 大世界 → 地图：M 键打开地图；左下角「都市闲趣」；滚动到底的「即刻落槌」卡片。
    UiTarget.MAP_CITY_LIFE_BUTTON: DesignPoint(110, 1005),
    UiTarget.CITY_LIFE_IMMEDIATE_FALL_CARD: DesignPoint(500, 760),
    # 网格滚动条（回合页网格右侧）：不采用滚轮，直接点击轨道定点。
    # 轨道箭头实测：上箭头 215..222，下箭头 764..771；滑块高 222，可移动范围顶 226→底 542。
    # 轨道点击把滑块中心对齐到点击 y。三页沿用达芙计算器已验证的 0 / 8 / 15 行
    # 覆盖（顶页 1-10、中页 9-18、底页 16-25 行）：8 行 → 滑块顶≈395 → 点 y≈505。
    UiTarget.GRID_SCROLL_TOP_ARROW: DesignPoint(1888, 218),
    UiTarget.GRID_SCROLL_MIDDLE_TRACK: DesignPoint(1888, 505),
    UiTarget.GRID_SCROLL_BOTTOM_ARROW: DesignPoint(1888, 768),
}

_VENUE_POINTS: Mapping[Venue, DesignPoint] = MappingProxyType(
    {
        Venue.SEA_SHELL: DesignPoint(465, 798),
        Venue.CORAL: DesignPoint(958, 798),
        Venue.PEARL: DesignPoint(1457, 798),
    }
)

# 仪器组列表定位后的目标卡片点击点。点击只是预览，需再点底部按钮。
# 实测（2026-12-20）游戏列表共 10 组：往下滚到底可见
# 高级品鉴（顶端截断）、超级品鉴、超级估值、至尊；往上滚到顶可见
# 初级泛用、初级数据、中级泛用、中级价值（后三类旧组不在支持枚举中）。
_GROUP_ROW_POINTS: Mapping[InstrumentGroup, DesignPoint] = MappingProxyType(
    {
        InstrumentGroup.GENERAL_BASIC: DesignPoint(200, 300),
        InstrumentGroup.GENERAL_ADVANCED: DesignPoint(200, 300),
        InstrumentGroup.APPRAISAL_ADVANCED: DesignPoint(200, 300),
        InstrumentGroup.SUPER_APPRAISAL: DesignPoint(200, 440),
        InstrumentGroup.SUPER_VALUATION: DesignPoint(200, 636),
        InstrumentGroup.SUPREME: DesignPoint(200, 790),
    }
)

# 仪器组列表滚动：向下 -80 格到底；向上 +80 格到顶（实测 -72 已到底，留余量）。
_GROUP_SCROLL_POINT: DesignPoint = DesignPoint(250, 650)
_GROUP_SCROLL_DOWN_NOTCHES: int = -80
_GROUP_SCROLL_UP_NOTCHES: int = 80
_GROUP_SCROLL_GENERAL_UP_NOTCHES: int = 5


@dataclass(frozen=True, slots=True)
class InstrumentGroupNavigation:
    """从仪器组弹层当前状态定位到目标组：先后滚动序列 + 目标卡片点击点。"""

    scrolls: tuple[tuple[DesignPoint, int], ...]
    row_point: DesignPoint

    def __post_init__(self) -> None:
        if not isinstance(self.scrolls, tuple) or not self.scrolls:
            raise ValueError("InstrumentGroupNavigation.scrolls 必须是非空 tuple")
        for point, notches in self.scrolls:
            if not isinstance(point, DesignPoint):
                raise ValueError("scrolls 元素必须是 (DesignPoint, int)")
            if (
                not isinstance(notches, int)
                or isinstance(notches, bool)
                or notches == 0
                or abs(notches) > 80
            ):
                raise ValueError("scrolls.notches 必须在 -80..-1 / 1..80")
        if not isinstance(self.row_point, DesignPoint):
            raise ValueError("InstrumentGroupNavigation.row_point 必须是 DesignPoint")

# 大世界/都市闲趣滚动（菜单本身仍用滚轮；网格采样不用滚轮）。
_CITY_LIFE_SCROLL_POINT: DesignPoint = DesignPoint(960, 600)
_CITY_LIFE_SCROLL_DOWN_NOTCHES: int = -80
_MAP_KEY_VK: int = 0x4D  # M

# 局内「仪器列表」可见行的点击中心。前 5 行在未滚动面板中可见；第 6 行只在点击
# 列表滚动条底部箭头（滚到底）后可见，其实机点击点也在这里（2026-12-20 验证：
# 高级品鉴第 6 行「特殊品鉴仪器」滚动后点击 (300,810) 成功使用）。
# 5 件组（至尊/超级品鉴/超级估值）没有滚动条，5 行直接铺满，行坐标与 6 件组
# 顶部前 5 行相同；2026-12-20 21:30 至尊组截图已验证第 4 行 (300,660) 可正常高亮。
# 行文案/说明的 OCR 中心：row1≈(270,248)、row2≈(270,380)、row3≈(270,512)、
# row4≈(270,644)、row5≈(270,776)；点击点放在卡片中部，避开图标与文字边缘。
_ROUND_INSTRUMENT_ROWS: tuple[DesignPoint, ...] = (
    DesignPoint(300, 270),
    DesignPoint(300, 395),
    DesignPoint(300, 528),
    DesignPoint(300, 660),
    DesignPoint(300, 792),
    DesignPoint(300, 810),
)
_ROUND_INSTRUMENT_TOP_ROWS: int = 5


def _remaining_round_instruments(
    group: InstrumentGroup,
    used_instruments: Iterable[InstrumentId] = (),
) -> tuple[InstrumentId, ...]:
    """按游戏局内列表删除已用仪器的规则，返回剩余可见仪器（保持原顺序）。"""
    used: frozenset[InstrumentId] = frozenset(used_instruments)
    for instrument in used:
        if not isinstance(instrument, InstrumentId):
            raise ValueError(f"used_instruments 含非法仪器：{instrument!r}")
    return tuple(item for item in group.instruments if item not in used)


# 出价面板数字键中心（实测 1920×1080）。
_DIGIT_POINTS: Mapping[str, DesignPoint] = MappingProxyType(
    {
        "1": DesignPoint(459, 581),
        "2": DesignPoint(627, 582),
        "3": DesignPoint(795, 581),
        "4": DesignPoint(459, 709),
        "5": DesignPoint(627, 709),
        "6": DesignPoint(795, 709),
        "7": DesignPoint(459, 837),
        "8": DesignPoint(627, 837),
        "9": DesignPoint(795, 837),
        "0": DesignPoint(459, 965),
    }
)


class GridScrollTarget(Enum):
    """网格三页采集的落点；用滚动条直接点击而不是滚轮。"""

    TOP = "grid_top"
    MIDDLE = "grid_middle"
    BOTTOM = "grid_bottom"


@dataclass(frozen=True, slots=True)
class CalibrationProfile:
    """一套经过实机验证的布局与标定版本。

    作为 ``GameHand`` 的只读构造参数；版本不是当前 ``CALIBRATION_VERSION``、
    或客户区不是标定的 1920×1080 时，守卫拒绝输入并返回 NOT_SENT。
    """

    version: str
    client_size: ClientSize
    max_bid_digits: int = MAX_BID_DIGITS

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version:
            raise ValueError("CalibrationProfile.version 必须是非空 str")
        if not isinstance(self.client_size, ClientSize):
            raise ValueError("CalibrationProfile.client_size 必须是 ClientSize")
        if (
            not isinstance(self.max_bid_digits, int)
            or isinstance(self.max_bid_digits, bool)
            or not 1 <= self.max_bid_digits <= 18
        ):
            raise ValueError(
                "CalibrationProfile.max_bid_digits 必须在 1..18："
                f"{self.max_bid_digits!r}"
            )

    def target(self, target: UiTarget) -> DesignPoint:
        if not isinstance(target, UiTarget):
            raise ValueError(f"target 必须是 UiTarget：{target!r}")
        point: DesignPoint = _TARGET_POINTS[target]
        self._validate_point(point)
        return point

    def venue_point(self, venue: Venue) -> DesignPoint:
        if not isinstance(venue, Venue):
            raise ValueError(f"venue 必须是 Venue：{venue!r}")
        point: DesignPoint = _VENUE_POINTS[venue]
        self._validate_point(point)
        return point

    def group_row_point(self, group: InstrumentGroup) -> DesignPoint:
        if not isinstance(group, InstrumentGroup):
            raise ValueError(f"group 必须是 InstrumentGroup：{group!r}")
        point: DesignPoint = _GROUP_ROW_POINTS[group]
        self._validate_point(point)
        return point

    def digit_point(self, digit: str) -> DesignPoint:
        if not isinstance(digit, str) or digit not in _DIGIT_POINTS:
            raise ValueError(f"digit 必须是单个数字字符：{digit!r}")
        point: DesignPoint = _DIGIT_POINTS[digit]
        self._validate_point(point)
        return point

    def round_instrument_point(
        self,
        group: InstrumentGroup,
        instrument: InstrumentId,
        *,
        used_instruments: Iterable[InstrumentId] = (),
    ) -> DesignPoint:
        """返回局内仪器列表中该仪器所在行的点击点。

        已用仪器会从局内列表消失，剩余项按原顺序上移；因此行号必须按
        ``used_instruments`` 扣减后的剩余列表计算。第 1~5 行用于未滚动的列表；
        第 6 行（仅在仍有 6 行时存在）的点击点只在先滚到底后使用。
        """
        if not isinstance(group, InstrumentGroup):
            raise ValueError(f"group 必须是 InstrumentGroup：{group!r}")
        if not isinstance(instrument, InstrumentId):
            raise ValueError(f"instrument 必须是 InstrumentId：{instrument!r}")
        if instrument not in group.instruments:
            raise ValueError(
                f"{instrument.value} 不属于 {group.value}"
            )
        remaining: tuple[InstrumentId, ...] = _remaining_round_instruments(
            group, used_instruments
        )
        if instrument not in remaining:
            raise ValueError(f"{instrument.value} 已使用，当前剩余列表无该行")
        index: int = remaining.index(instrument)
        if index >= len(_ROUND_INSTRUMENT_ROWS):
            raise ValueError(f"{group.value} 没有第 {index + 1} 行的布局")
        point: DesignPoint = _ROUND_INSTRUMENT_ROWS[index]
        self._validate_point(point)
        return point

    def round_instrument_requires_scroll(
        self,
        group: InstrumentGroup,
        instrument: InstrumentId,
        *,
        used_instruments: Iterable[InstrumentId] = (),
    ) -> bool:
        """使用该仪器前是否必须先点击局内仪器列表的滚动条底部箭头。"""
        if not isinstance(group, InstrumentGroup):
            raise ValueError(f"group 必须是 InstrumentGroup：{group!r}")
        if not isinstance(instrument, InstrumentId):
            raise ValueError(f"instrument 必须是 InstrumentId：{instrument!r}")
        if instrument not in group.instruments:
            raise ValueError(f"{instrument.value} 不属于 {group.value}")
        remaining: tuple[InstrumentId, ...] = _remaining_round_instruments(
            group, used_instruments
        )
        if instrument not in remaining:
            raise ValueError(f"{instrument.value} 已使用，当前剩余列表无该行")
        return remaining.index(instrument) >= _ROUND_INSTRUMENT_TOP_ROWS

    def round_instrument_uses_scrollbar(
        self,
        group: InstrumentGroup,
        *,
        used_instruments: Iterable[InstrumentId] = (),
    ) -> bool:
        """当前剩余仪器是否超过 5 行，需要/可以操作滚动条。

        初始 3/5 件组没有滚动条；6 件组初始有滚动条，用过仪器后剩余 5 行即按
        无滚动条处理。此时不能点滚动条列：点在列表空白处会被游戏当成点弹层外面
        而直接关闭仪器窗口。
        """
        if not isinstance(group, InstrumentGroup):
            raise ValueError(f"group 必须是 InstrumentGroup：{group!r}")
        return (
            len(_remaining_round_instruments(group, used_instruments))
            > _ROUND_INSTRUMENT_TOP_ROWS
        )

    def _validate_point(self, point: DesignPoint) -> None:
        if not isinstance(point, DesignPoint):
            raise ValueError(f"布局点必须是 DesignPoint：{point!r}")
        if not 0 <= point.x < self.client_size.width:
            raise ValueError(
                f"布局点 x 越界：{point.x} 不在 0..{self.client_size.width - 1}"
            )
        if not 0 <= point.y < self.client_size.height:
            raise ValueError(
                f"布局点 y 越界：{point.y} 不在 0..{self.client_size.height - 1}"
            )


DEFAULT_CALIBRATION: CalibrationProfile = CalibrationProfile(
    version=CALIBRATION_VERSION,
    client_size=DESIGN_SIZE,
    max_bid_digits=MAX_BID_DIGITS,
)


def round_instrument_group_scroll(group: InstrumentGroup) -> tuple[DesignPoint, int] | None:
    """兼容旧接口：在已滚到底后，高级泛用还要向上滚 5 格；其余返回 None。

    新代码请使用 :func:`instrument_group_navigation`，它同时覆盖初级泛用
    （需要先滚到顶）与超级估值组（到底后第 3 张卡）。
    """
    if not isinstance(group, InstrumentGroup):
        raise ValueError(f"group 必须是 InstrumentGroup：{group!r}")
    if group is InstrumentGroup.GENERAL_ADVANCED:
        return (_GROUP_SCROLL_POINT, _GROUP_SCROLL_GENERAL_UP_NOTCHES)
    return None


def instrument_group_navigation(group: InstrumentGroup) -> InstrumentGroupNavigation:
    """返回从任意列表位置定位到目标仪器组的滚动序列与点击点。

    - 初级泛用：直接滚到顶，点第一张卡；
    - 高级泛用：滚到底后向上 5 格，让该卡完整出现在顶部；
    - 高级品鉴/超级品鉴/超级估值/至尊：滚到底后分别点第 1/2/3/4 张卡。
    """
    if not isinstance(group, InstrumentGroup):
        raise ValueError(f"group 必须是 InstrumentGroup：{group!r}")
    row_point: DesignPoint = _GROUP_ROW_POINTS[group]
    if group is InstrumentGroup.GENERAL_BASIC:
        scrolls: tuple[tuple[DesignPoint, int], ...] = (
            (_GROUP_SCROLL_POINT, _GROUP_SCROLL_UP_NOTCHES),
        )
    elif group is InstrumentGroup.GENERAL_ADVANCED:
        scrolls = (
            (_GROUP_SCROLL_POINT, _GROUP_SCROLL_DOWN_NOTCHES),
            (_GROUP_SCROLL_POINT, _GROUP_SCROLL_GENERAL_UP_NOTCHES),
        )
    else:
        scrolls = ((_GROUP_SCROLL_POINT, _GROUP_SCROLL_DOWN_NOTCHES),)
    return InstrumentGroupNavigation(scrolls=scrolls, row_point=row_point)


def group_scroll_plan() -> tuple[DesignPoint, int, DesignPoint]:
    """返回 ``(滚动点, 向下滚动格数, 底部组的行点击点)`` 所需常量。"""
    return (_GROUP_SCROLL_POINT, _GROUP_SCROLL_DOWN_NOTCHES, _GROUP_ROW_POINTS[InstrumentGroup.SUPREME])


def city_life_scroll_plan() -> tuple[DesignPoint, int, DesignPoint]:
    """返回 ``(滚动点, 向下滚动格数, 即刻落槌卡片点击点)``。"""
    return (
        _CITY_LIFE_SCROLL_POINT,
        _CITY_LIFE_SCROLL_DOWN_NOTCHES,
        _TARGET_POINTS[UiTarget.CITY_LIFE_IMMEDIATE_FALL_CARD],
    )


def map_key_vk() -> int:
    """打开地图的虚拟键码（M）。"""
    return _MAP_KEY_VK
