"""静态界面网络模型：页面节点、多条件锚点、元动作跳转边与不可变页面图。

本模块只描述“界面状态与界面转换”，不保存业务数据，不读屏，不发送输入。
界面网络在导入时构建为不可变静态数据；运行期的观察结果由 ``PageVisit`` 单独
承载，不回写页面图。

界面跳转动作只允许使用元动作封装列表（点击/按键/滚动/停顿），不允许引用
``open_auction_home`` 这类多步骤处理函数；复杂业务操作（如出价、选择仪器）
由神经中枢业务流程直接调用手部功能，不进入静态界面跳转动作。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType

from nte_auction.agent.layout import DesignPoint
from nte_auction.perception.ocr import OcrRegion
from nte_auction.perception.textutil import compact_text

REVIEW_NOTE_PREFIX: str = "【待人工核对】"
"""静态配置中尚不能完全确定的跳转统一批注前缀。"""


class PageId(Enum):
    """静态界面节点标识。

    回合 1~6 是独立页面节点；弹层/确认框也是独立页面节点，而不是基础页面的
    动态参数。大世界、地图、都市闲趣和拍卖主页是各自独立的界面节点。
    业务数据（金额、场地、仪器组、资产等）不存放在这些节点上。
    """

    GAME_MAIN_WORLD = "game_main_world"
    GAME_MAIN_MAP = "game_main_map"
    GAME_MAIN_CITY_LIFE = "game_main_city_life"
    AUCTION_HOME = "auction_home"
    HOME_VENUE_SELECT = "home_venue_select"
    HOME_INSTRUMENT_PANEL = "home_instrument_panel"
    HOME_REFILL_CONFIRM = "home_refill_confirm"
    HOME_PURCHASE_CONFIRM = "home_purchase_confirm"
    HOME_START_CONFIRM = "home_start_confirm"

    AUCTION_ROUND_1 = "auction_round_1"
    AUCTION_ROUND_2 = "auction_round_2"
    AUCTION_ROUND_3 = "auction_round_3"
    AUCTION_ROUND_4 = "auction_round_4"
    AUCTION_ROUND_5 = "auction_round_5"
    AUCTION_ROUND_6 = "auction_round_6"

    ROUND_1_BID_ENTRY = "round_1_bid_entry"
    ROUND_2_BID_ENTRY = "round_2_bid_entry"
    ROUND_3_BID_ENTRY = "round_3_bid_entry"
    ROUND_4_BID_ENTRY = "round_4_bid_entry"
    ROUND_5_BID_ENTRY = "round_5_bid_entry"
    ROUND_6_BID_ENTRY = "round_6_bid_entry"

    ROUND_1_INSTRUMENT_LIST = "round_1_instrument_list"
    ROUND_2_INSTRUMENT_LIST = "round_2_instrument_list"
    ROUND_3_INSTRUMENT_LIST = "round_3_instrument_list"
    ROUND_4_INSTRUMENT_LIST = "round_4_instrument_list"
    ROUND_5_INSTRUMENT_LIST = "round_5_instrument_list"
    ROUND_6_INSTRUMENT_LIST = "round_6_instrument_list"

    REPORT = "report"
    EXIT_CONFIRM = "exit_confirm"
    AUCTION_SETTLEMENT = "auction_settlement"


class PageActionId(Enum):
    """静态界面跳转动作标识。

    这些动作只描述界面转换意图及其元动作列表；实际执行由后续动作执行器
    把元动作交给手部/守卫/回执机制完成。
    """

    GAME_MAIN_WORLD_PRESS_MAP = "game_main_world_press_map"
    GAME_MAIN_MAP_OPEN_CITY_LIFE = "game_main_map_open_city_life"
    GAME_MAIN_CITY_LIFE_OPEN_AUCTION_HOME = "game_main_city_life_open_auction_home"

    HOME_SELECT_VENUE = "home_select_venue"
    HOME_VENUE_SELECT_CLOSE = "home_venue_select_close"
    HOME_CHOOSE_VENUE_SEA_SHELL = "home_choose_venue_sea_shell"
    HOME_CHOOSE_VENUE_CORAL = "home_choose_venue_coral"
    HOME_CHOOSE_VENUE_PEARL = "home_choose_venue_pearl"
    HOME_OPEN_INSTRUMENT_PANEL = "home_open_instrument_panel"
    HOME_CLOSE_INSTRUMENT_PANEL = "home_close_instrument_panel"
    HOME_PANEL_REFILL = "home_panel_refill"
    HOME_PANEL_USE_GROUP = "home_panel_use_group"
    HOME_PANEL_PURCHASE_GROUP = "home_panel_purchase_group"
    HOME_REFILL_CONFIRM = "home_refill_confirm"
    HOME_PURCHASE_CONFIRM = "home_purchase_confirm"
    HOME_DIALOG_CANCEL = "home_dialog_cancel"
    HOME_START_MATCH = "home_start_match"
    HOME_START_CONFIRM = "home_start_confirm"
    HOME_CLOSE = "home_close"

    ROUND_OPEN_BID_ENTRY = "round_open_bid_entry"
    ROUND_CLOSE_BID_ENTRY = "round_close_bid_entry"
    ROUND_OPEN_INSTRUMENT_LIST = "round_open_instrument_list"
    ROUND_CLOSE_INSTRUMENT_LIST = "round_close_instrument_list"
    ROUND_OPEN_REPORT = "round_open_report"
    ROUND_CLOSE_REPORT = "round_close_report"
    ROUND_OPEN_EXIT_CONFIRM = "round_open_exit_confirm"
    ROUND_CONFIRM_EXIT = "round_confirm_exit"
    ROUND_CANCEL_EXIT = "round_cancel_exit"

    SETTLEMENT_LEAVE = "settlement_leave"


class TextMatchMode(Enum):
    """区域文本匹配模式；匹配前统一做 ``compact_text`` 规范化。"""

    CONTAINS = "contains"
    EXACT = "exact"
    PREFIX = "prefix"
    SUFFIX = "suffix"
    REGEX = "regex"


@dataclass(frozen=True, slots=True)
class TextMatcher:
    """可静态检查的 OCR 文本匹配器。"""

    mode: TextMatchMode
    pattern: str

    def __post_init__(self) -> None:
        if not isinstance(self.mode, TextMatchMode):
            raise ValueError(f"TextMatcher.mode 必须是 TextMatchMode：{self.mode!r}")
        if not isinstance(self.pattern, str) or not self.pattern:
            raise ValueError("TextMatcher.pattern 必须是非空 str")
        if self.mode is TextMatchMode.REGEX:
            try:
                re.compile(self.pattern)
            except re.error as exc:
                raise ValueError(f"TextMatcher 非法正则 {self.pattern!r}：{exc}") from exc

    def matches(self, text: str) -> bool:
        compact: str = compact_text(text)
        if self.mode is TextMatchMode.REGEX:
            return re.search(self.pattern, compact) is not None
        pattern: str = compact_text(self.pattern)
        if self.mode is TextMatchMode.CONTAINS:
            return pattern in compact
        if self.mode is TextMatchMode.EXACT:
            return compact == pattern
        if self.mode is TextMatchMode.PREFIX:
            return compact.startswith(pattern)
        if self.mode is TextMatchMode.SUFFIX:
            return compact.endswith(pattern)
        raise ValueError(f"未知 TextMatchMode：{self.mode!r}")


@dataclass(frozen=True, slots=True)
class LocalCondition:
    """局部区域截图 + rec-only OCR 的判断条件。"""

    condition_id: str
    region: OcrRegion
    matcher: TextMatcher

    def __post_init__(self) -> None:
        if not isinstance(self.condition_id, str) or not self.condition_id:
            raise ValueError("LocalCondition.condition_id 必须是非空 str")
        if not isinstance(self.region, OcrRegion):
            raise ValueError("LocalCondition.region 必须是 OcrRegion")
        if not isinstance(self.matcher, TextMatcher):
            raise ValueError("LocalCondition.matcher 必须是 TextMatcher")


@dataclass(frozen=True, slots=True)
class FullCondition:
    """全图 OCR token 拼接文本上的兜底判断条件。"""

    condition_id: str
    matcher: TextMatcher

    def __post_init__(self) -> None:
        if not isinstance(self.condition_id, str) or not self.condition_id:
            raise ValueError("FullCondition.condition_id 必须是非空 str")
        if not isinstance(self.matcher, TextMatcher):
            raise ValueError("FullCondition.matcher 必须是 TextMatcher")


@dataclass(frozen=True, slots=True)
class PageAnchor:
    """一个界面状态的一组锚定证据。

    ``local_conditions`` 为快速局部条件（全部满足才命中）；
    ``full_conditions`` 为超时全图兜底条件（全部满足才命中）；
    ``local_exclusions`` 为局部排除条件（任一命中即否决）；
    ``exclude_texts`` 仅在全图兜底时生效。

    尚未人工确认的识别点不臆造条件，使用空条件锚点 + ``review_note``
    统一批注（以 ``REVIEW_NOTE_PREFIX`` 开头），后续人工补充。
    """

    anchor_id: str
    local_conditions: tuple[LocalCondition, ...] = ()
    local_exclusions: tuple[LocalCondition, ...] = ()
    full_conditions: tuple[FullCondition, ...] = ()
    exclude_texts: tuple[str, ...] = ()
    priority: int = 0
    review_note: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.anchor_id, str) or not self.anchor_id:
            raise ValueError("PageAnchor.anchor_id 必须是非空 str")
        if not isinstance(self.local_conditions, tuple):
            raise ValueError("PageAnchor.local_conditions 必须是 tuple")
        for condition in self.local_conditions:
            if not isinstance(condition, LocalCondition):
                raise ValueError("local_conditions 元素必须是 LocalCondition")
        if not isinstance(self.local_exclusions, tuple):
            raise ValueError("PageAnchor.local_exclusions 必须是 tuple")
        for condition in self.local_exclusions:
            if not isinstance(condition, LocalCondition):
                raise ValueError("local_exclusions 元素必须是 LocalCondition")
        if not isinstance(self.full_conditions, tuple):
            raise ValueError("PageAnchor.full_conditions 必须是 tuple")
        for full_condition in self.full_conditions:
            if not isinstance(full_condition, FullCondition):
                raise ValueError("full_conditions 元素必须是 FullCondition")
        if not isinstance(self.exclude_texts, tuple):
            raise ValueError("PageAnchor.exclude_texts 必须是 tuple")
        for excluded in self.exclude_texts:
            if not isinstance(excluded, str) or not excluded:
                raise ValueError("PageAnchor.exclude_texts 元素必须是非空 str")
        if not isinstance(self.review_note, str):
            raise ValueError("PageAnchor.review_note 必须是 str")
        if self.review_note and not self.review_note.startswith(REVIEW_NOTE_PREFIX):
            raise ValueError(
                f"PageAnchor.review_note 必须以 {REVIEW_NOTE_PREFIX!r} 开头"
            )
        if (
            not self.local_conditions
            and not self.full_conditions
            and not self.review_note
        ):
            raise ValueError(
                f"PageAnchor {self.anchor_id!r} 至少需要 local/full 条件，"
                "或使用带统一批注的待人工核对占位锚点"
            )
        if not isinstance(self.priority, int) or isinstance(self.priority, bool):
            raise ValueError("PageAnchor.priority 必须是 int")
        if len({c.condition_id for c in self.local_conditions}) != len(
            self.local_conditions
        ):
            raise ValueError(f"PageAnchor {self.anchor_id!r} 的局部条件 id 重复")
        if len({c.condition_id for c in self.full_conditions}) != len(
            self.full_conditions
        ):
            raise ValueError(f"PageAnchor {self.anchor_id!r} 的全图条件 id 重复")


class PrimitiveAction:
    """元动作基类；只允许下列具体元动作封装对象。"""


@dataclass(frozen=True, slots=True)
class ClickAction(PrimitiveAction):
    """点击一个 1920×1080 设计坐标点。"""

    point: DesignPoint

    def __post_init__(self) -> None:
        if not isinstance(self.point, DesignPoint):
            raise ValueError("ClickAction.point 必须是 DesignPoint")


@dataclass(frozen=True, slots=True)
class KeyAction(PrimitiveAction):
    """按下并抬起一个虚拟键（Win32 virtual-key 码）。"""

    virtual_key: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.virtual_key, int)
            or isinstance(self.virtual_key, bool)
            or not 0 < self.virtual_key <= 0xFF
        ):
            raise ValueError("KeyAction.virtual_key 必须是 1..255 的 int")


@dataclass(frozen=True, slots=True)
class ScrollAction(PrimitiveAction):
    """在指定设计坐标点滚动指定格数（正数向上，负数向下）。"""

    point: DesignPoint
    notches: int

    def __post_init__(self) -> None:
        if not isinstance(self.point, DesignPoint):
            raise ValueError("ScrollAction.point 必须是 DesignPoint")
        if (
            not isinstance(self.notches, int)
            or isinstance(self.notches, bool)
            or self.notches == 0
            or abs(self.notches) > 80
        ):
            raise ValueError("ScrollAction.notches 必须是 -80..-1 或 1..80 的非零 int")


@dataclass(frozen=True, slots=True)
class PauseAction(PrimitiveAction):
    """步骤间停顿（不是输入元动作，仅用于同一界面内的动作节奏）。"""

    seconds: float

    def __post_init__(self) -> None:
        if (
            not isinstance(self.seconds, (int, float))
            or isinstance(self.seconds, bool)
            or not math.isfinite(float(self.seconds))
            or float(self.seconds) < 0.0
        ):
            raise ValueError("PauseAction.seconds 必须是非负有限数")


@dataclass(frozen=True, slots=True)
class ActionSpec:
    """一条界面跳转的元动作封装列表。

    ``steps`` 只允许 ``ClickAction`` / ``KeyAction`` / ``ScrollAction`` /
    ``PauseAction``；其中真正的输入元动作只有点击、按键、滚动三种。列表执行
    过程中不做页面识别，直到整条列表执行完毕才进入目标界面的识别判断。
    复杂业务动作（如出价、仪器选择）由中枢直接调用手部功能，不放进这里。
    """

    action_id: PageActionId
    description: str
    steps: tuple[PrimitiveAction, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, PageActionId):
            raise ValueError("ActionSpec.action_id 必须是 PageActionId")
        if not isinstance(self.description, str) or not self.description:
            raise ValueError("ActionSpec.description 必须是非空 str")
        if not isinstance(self.steps, tuple) or not self.steps:
            raise ValueError("ActionSpec.steps 必须是非空 tuple")
        for step in self.steps:
            if not isinstance(step, (ClickAction, KeyAction, ScrollAction, PauseAction)):
                raise ValueError(
                    "ActionSpec.steps 元素必须是 ClickAction/KeyAction/"
                    f"ScrollAction/PauseAction：{step!r}"
                )


class ObservationMode(Enum):
    """页面观察模式：局部快速锚点或超时全图兜底。"""

    LOCAL = "local"
    FULL = "full"


class RecoveryPolicy(Enum):
    """跳转边超时后的默认策略标记；具体恢复逻辑由后续解释器实现。"""

    NONE = "none"
    FULL_OCR_RECOVERY = "full_ocr_recovery"


@dataclass(frozen=True, slots=True)
class TransitionSpec:
    """从一个界面出发的一条静态跳转边。

    ``targets`` 支持一个或多个可能结果（例如提交出价后可能进入下一回合或结算）。
    ``action`` 为 ``None`` 表示该边没有界面跳转动作：要么是自动等待结果边，
    要么由 ``review_note`` 标注为待人工核对。带动作的边在动作列表全部执行完毕
    后，才识别目标界面。
    """

    transition_id: str
    targets: tuple[PageId, ...]
    description: str
    action: ActionSpec | None = None
    timeout_seconds: float = 90.0
    on_timeout: RecoveryPolicy = RecoveryPolicy.FULL_OCR_RECOVERY
    review_note: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.transition_id, str) or not self.transition_id:
            raise ValueError("TransitionSpec.transition_id 必须是非空 str")
        if not isinstance(self.targets, tuple) or not self.targets:
            raise ValueError("TransitionSpec.targets 必须是非空 tuple")
        for target in self.targets:
            if not isinstance(target, PageId):
                raise ValueError("TransitionSpec.targets 元素必须是 PageId")
        if len(set(self.targets)) != len(self.targets):
            raise ValueError(f"TransitionSpec {self.transition_id!r} targets 重复")
        if not isinstance(self.description, str) or not self.description:
            raise ValueError("TransitionSpec.description 必须是非空 str")
        if self.action is not None and not isinstance(self.action, ActionSpec):
            raise ValueError("TransitionSpec.action 必须是 ActionSpec 或 None")
        if (
            not isinstance(self.timeout_seconds, (int, float))
            or isinstance(self.timeout_seconds, bool)
            or not math.isfinite(float(self.timeout_seconds))
            or float(self.timeout_seconds) <= 0.0
        ):
            raise ValueError("TransitionSpec.timeout_seconds 必须是正有限数")
        if not isinstance(self.on_timeout, RecoveryPolicy):
            raise ValueError("TransitionSpec.on_timeout 必须是 RecoveryPolicy")
        if not isinstance(self.review_note, str):
            raise ValueError("TransitionSpec.review_note 必须是 str")
        if self.review_note and not self.review_note.startswith(REVIEW_NOTE_PREFIX):
            raise ValueError(
                f"TransitionSpec.review_note 必须以 {REVIEW_NOTE_PREFIX!r} 开头"
            )


@dataclass(frozen=True, slots=True)
class PageSpec:
    """静态界面对象：只描述界面身份、锚点与转换规范，不保存业务数据。"""

    page_id: PageId
    description: str
    anchors: tuple[PageAnchor, ...]
    next_pages: tuple[TransitionSpec, ...] = ()
    recovery_edges: tuple[TransitionSpec, ...] = ()
    layer: int = 0
    is_safe_page: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.page_id, PageId):
            raise ValueError("PageSpec.page_id 必须是 PageId")
        if not isinstance(self.description, str) or not self.description:
            raise ValueError("PageSpec.description 必须是非空 str")
        if not isinstance(self.anchors, tuple) or not self.anchors:
            raise ValueError("PageSpec.anchors 必须是非空 tuple")
        for anchor in self.anchors:
            if not isinstance(anchor, PageAnchor):
                raise ValueError("PageSpec.anchors 元素必须是 PageAnchor")
        if len({a.anchor_id for a in self.anchors}) != len(self.anchors):
            raise ValueError(f"PageSpec {self.page_id.value} 的 anchor_id 重复")
        if not isinstance(self.next_pages, tuple):
            raise ValueError("PageSpec.next_pages 必须是 tuple")
        for transition in self.next_pages:
            if not isinstance(transition, TransitionSpec):
                raise ValueError("PageSpec.next_pages 元素必须是 TransitionSpec")
        if not isinstance(self.recovery_edges, tuple):
            raise ValueError("PageSpec.recovery_edges 必须是 tuple")
        for recovery in self.recovery_edges:
            if not isinstance(recovery, TransitionSpec):
                raise ValueError("PageSpec.recovery_edges 元素必须是 TransitionSpec")
        if (
            not isinstance(self.layer, int)
            or isinstance(self.layer, bool)
            or self.layer < 0
        ):
            raise ValueError("PageSpec.layer 必须是非负 int")
        if not isinstance(self.is_safe_page, bool):
            raise ValueError("PageSpec.is_safe_page 必须是 bool")


@dataclass(frozen=True, slots=True)
class PageVisit:
    """一次只读页面观察结果；运行期产生，绝不写回静态页面图。"""

    page_id: PageId
    anchor_id: str
    mode: ObservationMode
    evidence: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.page_id, PageId):
            raise ValueError("PageVisit.page_id 必须是 PageId")
        if not isinstance(self.anchor_id, str) or not self.anchor_id:
            raise ValueError("PageVisit.anchor_id 必须是非空 str")
        if not isinstance(self.mode, ObservationMode):
            raise ValueError(f"PageVisit.mode 必须是 ObservationMode：{self.mode!r}")
        if not isinstance(self.evidence, tuple):
            raise ValueError("PageVisit.evidence 必须是 tuple")
        for item in self.evidence:
            if not isinstance(item, str) or not item:
                raise ValueError("PageVisit.evidence 元素必须是非空 str")


@dataclass(frozen=True, slots=True)
class PageGraph:
    """不可变界面网络；构造后由 ``validate()`` 做静态完整性校验。"""

    pages: Mapping[PageId, PageSpec]
    entry_pages: tuple[PageId, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.pages, Mapping):
            raise ValueError("PageGraph.pages 必须是 Mapping")
        normalized: dict[PageId, PageSpec] = {}
        for page_id, page_spec in self.pages.items():
            if not isinstance(page_id, PageId):
                raise ValueError(f"PageGraph.pages 键必须是 PageId：{page_id!r}")
            if not isinstance(page_spec, PageSpec):
                raise ValueError("PageGraph.pages 值必须是 PageSpec")
            normalized[page_id] = page_spec
        object.__setattr__(self, "pages", MappingProxyType(normalized))
        if not isinstance(self.entry_pages, tuple) or not self.entry_pages:
            raise ValueError("PageGraph.entry_pages 必须是非空 tuple")
        for page_id in self.entry_pages:
            if not isinstance(page_id, PageId):
                raise ValueError("PageGraph.entry_pages 元素必须是 PageId")
        if len(set(self.entry_pages)) != len(self.entry_pages):
            raise ValueError("PageGraph.entry_pages 不能重复")
        self.validate()

    @property
    def safe_pages(self) -> tuple[PageId, ...]:
        return tuple(
            page_id
            for page_id, page_spec in self.pages.items()
            if page_spec.is_safe_page
        )

    def validate(self) -> None:
        """静态校验页面图：引用、锚点、动作、层级与可达性。"""
        if not self.pages:
            raise ValueError("PageGraph 不能为空")
        for page_id in self.entry_pages:
            if page_id not in self.pages:
                raise ValueError(f"入口页面不存在：{page_id.value}")
        if not self.safe_pages:
            raise ValueError("PageGraph 至少需要一个安全页面")

        transition_ids: set[str] = set()
        for page_id, page_spec in self.pages.items():
            if page_spec.page_id is not page_id:
                raise ValueError(
                    f"pages[{page_id.value}] 的 PageSpec.page_id="
                    f"{page_spec.page_id.value} 不一致"
                )
            transitions: tuple[TransitionSpec, ...] = (
                page_spec.next_pages + page_spec.recovery_edges
            )
            for transition in transitions:
                if transition.transition_id in transition_ids:
                    raise ValueError(
                        f"transition_id 重复：{transition.transition_id}"
                    )
                transition_ids.add(transition.transition_id)
                for target in transition.targets:
                    if target not in self.pages:
                        raise ValueError(
                            f"跳转边 {transition.transition_id!r} 目标不存在："
                            f"{target.value}"
                        )
                if transition.action is not None and page_id in transition.targets:
                    raise ValueError(
                        f"带动作跳转边 {transition.transition_id!r} 动作完成后应改变界面，"
                        "目标不能仍是当前页面"
                    )

        reached: set[PageId] = set()
        queue: list[PageId] = list(self.entry_pages)
        while queue:
            current_id: PageId = queue.pop()
            if current_id in reached:
                continue
            reached.add(current_id)
            current: PageSpec = self.pages[current_id]
            for transition in current.next_pages + current.recovery_edges:
                for target in transition.targets:
                    if target not in reached:
                        queue.append(target)
        unreachable: list[str] = [
            page_id.value for page_id in self.pages if page_id not in reached
        ]
        if unreachable:
            raise ValueError("存在从入口页面不可达的页面：" + ", ".join(unreachable))
