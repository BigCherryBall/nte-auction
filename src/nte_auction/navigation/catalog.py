"""当前游戏版本的静态界面网络配置。

所有节点、锚点、跳转边和元动作封装列表均为导入时构建的不可变静态数据，运行期
不修改。页面图只描述界面身份与转换规范，不保存任何业务数据。

动作口径：
- 界面跳转动作只由 ``ClickAction`` / ``KeyAction`` / ``ScrollAction`` 三种手部
  元动作及 ``PauseAction`` 停顿组成；不引用任何多步骤处理函数。
- 带动作的跳转边要求动作列表执行完后才识别目标界面；动作列表执行过程中不做
  页面检测。复杂业务操作（提交出价、仪器选择等）由中枢业务流程直接调用手部
  功能，不作为静态界面跳转动作。
- 尚不能完全确定的跳转不强行猜动作：``action=None`` 并在 ``review_note`` 中写
  统一前缀 ``【待人工核对】``，后续人工补写。

标定范围（阶段 1）：
- 大世界、地图、都市闲趣、拍卖主页、主页主要弹层、回合 1~6 及回合主要弹层、
  结算、举报、退出确认；
- 未标定局部区域的页面先提供全图 OCR 兜底锚点，待阶段 2 再逐页补齐局部锚点。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from nte_auction.agent.layout import (
    DEFAULT_CALIBRATION,
    DesignPoint,
    UiTarget,
    Venue,
    city_life_scroll_plan,
    map_key_vk,
)
from nte_auction.perception.ocr import OcrRegion
from nte_auction.perception.quick_probe import (
    BID_CONFIRM_MARKER_QUICK_REGION,
    HOME_GROUP_PLACEHOLDER_QUICK_REGION,
    HOME_GROUP_QUICK_REGION,
    HOME_START_QUICK_REGION,
    PANEL_ACTION_QUICK_REGION,
    PANEL_TITLE_QUICK_REGION,
    ROUND_HEADER_QUICK_REGION,
    SETTLEMENT_TITLE_QUICK_REGION,
)

from .model import (
    ActionSpec,
    ClickAction,
    FullCondition,
    KeyAction,
    LocalCondition,
    PageActionId,
    PageAnchor,
    PageGraph,
    PageId,
    PageSpec,
    PauseAction,
    PrimitiveAction,
    RecoveryPolicy,
    ScrollAction,
    TextMatcher,
    TextMatchMode,
    TransitionSpec,
)

DEFAULT_TRANSITION_TIMEOUT_SECONDS: float = 90.0
"""普通跳转边的默认超时（与现有观察超时口径一致）。"""

_ROUNDS: tuple[tuple[int, str, PageId, PageId, PageId], ...] = (
    (1, "一", PageId.AUCTION_ROUND_1, PageId.ROUND_1_BID_ENTRY, PageId.ROUND_1_INSTRUMENT_LIST),
    (2, "二", PageId.AUCTION_ROUND_2, PageId.ROUND_2_BID_ENTRY, PageId.ROUND_2_INSTRUMENT_LIST),
    (3, "三", PageId.AUCTION_ROUND_3, PageId.ROUND_3_BID_ENTRY, PageId.ROUND_3_INSTRUMENT_LIST),
    (4, "四", PageId.AUCTION_ROUND_4, PageId.ROUND_4_BID_ENTRY, PageId.ROUND_4_INSTRUMENT_LIST),
    (5, "五", PageId.AUCTION_ROUND_5, PageId.ROUND_5_BID_ENTRY, PageId.ROUND_5_INSTRUMENT_LIST),
    (6, "六", PageId.AUCTION_ROUND_6, PageId.ROUND_6_BID_ENTRY, PageId.ROUND_6_INSTRUMENT_LIST),
)

_ALL_ROUND_PAGE_IDS: tuple[PageId, ...] = tuple(item[2] for item in _ROUNDS)

# 以下是缺失局部锚点的快速区域（基于 1920×1080 实机截图标定，待现场复核）。
# 仅在对应页面稳定出现的固定文案/键位，不用动态资产、价格或玩家名做锚点。
_WORLD_ESC_QUICK_REGION: OcrRegion = OcrRegion(1830, 70, 1890, 110)
_WORLD_ENTER_QUICK_REGION: OcrRegion = OcrRegion(65, 990, 135, 1030)
_MAP_CITY_LIFE_ENTRY_QUICK_REGION: OcrRegion = OcrRegion(45, 985, 200, 1040)
_MAP_COMMISSION_ENTRY_QUICK_REGION: OcrRegion = OcrRegion(1735, 985, 1890, 1040)
_CITY_LIFE_TITLE_QUICK_REGION: OcrRegion = OcrRegion(400, 120, 660, 210)
_VENUE_SELECT_PROMPT_QUICK_REGION: OcrRegion = OcrRegion(830, 880, 1100, 950)
_START_CONFIRM_PROMPT_QUICK_REGION: OcrRegion = OcrRegion(640, 490, 1280, 590)
_REFILL_CONFIRM_PROMPT_QUICK_REGION: OcrRegion = OcrRegion(690, 495, 1230, 590)
_PURCHASE_CONFIRM_PROMPT_QUICK_REGION: OcrRegion = OcrRegion(500, 490, 1420, 600)
_ROUND_INSTRUMENT_LIST_TITLE_QUICK_REGION: OcrRegion = OcrRegion(60, 125, 240, 195)
_REPORT_TITLE_QUICK_REGION: OcrRegion = OcrRegion(90, 25, 280, 95)
_EXIT_CONFIRM_PROMPT_QUICK_REGION: OcrRegion = OcrRegion(430, 475, 1480, 560)


def _contains(pattern: str) -> TextMatcher:
    return TextMatcher(TextMatchMode.CONTAINS, pattern)


def _regex(pattern: str) -> TextMatcher:
    return TextMatcher(TextMatchMode.REGEX, pattern)


def _suffix(pattern: str) -> TextMatcher:
    return TextMatcher(TextMatchMode.SUFFIX, pattern)


def _local(
    condition_id: str, region: OcrRegion, matcher: TextMatcher
) -> LocalCondition:
    return LocalCondition(condition_id=condition_id, region=region, matcher=matcher)


def _full(condition_id: str, matcher: TextMatcher) -> FullCondition:
    return FullCondition(condition_id=condition_id, matcher=matcher)


def _click(point: DesignPoint) -> ClickAction:
    return ClickAction(point=point)


def _key(virtual_key: int) -> KeyAction:
    return KeyAction(virtual_key=virtual_key)


def _scroll(point: DesignPoint, notches: int) -> ScrollAction:
    return ScrollAction(point=point, notches=notches)


def _pause(seconds: float) -> PauseAction:
    return PauseAction(seconds=seconds)


def _target_point(target: UiTarget) -> DesignPoint:
    return DEFAULT_CALIBRATION.target(target)


def _action(
    action_id: PageActionId,
    description: str,
    steps: tuple[PrimitiveAction, ...],
) -> ActionSpec:
    return ActionSpec(action_id=action_id, description=description, steps=steps)


def _transition(
    transition_id: str,
    targets: tuple[PageId, ...],
    description: str,
    *,
    action: ActionSpec | None = None,
    timeout_seconds: float = DEFAULT_TRANSITION_TIMEOUT_SECONDS,
    review_note: str = "",
) -> TransitionSpec:
    return TransitionSpec(
        transition_id=transition_id,
        targets=targets,
        description=description,
        action=action,
        timeout_seconds=timeout_seconds,
        on_timeout=RecoveryPolicy.FULL_OCR_RECOVERY,
        review_note=review_note,
    )


def _round_matcher(round_no: int, chinese: str) -> TextMatcher:
    return _regex(f"竞拍第(?:{round_no}|{chinese})回合")


def _city_life_open_home_steps() -> tuple[PrimitiveAction, ...]:
    scroll_point: DesignPoint
    notches: int
    card_point: DesignPoint
    scroll_point, notches, card_point = city_life_scroll_plan()
    return (
        _scroll(scroll_point, notches),
        _pause(0.8),
        _click(card_point),
    )


# ---------------------------------------------------------------------------
# 预置界面跳转元动作（静态；不引用任何处理函数或业务 ActionKind）
# ---------------------------------------------------------------------------

_ACTION_WORLD_PRESS_MAP: ActionSpec = _action(
    PageActionId.GAME_MAIN_WORLD_PRESS_MAP,
    "按 M 键打开地图",
    (_key(map_key_vk()),),
)
_ACTION_MAP_OPEN_CITY_LIFE: ActionSpec = _action(
    PageActionId.GAME_MAIN_MAP_OPEN_CITY_LIFE,
    "点击地图左下角「都市闲趣」",
    (_click(_target_point(UiTarget.MAP_CITY_LIFE_BUTTON)),),
)
_ACTION_CITY_LIFE_OPEN_AUCTION_HOME: ActionSpec = _action(
    PageActionId.GAME_MAIN_CITY_LIFE_OPEN_AUCTION_HOME,
    "在都市闲趣菜单滚动到底、停顿后点击「即刻落槌」卡片",
    _city_life_open_home_steps(),
)
_ACTION_HOME_SELECT_VENUE: ActionSpec = _action(
    PageActionId.HOME_SELECT_VENUE,
    "点击主页右侧「选择会场」",
    (_click(_target_point(UiTarget.HOME_SELECT_VENUE)),),
)
_ACTION_HOME_VENUE_SELECT_CLOSE: ActionSpec = _action(
    PageActionId.HOME_VENUE_SELECT_CLOSE,
    "点击会场选择界面右上角关闭 X 返回拍卖主页",
    (_click(_target_point(UiTarget.HOME_VENUE_SELECT_CLOSE)),),
)
_ACTION_HOME_CHOOSE_VENUE_SEA_SHELL: ActionSpec = _action(
    PageActionId.HOME_CHOOSE_VENUE_SEA_SHELL,
    "在会场选择界面点击「海贝场」卡片",
    (_click(DEFAULT_CALIBRATION.venue_point(Venue.SEA_SHELL)),),
)
_ACTION_HOME_CHOOSE_VENUE_CORAL: ActionSpec = _action(
    PageActionId.HOME_CHOOSE_VENUE_CORAL,
    "在会场选择界面点击「珊瑚场」卡片",
    (_click(DEFAULT_CALIBRATION.venue_point(Venue.CORAL)),),
)
_ACTION_HOME_CHOOSE_VENUE_PEARL: ActionSpec = _action(
    PageActionId.HOME_CHOOSE_VENUE_PEARL,
    "在会场选择界面点击「真珠场」卡片",
    (_click(DEFAULT_CALIBRATION.venue_point(Venue.PEARL)),),
)
_ACTION_HOME_OPEN_INSTRUMENT_PANEL: ActionSpec = _action(
    PageActionId.HOME_OPEN_INSTRUMENT_PANEL,
    "点击主页仪器组卡片打开仪器组合弹层",
    (_click(_target_point(UiTarget.HOME_INSTRUMENT_CARD)),),
)
_ACTION_HOME_CLOSE_INSTRUMENT_PANEL: ActionSpec = _action(
    PageActionId.HOME_CLOSE_INSTRUMENT_PANEL,
    "点击仪器组弹层右上角关闭按钮返回主页",
    (_click(_target_point(UiTarget.HOME_INSTRUMENT_PANEL_CLOSE)),),
)
_ACTION_HOME_PANEL_REFILL: ActionSpec = _action(
    PageActionId.HOME_PANEL_REFILL,
    "点击仪器组弹层底部「一键补全」打开补全确认框（按钮文案为补全时）",
    (_click(_target_point(UiTarget.INSTRUMENT_GROUP_ACTION)),),
)
_ACTION_HOME_PANEL_USE_GROUP: ActionSpec = _action(
    PageActionId.HOME_PANEL_USE_GROUP,
    "点击仪器组弹层底部「使用」装备目标组并返回主页（动态目标组/预览由流程提供）",
    (_click(_target_point(UiTarget.INSTRUMENT_GROUP_ACTION)),),
)
_ACTION_HOME_PANEL_PURCHASE_GROUP: ActionSpec = _action(
    PageActionId.HOME_PANEL_PURCHASE_GROUP,
    "点击仪器组弹层底部「购买并使用」打开购买确认框（动态目标组/预览由流程提供）",
    (_click(_target_point(UiTarget.INSTRUMENT_GROUP_ACTION)),),
)
_ACTION_HOME_REFILL_CONFIRM: ActionSpec = _action(
    PageActionId.HOME_REFILL_CONFIRM,
    "点击补全确认框「确认」，等待返回拍卖主页",
    (_click(_target_point(UiTarget.DIALOG_CONFIRM)),),
)
_ACTION_HOME_PURCHASE_CONFIRM: ActionSpec = _action(
    PageActionId.HOME_PURCHASE_CONFIRM,
    "点击购买确认框「确认」，等待返回拍卖主页",
    (_click(_target_point(UiTarget.DIALOG_CONFIRM)),),
)
_ACTION_HOME_DIALOG_CANCEL: ActionSpec = _action(
    PageActionId.HOME_DIALOG_CANCEL,
    "点击确认框「取消」",
    (_click(_target_point(UiTarget.DIALOG_CANCEL)),),
)
_ACTION_HOME_START_MATCH: ActionSpec = _action(
    PageActionId.HOME_START_MATCH,
    "点击主页「开始匹配」打开入场费确认框",
    (_click(_target_point(UiTarget.HOME_START_MATCH)),),
)
_ACTION_HOME_START_CONFIRM: ActionSpec = _action(
    PageActionId.HOME_START_CONFIRM,
    "点击入场费确认框「确认」，等待加载进入第 1 回合",
    (_click(_target_point(UiTarget.DIALOG_CONFIRM)),),
)
_ACTION_HOME_CLOSE: ActionSpec = _action(
    PageActionId.HOME_CLOSE,
    "点击主页右上角关闭按钮返回大世界",
    (_click(_target_point(UiTarget.HOME_CLOSE)),),
)
_ACTION_ROUND_OPEN_BID_ENTRY: ActionSpec = _action(
    PageActionId.ROUND_OPEN_BID_ENTRY,
    "点击回合页「出价」打开出价输入层；清空/输入金额由中枢业务流程另行调用手部功能",
    (_click(_target_point(UiTarget.ROUND_BID_BUTTON)),),
)
_ACTION_ROUND_CLOSE_BID_ENTRY: ActionSpec = _action(
    PageActionId.ROUND_CLOSE_BID_ENTRY,
    "点击出价输入层右上角关闭按钮返回当前回合",
    (_click(_target_point(UiTarget.BID_CLOSE_BUTTON)),),
)
_ACTION_ROUND_OPEN_INSTRUMENT_LIST: ActionSpec = _action(
    PageActionId.ROUND_OPEN_INSTRUMENT_LIST,
    "点击回合页底部「仪器」打开局内仪器列表",
    (_click(_target_point(UiTarget.ROUND_INSTRUMENT_BUTTON)),),
)
_ACTION_ROUND_CLOSE_INSTRUMENT_LIST: ActionSpec = _action(
    PageActionId.ROUND_CLOSE_INSTRUMENT_LIST,
    "点击局内仪器列表右上角关闭 X 返回当前回合",
    (_click(_target_point(UiTarget.ROUND_INSTRUMENT_LIST_CLOSE)),),
)
_ACTION_ROUND_OPEN_REPORT: ActionSpec = _action(
    PageActionId.ROUND_OPEN_REPORT,
    "点击回合页「举报」打开玩家列表",
    (_click(_target_point(UiTarget.ROUND_REPORT_BUTTON)),),
)
_ACTION_ROUND_CLOSE_REPORT: ActionSpec = _action(
    PageActionId.ROUND_CLOSE_REPORT,
    "点击玩家列表右上角关闭按钮返回当前回合",
    (_click(_target_point(UiTarget.REPORT_CLOSE_BUTTON)),),
)
_ACTION_ROUND_OPEN_EXIT_CONFIRM: ActionSpec = _action(
    PageActionId.ROUND_OPEN_EXIT_CONFIRM,
    "点击回合页左上角退出图标打开退出确认框",
    (_click(_target_point(UiTarget.ROUND_EXIT_BUTTON)),),
)
_ACTION_ROUND_CONFIRM_EXIT: ActionSpec = _action(
    PageActionId.ROUND_CONFIRM_EXIT,
    "点击退出确认框「确认」，等待退出对局",
    (_click(_target_point(UiTarget.DIALOG_CONFIRM)),),
)
_ACTION_ROUND_CANCEL_EXIT: ActionSpec = _action(
    PageActionId.ROUND_CANCEL_EXIT,
    "点击退出确认框「取消」返回当前回合",
    (_click(_target_point(UiTarget.DIALOG_CANCEL)),),
)
_ACTION_SETTLEMENT_LEAVE: ActionSpec = _action(
    PageActionId.SETTLEMENT_LEAVE,
    "点击结算页「跳过动画」、停顿后点击「退出」，等待返回大世界或拍卖主页",
    (
        _click(_target_point(UiTarget.SETTLEMENT_SKIP_BUTTON)),
        _pause(1.2),
        _click(_target_point(UiTarget.SETTLEMENT_EXIT_BUTTON)),
    ),
)


# ---------------------------------------------------------------------------
# 页面锚点与界面对象
# ---------------------------------------------------------------------------

_HOME_PANEL_LOCAL_EXCLUSION: LocalCondition = _local(
    "not_instrument_panel_title",
    PANEL_TITLE_QUICK_REGION,
    _contains("仪器组合"),
)
_HOME_OVERLAY_EXCLUDES: tuple[str, ...] = (
    "请选择一个拍卖场",
    "内含下列仪器",
    "匹配成功后将扣除入场费",
    "是否消耗",
    "购买并使用",
)
_HOME_START_LOCAL: LocalCondition = _local(
    "home_start_match", HOME_START_QUICK_REGION, _contains("开始匹配")
)
_HOME_GROUP_LOCAL: LocalCondition = _local(
    "home_group_label", HOME_GROUP_QUICK_REGION, _suffix("仪器组")
)
_HOME_PLACEHOLDER_LOCAL: LocalCondition = _local(
    "home_group_placeholder",
    HOME_GROUP_PLACEHOLDER_QUICK_REGION,
    _contains("请选择仪器"),
)
_HOME_PANEL_TITLE_LOCAL: LocalCondition = _local(
    "instrument_panel_title", PANEL_TITLE_QUICK_REGION, _contains("仪器组合")
)
_HOME_PANEL_ACTION_LOCAL: LocalCondition = _local(
    "instrument_panel_action",
    PANEL_ACTION_QUICK_REGION,
    _regex("补全|使用|购买"),
)


def _game_main_world_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="game_main_world_hud",
        local_conditions=(
            _local("world_esc_hint", _WORLD_ESC_QUICK_REGION, _contains("ESC")),
            _local("world_enter_hint", _WORLD_ENTER_QUICK_REGION, _contains("Enter")),
        ),
        full_conditions=(
            _full("world_esc_hint_full", _contains("ESC")),
            _full("world_enter_hint_full", _contains("Enter")),
        ),
    )
    return PageSpec(
        page_id=PageId.GAME_MAIN_WORLD,
        description="大世界主画面",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "game_main_world_to_map",
                (PageId.GAME_MAIN_MAP,),
                "按 M 键打开地图",
                action=_ACTION_WORLD_PRESS_MAP,
            ),
        ),
        is_safe_page=True,
    )


def _game_main_map_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="game_main_map_nav",
        local_conditions=(
            _local(
                "map_city_life_entry",
                _MAP_CITY_LIFE_ENTRY_QUICK_REGION,
                _contains("都市闲趣"),
            ),
            _local(
                "map_commission_entry",
                _MAP_COMMISSION_ENTRY_QUICK_REGION,
                _contains("异象委托"),
            ),
        ),
        full_conditions=(
            _full("map_city_life_entry_full", _contains("都市闲趣")),
            _full("map_commission_entry_full", _contains("异象委托")),
        ),
    )
    return PageSpec(
        page_id=PageId.GAME_MAIN_MAP,
        description="大世界打开地图后的地图界面",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "game_main_map_to_city_life",
                (PageId.GAME_MAIN_CITY_LIFE,),
                "点击地图左下角「都市闲趣」打开都市闲趣菜单",
                action=_ACTION_MAP_OPEN_CITY_LIFE,
            ),
        ),
        is_safe_page=True,
    )


def _game_main_city_life_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="game_main_city_life_menu",
        local_conditions=(
            _local("city_life_title", _CITY_LIFE_TITLE_QUICK_REGION, _contains("都市闲趣")),
        ),
        full_conditions=(
            _full("city_life_title_full", _contains("都市闲趣")),
            _full("city_life_reward_full", _contains("大亨计划激励金")),
        ),
    )
    return PageSpec(
        page_id=PageId.GAME_MAIN_CITY_LIFE,
        description="都市闲趣菜单界面",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "game_main_city_life_to_auction_home",
                (PageId.AUCTION_HOME,),
                "滚动寻找并点击「即刻落槌」卡片进入拍卖主页",
                action=_ACTION_CITY_LIFE_OPEN_AUCTION_HOME,
            ),
        ),
        is_safe_page=True,
    )


def _auction_home_page() -> PageSpec:
    equipped_anchor: PageAnchor = PageAnchor(
        anchor_id="home_equipped",
        local_conditions=(_HOME_START_LOCAL, _HOME_GROUP_LOCAL),
        local_exclusions=(_HOME_PANEL_LOCAL_EXCLUSION,),
        full_conditions=(
            _full("home_start_match_full", _contains("开始匹配")),
        ),
        exclude_texts=_HOME_OVERLAY_EXCLUDES,
        priority=20,
    )
    no_group_anchor: PageAnchor = PageAnchor(
        anchor_id="home_placeholder",
        local_conditions=(_HOME_START_LOCAL, _HOME_PLACEHOLDER_LOCAL),
        local_exclusions=(_HOME_PANEL_LOCAL_EXCLUSION,),
        exclude_texts=_HOME_OVERLAY_EXCLUDES,
        priority=10,
    )
    return PageSpec(
        page_id=PageId.AUCTION_HOME,
        description="拍卖主界面正常态（已装备仪器组或未装备占位）",
        anchors=(equipped_anchor, no_group_anchor),
        next_pages=(
            _transition(
                "home_to_venue_select",
                (PageId.HOME_VENUE_SELECT,),
                "点击「选择会场」进入会场选择界面",
                action=_ACTION_HOME_SELECT_VENUE,
            ),
            _transition(
                "home_to_instrument_panel",
                (PageId.HOME_INSTRUMENT_PANEL,),
                "点击仪器组区域打开仪器组合弹层",
                action=_ACTION_HOME_OPEN_INSTRUMENT_PANEL,
            ),
            _transition(
                "home_to_start_confirm",
                (PageId.HOME_START_CONFIRM,),
                "点击「开始匹配」打开入场费确认框",
                action=_ACTION_HOME_START_MATCH,
            ),
            _transition(
                "home_to_game_main_world",
                (PageId.GAME_MAIN_WORLD,),
                "点击主页右上角关闭按钮返回大世界",
                action=_ACTION_HOME_CLOSE,
            ),
        ),
        is_safe_page=True,
    )


def _home_venue_select_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="venue_select_full",
        local_conditions=(
            _local(
                "venue_select_prompt_local",
                _VENUE_SELECT_PROMPT_QUICK_REGION,
                _contains("请选择一个拍卖场"),
            ),
        ),
        full_conditions=(
            _full("venue_select_prompt", _contains("请选择一个拍卖场")),
        ),
    )
    transitions: tuple[TransitionSpec, ...] = (
        _transition(
            "venue_select_to_home_sea_shell",
            (PageId.AUCTION_HOME,),
            "在会场选择界面点击「海贝场」返回拍卖主页",
            action=_ACTION_HOME_CHOOSE_VENUE_SEA_SHELL,
        ),
        _transition(
            "venue_select_to_home_coral",
            (PageId.AUCTION_HOME,),
            "在会场选择界面点击「珊瑚场」返回拍卖主页",
            action=_ACTION_HOME_CHOOSE_VENUE_CORAL,
        ),
        _transition(
            "venue_select_to_home_pearl",
            (PageId.AUCTION_HOME,),
            "在会场选择界面点击「真珠场」返回拍卖主页",
            action=_ACTION_HOME_CHOOSE_VENUE_PEARL,
        ),
        _transition(
            "venue_select_close_to_home",
            (PageId.AUCTION_HOME,),
            "点击会场选择界面右上角关闭 X 返回拍卖主页",
            action=_ACTION_HOME_VENUE_SELECT_CLOSE,
        ),
    )
    return PageSpec(
        page_id=PageId.HOME_VENUE_SELECT,
        description="拍卖主页的会场选择界面",
        anchors=(anchor,),
        next_pages=transitions,
        layer=30,
    )


def _home_instrument_panel_page() -> PageSpec:
    header_anchor: PageAnchor = PageAnchor(
        anchor_id="instrument_panel_local",
        local_conditions=(_HOME_PANEL_TITLE_LOCAL, _HOME_PANEL_ACTION_LOCAL),
        full_conditions=(_full("instrument_panel_header", _contains("内含下列仪器")),),
        priority=20,
    )
    used_anchor: PageAnchor = PageAnchor(
        anchor_id="instrument_panel_used_full",
        full_conditions=(
            _full("instrument_panel_title", _contains("仪器组合")),
            _full("instrument_panel_state", _regex("已使用|剩余")),
        ),
        priority=10,
    )
    return PageSpec(
        page_id=PageId.HOME_INSTRUMENT_PANEL,
        description="拍卖主页的仪器组合弹层（含组列表/预览与底部动作按钮）",
        anchors=(header_anchor, used_anchor),
        next_pages=(
            _transition(
                "instrument_panel_to_home_close",
                (PageId.AUCTION_HOME,),
                "关闭仪器组弹层返回拍卖主页",
                action=_ACTION_HOME_CLOSE_INSTRUMENT_PANEL,
            ),
            _transition(
                "instrument_panel_to_refill_confirm",
                (PageId.HOME_REFILL_CONFIRM,),
                "底部为「一键补全」时点击打开补全确认框",
                action=_ACTION_HOME_PANEL_REFILL,
            ),
            _transition(
                "instrument_panel_to_home_use_group",
                (PageId.AUCTION_HOME,),
                "预览确认目标组后点击「使用」装备并返回主页",
                action=_ACTION_HOME_PANEL_USE_GROUP,
            ),
            _transition(
                "instrument_panel_to_purchase_confirm",
                (PageId.HOME_PURCHASE_CONFIRM,),
                "预览确认目标组后点击「购买并使用」打开购买确认框",
                action=_ACTION_HOME_PANEL_PURCHASE_GROUP,
            ),
        ),
        layer=10,
    )


def _home_refill_confirm_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="refill_confirm_dialog",
        local_conditions=(
            _local(
                "refill_confirm_prompt_local",
                _REFILL_CONFIRM_PROMPT_QUICK_REGION,
                _regex("是否消耗.*一键补全"),
            ),
        ),
        full_conditions=(
            _full("refill_confirm_prompt", _regex("是否消耗.*一键补全")),
        ),
    )
    return PageSpec(
        page_id=PageId.HOME_REFILL_CONFIRM,
        description="一键补全确认弹窗",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "refill_confirm_to_home",
                (PageId.AUCTION_HOME,),
                "确认一键补全并等待返回拍卖主页",
                action=_ACTION_HOME_REFILL_CONFIRM,
            ),
            _transition(
                "refill_confirm_to_panel_cancel",
                (PageId.HOME_INSTRUMENT_PANEL,),
                "取消一键补全返回仪器组弹层",
                action=_ACTION_HOME_DIALOG_CANCEL,
            ),
        ),
        layer=30,
    )


def _home_purchase_confirm_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="purchase_confirm_dialog",
        local_conditions=(
            _local(
                "purchase_confirm_prompt_local",
                _PURCHASE_CONFIRM_PROMPT_QUICK_REGION,
                _regex("是否确认购买此仪器组合|费用无法退回"),
            ),
        ),
        full_conditions=(
            _full(
                "purchase_confirm_prompt",
                _regex("是否确认购买此仪器组合|费用无法退回"),
            ),
        ),
    )
    return PageSpec(
        page_id=PageId.HOME_PURCHASE_CONFIRM,
        description="仪器组购买并使用确认弹窗",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "purchase_confirm_to_home",
                (PageId.AUCTION_HOME,),
                "确认购买并使用并等待返回拍卖主页",
                action=_ACTION_HOME_PURCHASE_CONFIRM,
            ),
            _transition(
                "purchase_confirm_to_panel_cancel",
                (PageId.HOME_INSTRUMENT_PANEL,),
                "取消购买返回仪器组弹层",
                action=_ACTION_HOME_DIALOG_CANCEL,
            ),
        ),
        layer=30,
    )


def _home_start_confirm_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="start_confirm_full",
        local_conditions=(
            _local(
                "start_confirm_prompt_local",
                _START_CONFIRM_PROMPT_QUICK_REGION,
                _regex("匹配成功后将扣除入场费|入场费.*是否继续"),
            ),
        ),
        full_conditions=(
            _full(
                "start_confirm_prompt",
                _regex("匹配成功后将扣除入场费|入场费.*是否继续"),
            ),
        ),
    )
    return PageSpec(
        page_id=PageId.HOME_START_CONFIRM,
        description="开始匹配的入场费确认弹窗",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "start_confirm_to_round_1",
                (PageId.AUCTION_ROUND_1,),
                "确认入场费并等待加载进入第 1 回合",
                action=_ACTION_HOME_START_CONFIRM,
            ),
            _transition(
                "start_confirm_to_home_cancel",
                (PageId.AUCTION_HOME,),
                "取消开始匹配返回拍卖主页",
                action=_ACTION_HOME_DIALOG_CANCEL,
            ),
        ),
        layer=30,
    )


def _round_bid_entry_page(
    round_no: int,
    chinese: str,
    bid_entry_id: PageId,
    round_page_id: PageId,
    next_outcomes: tuple[PageId, ...],
) -> PageSpec:
    round_matcher: TextMatcher = _round_matcher(round_no, chinese)
    anchor: PageAnchor = PageAnchor(
        anchor_id=f"round_{round_no}_bid_entry",
        local_conditions=(
            _local(
                f"round_{round_no}_header",
                ROUND_HEADER_QUICK_REGION,
                round_matcher,
            ),
            _local(
                "bid_confirm_marker",
                BID_CONFIRM_MARKER_QUICK_REGION,
                _contains("确认出价"),
            ),
        ),
        full_conditions=(
            _full(f"round_{round_no}_header_full", round_matcher),
            _full("bid_confirm_full", _contains("确认出价")),
            _full("bid_amount_prompt_full", _contains("请输入你愿意出的价格")),
        ),
    )
    return PageSpec(
        page_id=bid_entry_id,
        description=f"第 {round_no} 回合的出价输入层",
        anchors=(anchor,),
        next_pages=(
            _transition(
                f"round_{round_no}_bid_entry_close",
                (round_page_id,),
                f"关闭第 {round_no} 回合出价输入层返回当前回合",
                action=_ACTION_ROUND_CLOSE_BID_ENTRY,
            ),
            _transition(
                f"round_{round_no}_bid_entry_submit",
                next_outcomes,
                f"第 {round_no} 回合提交出价后等待下一回合或结算；"
                "提交出价/金额输入/回读属于中枢业务流程直接调用手部功能，"
                "不是静态界面跳转动作",
            ),
        ),
        layer=10,
    )


def _round_instrument_list_page(
    round_no: int,
    chinese: str,
    instrument_list_id: PageId,
    round_page_id: PageId,
) -> PageSpec:
    round_matcher: TextMatcher = _round_matcher(round_no, chinese)
    anchor: PageAnchor = PageAnchor(
        anchor_id=f"round_{round_no}_instrument_list",
        local_conditions=(
            _local(
                f"round_{round_no}_instrument_list_header",
                ROUND_HEADER_QUICK_REGION,
                round_matcher,
            ),
            _local(
                "instrument_list_title",
                _ROUND_INSTRUMENT_LIST_TITLE_QUICK_REGION,
                _contains("仪器列表"),
            ),
        ),
        full_conditions=(
            _full(f"round_{round_no}_header_full", round_matcher),
            _full("instrument_list_title", _contains("仪器列表")),
        ),
    )
    return PageSpec(
        page_id=instrument_list_id,
        description=f"第 {round_no} 回合的局内仪器列表弹层",
        anchors=(anchor,),
        next_pages=(
            _transition(
                f"round_{round_no}_instrument_list_to_round",
                (round_page_id,),
                f"第 {round_no} 回合点击局内仪器列表右上角关闭 X 返回当前回合",
                action=_ACTION_ROUND_CLOSE_INSTRUMENT_LIST,
            ),
            _transition(
                f"round_{round_no}_instrument_list_use_result",
                (round_page_id,),
                f"第 {round_no} 回合点击「使用」后仪器列表自动关闭，"
                "等待返回当前回合；点击仪器行/使用按钮属于业务流程，"
                "不是静态界面跳转动作",
            ),
        ),
        layer=10,
    )


def _round_page(
    round_no: int,
    chinese: str,
    round_page_id: PageId,
    bid_entry_id: PageId,
    instrument_list_id: PageId,
) -> PageSpec:
    round_matcher: TextMatcher = _round_matcher(round_no, chinese)
    anchor: PageAnchor = PageAnchor(
        anchor_id=f"round_{round_no}_quick",
        local_conditions=(
            _local(
                f"round_{round_no}_header",
                ROUND_HEADER_QUICK_REGION,
                round_matcher,
            ),
        ),
        full_conditions=(
            _full(f"round_{round_no}_header_full", round_matcher),
        ),
    )
    next_pages: list[TransitionSpec] = [
        _transition(
            f"round_{round_no}_to_bid_entry",
            (bid_entry_id,),
            f"第 {round_no} 回合点击「出价」打开输入层",
            action=_ACTION_ROUND_OPEN_BID_ENTRY,
        ),
        _transition(
            f"round_{round_no}_to_instrument_list",
            (instrument_list_id,),
            f"第 {round_no} 回合点击「仪器」打开仪器列表",
            action=_ACTION_ROUND_OPEN_INSTRUMENT_LIST,
        ),
        _transition(
            f"round_{round_no}_to_report",
            (PageId.REPORT,),
            f"第 {round_no} 回合打开玩家列表",
            action=_ACTION_ROUND_OPEN_REPORT,
        ),
        _transition(
            f"round_{round_no}_to_exit_confirm",
            (PageId.EXIT_CONFIRM,),
            f"第 {round_no} 回合打开退出确认框",
            action=_ACTION_ROUND_OPEN_EXIT_CONFIRM,
        ),
        _transition(
            f"round_{round_no}_wait_settlement",
            (PageId.AUCTION_SETTLEMENT,),
            f"第 {round_no} 回合结束后无动作等待进入结算",
        ),
    ]
    if round_no < 6:
        next_round_id: PageId = _ROUNDS[round_no][2]
        next_pages.append(
            _transition(
                f"round_{round_no}_wait_next_round",
                (next_round_id,),
                f"第 {round_no} 回合结束且无人拿下时无动作等待进入第 {round_no + 1} 回合",
            )
        )
    return PageSpec(
        page_id=round_page_id,
        description=f"第 {round_no} 回合正常回合页面",
        anchors=(anchor,),
        next_pages=tuple(next_pages),
    )


def _report_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="report_full",
        local_conditions=(
            _local("report_title", _REPORT_TITLE_QUICK_REGION, _contains("玩家列表")),
        ),
        full_conditions=(
            _full("report_player_list", _contains("玩家列表")),
        ),
    )
    return PageSpec(
        page_id=PageId.REPORT,
        description="局内玩家列表/举报界面（关闭后返回发起举报的回合）",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "report_to_round_close",
                _ALL_ROUND_PAGE_IDS,
                "点击关闭按钮返回当前回合（具体回合由流程上下文确定）",
                action=_ACTION_ROUND_CLOSE_REPORT,
            ),
        ),
        layer=20,
    )


def _exit_confirm_page() -> PageSpec:
    anchor: PageAnchor = PageAnchor(
        anchor_id="exit_confirm_full",
        local_conditions=(
            _local(
                "exit_confirm_prompt_local",
                _EXIT_CONFIRM_PROMPT_QUICK_REGION,
                _regex("确认退出|是否退出当前竞拍|退出将视为放弃竞拍"),
            ),
        ),
        full_conditions=(
            _full(
                "exit_confirm_prompt",
                _regex("确认退出|是否退出当前竞拍|退出将视为放弃竞拍"),
            ),
        ),
    )
    return PageSpec(
        page_id=PageId.EXIT_CONFIRM,
        description="局内退出确认弹窗（取消返回当前回合，确认退出到安全页面）",
        anchors=(anchor,),
        next_pages=(
            _transition(
                "exit_confirm_to_round_cancel",
                _ALL_ROUND_PAGE_IDS,
                "点击取消返回当前回合（具体回合由流程上下文确定）",
                action=_ACTION_ROUND_CANCEL_EXIT,
            ),
            _transition(
                "exit_confirm_to_safe_confirm",
                (PageId.GAME_MAIN_WORLD, PageId.AUCTION_HOME),
                "点击确认退出，等待回到大世界或拍卖主页",
                action=_ACTION_ROUND_CONFIRM_EXIT,
            ),
        ),
        layer=20,
    )


def _settlement_page() -> PageSpec:
    anchors: tuple[PageAnchor, ...] = (
        PageAnchor(
            anchor_id="settlement_quick_title",
            local_conditions=(
                _local(
                    "settlement_title",
                    SETTLEMENT_TITLE_QUICK_REGION,
                    _contains("竞拍结束"),
                ),
            ),
            full_conditions=(_full("settlement_title_full", _contains("竞拍结束")),),
            priority=20,
        ),
        PageAnchor(
            anchor_id="settlement_full_amounts",
            full_conditions=(
                _full("settlement_deal", _contains("最终成交价")),
                _full("settlement_actual", _contains("实际价值")),
            ),
            priority=10,
        ),
        PageAnchor(
            anchor_id="settlement_full_performance",
            full_conditions=(_full("settlement_performance", _contains("竞拍表现")),),
            priority=10,
        ),
    )
    return PageSpec(
        page_id=PageId.AUCTION_SETTLEMENT,
        description="竞拍结束结算界面",
        anchors=anchors,
        next_pages=(
            _transition(
                "settlement_leave_to_safe",
                (PageId.GAME_MAIN_WORLD, PageId.AUCTION_HOME),
                "离开结算界面，等待回到大世界或拍卖主页",
                action=_ACTION_SETTLEMENT_LEAVE,
            ),
        ),
    )


def _build_pages() -> dict[PageId, PageSpec]:
    pages: dict[PageId, PageSpec] = {
        PageId.GAME_MAIN_WORLD: _game_main_world_page(),
        PageId.GAME_MAIN_MAP: _game_main_map_page(),
        PageId.GAME_MAIN_CITY_LIFE: _game_main_city_life_page(),
        PageId.AUCTION_HOME: _auction_home_page(),
        PageId.HOME_VENUE_SELECT: _home_venue_select_page(),
        PageId.HOME_INSTRUMENT_PANEL: _home_instrument_panel_page(),
        PageId.HOME_REFILL_CONFIRM: _home_refill_confirm_page(),
        PageId.HOME_PURCHASE_CONFIRM: _home_purchase_confirm_page(),
        PageId.HOME_START_CONFIRM: _home_start_confirm_page(),
        PageId.REPORT: _report_page(),
        PageId.EXIT_CONFIRM: _exit_confirm_page(),
        PageId.AUCTION_SETTLEMENT: _settlement_page(),
    }
    for index, (round_no, chinese, round_id, bid_entry_id, list_id) in enumerate(_ROUNDS):
        pages[round_id] = _round_page(
            round_no, chinese, round_id, bid_entry_id, list_id
        )
        if round_no < 6:
            next_outcomes: tuple[PageId, ...] = (
                _ROUNDS[index + 1][2],
                PageId.AUCTION_SETTLEMENT,
            )
        else:
            next_outcomes = (PageId.AUCTION_SETTLEMENT,)
        pages[bid_entry_id] = _round_bid_entry_page(
            round_no,
            chinese,
            bid_entry_id,
            round_id,
            next_outcomes,
        )
        pages[list_id] = _round_instrument_list_page(
            round_no, chinese, list_id, round_id
        )
    return pages


_PAGES: Mapping[PageId, PageSpec] = MappingProxyType(_build_pages())

PAGE_GRAPH: PageGraph = PageGraph(
    pages=_PAGES,
    entry_pages=(PageId.GAME_MAIN_WORLD, PageId.AUCTION_HOME),
)

__all__: list[str] = [
    "DEFAULT_TRANSITION_TIMEOUT_SECONDS",
    "PAGE_GRAPH",
]
