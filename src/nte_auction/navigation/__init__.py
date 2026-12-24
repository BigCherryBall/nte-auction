"""界面状态机网络：静态页面图、静态配置、只读观察与目标页等待。

本包是新增的 UI 页面状态层，不替换旧神经中枢，也不接入运行期流程。
详细边界见同目录 ``README.md``。
"""

from .actions import (
    ActionExecutionResult,
    ActionExecutionStatus,
    PrimitiveActionExecutor,
)
from .catalog import DEFAULT_TRANSITION_TIMEOUT_SECONDS, PAGE_GRAPH
from .interpreter import (
    DEFAULT_POLL_INTERVAL_SECONDS,
    PageNavigationInterpreter,
    PageWaitResult,
    PageWaitStatus,
)
from .model import (
    ActionSpec,
    ClickAction,
    FullCondition,
    KeyAction,
    LocalCondition,
    ObservationMode,
    PageActionId,
    PageAnchor,
    PageGraph,
    PageId,
    PageSpec,
    PageVisit,
    PauseAction,
    PrimitiveAction,
    RecoveryPolicy,
    REVIEW_NOTE_PREFIX,
    ScrollAction,
    TextMatcher,
    TextMatchMode,
    TransitionSpec,
)
from .observer import PageNetworkObserver
from .ports import (
    NavigationClockPort,
    NavigationFullReadVisionPort,
    NavigationLocalVisionPort,
    NavigationStopPort,
)
from .service import (
    NavigationResult,
    NavigationStatus,
    PageNavigationService,
    RouteResolution,
    RouteStatus,
)

__all__: list[str] = [
    "ActionExecutionResult",
    "ActionExecutionStatus",
    "ActionSpec",
    "ClickAction",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "DEFAULT_TRANSITION_TIMEOUT_SECONDS",
    "FullCondition",
    "KeyAction",
    "LocalCondition",
    "NavigationClockPort",
    "NavigationFullReadVisionPort",
    "NavigationLocalVisionPort",
    "NavigationResult",
    "NavigationStatus",
    "NavigationStopPort",
    "ObservationMode",
    "PAGE_GRAPH",
    "PageActionId",
    "PageAnchor",
    "PageGraph",
    "PageId",
    "PageNavigationInterpreter",
    "PageNavigationService",
    "PageNetworkObserver",
    "PageSpec",
    "PageVisit",
    "PageWaitResult",
    "PageWaitStatus",
    "PauseAction",
    "PrimitiveAction",
    "PrimitiveActionExecutor",
    "RecoveryPolicy",
    "REVIEW_NOTE_PREFIX",
    "RouteResolution",
    "RouteStatus",
    "ScrollAction",
    "TextMatcher",
    "TextMatchMode",
    "TransitionSpec",
]
