"""静态页面导航服务：查边、执行元动作列表、等待目标页面。

服务位于 ``PageNavigationInterpreter``（目标等待）与
``PrimitiveActionExecutor``（元动作执行）之上，只解释不可变 ``PageGraph``：

- 直连边优先：给定当前页与目标页面/目标集合，查找对应的 ``TransitionSpec``；
- 多条候选边或无直连边时，仅接受唯一确定的多跳简单路径；出现歧义直接返回
  ``AMBIGUOUS``，不猜测；多跳规划只使用单一确定目标且无回边的边（不使用
  ``recovery_edges``，恢复网络留待后续阶段）；
- 任何带 ``review_note`` 的边（无论是否有动作）都拒绝自动执行，返回
  ``PENDING_REVIEW``；``action=None`` 且无 ``review_note`` 的已完成边是纯等待边，
  不发送输入，只等待其 ``targets`` 结果页；
- 带动作边先按顺序完整执行 ``ActionSpec.steps``；动作失败或停止时不进入等待；
  动作完成后等待该边全部可能结果页（``TransitionSpec.targets``）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum

from .actions import (
    ActionExecutionResult,
    ActionExecutionStatus,
    PrimitiveActionExecutor,
)
from .interpreter import (
    PageNavigationInterpreter,
    PageWaitResult,
    PageWaitStatus,
)
from .model import PageGraph, PageId, PageVisit, TransitionSpec


class RouteStatus(Enum):
    """静态路由查询结果类别。"""

    FOUND = "found"
    """找到唯一可直接执行的直连边或多跳简单路径。"""

    PENDING_REVIEW = "pending_review"
    """存在唯一候选，但路径中的边带待人工核对批注，不能自动执行。"""

    AMBIGUOUS = "ambiguous"
    """存在多条候选边/多跳路径，拒绝猜测。"""

    NO_PATH = "no_path"
    """无直连边，也不存在唯一多跳路径。"""


@dataclass(frozen=True, slots=True)
class RouteResolution:
    """一次静态路由查询的结果；不执行动作、不读屏。"""

    status: RouteStatus
    current_page: PageId
    targets: tuple[PageId, ...]
    path: tuple[TransitionSpec, ...] = ()
    candidates: tuple[TransitionSpec, ...] = ()
    pending_transition: TransitionSpec | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, RouteStatus):
            raise ValueError(f"非法 RouteStatus：{self.status!r}")
        if not isinstance(self.current_page, PageId):
            raise ValueError("RouteResolution.current_page 必须是 PageId")
        if not isinstance(self.targets, tuple) or not self.targets:
            raise ValueError("RouteResolution.targets 必须是非空 tuple")
        for target in self.targets:
            if not isinstance(target, PageId):
                raise ValueError("RouteResolution.targets 元素必须是 PageId")
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("RouteResolution.targets 不能重复")
        for name, value in (
            ("path", self.path),
            ("candidates", self.candidates),
        ):
            if not isinstance(value, tuple):
                raise ValueError(f"RouteResolution.{name} 必须是 tuple")
            for transition in value:
                if not isinstance(transition, TransitionSpec):
                    raise ValueError(
                        f"RouteResolution.{name} 元素必须是 TransitionSpec"
                    )
        if self.pending_transition is not None and not isinstance(
            self.pending_transition, TransitionSpec
        ):
            raise ValueError(
                "RouteResolution.pending_transition 必须是 TransitionSpec 或 None"
            )
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("RouteResolution.error 必须是非空 str 或 None")

        if self.status is RouteStatus.FOUND:
            if not self.path or self.candidates or self.pending_transition is not None:
                raise ValueError("FOUND 路由必须只有非空 path")
            if self.error is not None:
                raise ValueError("FOUND 路由不能带 error")
        elif self.status is RouteStatus.PENDING_REVIEW:
            if not self.path or self.pending_transition is None:
                raise ValueError("PENDING_REVIEW 路由必须带 path 与 pending_transition")
            if self.candidates:
                raise ValueError("PENDING_REVIEW 路由不应带 candidates")
            if self.pending_transition.review_note == "":
                raise ValueError("PENDING_REVIEW 的 pending_transition 必须带 review_note")
            if self.error is None:
                raise ValueError("PENDING_REVIEW 路由必须带 error 说明")
        elif self.status is RouteStatus.AMBIGUOUS:
            if not self.candidates or self.path or self.pending_transition is not None:
                raise ValueError("AMBIGUOUS 路由必须只有非空 candidates")
            if self.error is None:
                raise ValueError("AMBIGUOUS 路由必须带 error 说明")
        elif self.status is RouteStatus.NO_PATH:
            if self.path or self.candidates or self.pending_transition is not None:
                raise ValueError("NO_PATH 路由不能带 path/candidates/pending_transition")
            if self.error is None:
                raise ValueError("NO_PATH 路由必须带 error 说明")

    @property
    def found(self) -> bool:
        """是否找到可直接执行的唯一路径。"""
        return self.status is RouteStatus.FOUND


class NavigationStatus(Enum):
    """导航执行结果类别；等待阶段的具体失败原因见 ``wait_result``。"""

    REACHED = "reached"
    """整条路径执行完毕并到达最后一条边的目标结果页。"""

    PENDING_REVIEW = "pending_review"
    """选中的跳转边带待人工核对批注，拒绝自动执行。"""

    AMBIGUOUS = "ambiguous"
    """存在多条候选跳转边/路径，拒绝选择。"""

    NO_PATH = "no_path"
    """没有可执行的直连边或唯一多跳路径。"""

    ACTION_FAILED = "action_failed"
    """元动作列表执行失败（未发送或发送状态不确定）。"""

    WAIT_FAILED = "wait_failed"
    """等待目标页未到达（超时识别到其它页/无法识别/抓屏或 OCR 异常）。"""

    STOPPED = "stopped"
    """执行前或等待期间收到停止请求。"""


@dataclass(frozen=True, slots=True)
class NavigationResult:
    """静态导航服务的结构化执行结果。"""

    status: NavigationStatus
    current_page: PageId
    targets: tuple[PageId, ...]
    route: tuple[TransitionSpec, ...] = ()
    completed_transition_ids: tuple[str, ...] = ()
    transition: TransitionSpec | None = None
    action_result: ActionExecutionResult | None = None
    wait_result: PageWaitResult | None = None
    candidates: tuple[TransitionSpec, ...] = ()
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, NavigationStatus):
            raise ValueError(f"非法 NavigationStatus：{self.status!r}")
        if not isinstance(self.current_page, PageId):
            raise ValueError("NavigationResult.current_page 必须是 PageId")
        if not isinstance(self.targets, tuple) or not self.targets:
            raise ValueError("NavigationResult.targets 必须是非空 tuple")
        for target in self.targets:
            if not isinstance(target, PageId):
                raise ValueError("NavigationResult.targets 元素必须是 PageId")
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("NavigationResult.targets 不能重复")
        for name, value in (
            ("route", self.route),
            ("candidates", self.candidates),
        ):
            if not isinstance(value, tuple):
                raise ValueError(f"NavigationResult.{name} 必须是 tuple")
            for transition in value:
                if not isinstance(transition, TransitionSpec):
                    raise ValueError(
                        f"NavigationResult.{name} 元素必须是 TransitionSpec"
                    )
        if not isinstance(self.completed_transition_ids, tuple):
            raise ValueError("NavigationResult.completed_transition_ids 必须是 tuple")
        for transition_id in self.completed_transition_ids:
            if not isinstance(transition_id, str) or not transition_id:
                raise ValueError(
                    "NavigationResult.completed_transition_ids 元素必须是非空 str"
                )
        if self.transition is not None and not isinstance(
            self.transition, TransitionSpec
        ):
            raise ValueError("NavigationResult.transition 必须是 TransitionSpec 或 None")
        if self.action_result is not None and not isinstance(
            self.action_result, ActionExecutionResult
        ):
            raise ValueError(
                "NavigationResult.action_result 必须是 ActionExecutionResult 或 None"
            )
        if self.wait_result is not None and not isinstance(
            self.wait_result, PageWaitResult
        ):
            raise ValueError("NavigationResult.wait_result 必须是 PageWaitResult 或 None")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("NavigationResult.error 必须是非空 str 或 None")

        if self.status is NavigationStatus.REACHED:
            if not self.route or not self.completed_transition_ids:
                raise ValueError("REACHED 结果必须有 route 与 completed_transition_ids")
            if self.transition is None or self.wait_result is None:
                raise ValueError("REACHED 结果必须有 transition 与 wait_result")
            if self.wait_result.status is not PageWaitStatus.REACHED:
                raise ValueError("REACHED 结果的 wait_result 必须为 REACHED")
            if self.action_result is not None and not self.action_result.completed:
                raise ValueError("REACHED 的 action_result 必须已完成")
            if self.candidates or self.error is not None:
                raise ValueError("REACHED 结果不能带 candidates/error")
        elif self.status is NavigationStatus.PENDING_REVIEW:
            if self.transition is None or not self.route:
                raise ValueError("PENDING_REVIEW 结果必须有 transition 与 route")
            if self.transition.review_note == "":
                raise ValueError("PENDING_REVIEW 的 transition 必须带 review_note")
            if self.action_result is not None or self.wait_result is not None:
                raise ValueError("PENDING_REVIEW 结果不能执行动作或等待")
            if self.candidates or self.error is None:
                raise ValueError("PENDING_REVIEW 结果必须带 error 且无 candidates")
        elif self.status is NavigationStatus.AMBIGUOUS:
            if not self.candidates or self.error is None:
                raise ValueError("AMBIGUOUS 结果必须带 candidates 与 error")
            if self.route or self.transition is not None:
                raise ValueError("AMBIGUOUS 结果不能带 route/transition")
            if self.action_result is not None or self.wait_result is not None:
                raise ValueError("AMBIGUOUS 结果不能带执行结果")
        elif self.status is NavigationStatus.NO_PATH:
            if self.route or self.candidates or self.transition is not None:
                raise ValueError("NO_PATH 结果不能带 route/candidates/transition")
            if self.action_result is not None or self.wait_result is not None:
                raise ValueError("NO_PATH 结果不能带执行结果")
            if self.error is None:
                raise ValueError("NO_PATH 结果必须带 error")
        elif self.status is NavigationStatus.ACTION_FAILED:
            if self.transition is None or self.action_result is None:
                raise ValueError("ACTION_FAILED 结果必须带 transition 与 action_result")
            if self.action_result.status is not ActionExecutionStatus.FAILED:
                raise ValueError("ACTION_FAILED 的 action_result 必须为 FAILED")
            if self.wait_result is not None:
                raise ValueError("ACTION_FAILED 结果不能带 wait_result")
            if self.error is None:
                raise ValueError("ACTION_FAILED 结果必须带 error")
        elif self.status is NavigationStatus.WAIT_FAILED:
            if self.transition is None or self.wait_result is None:
                raise ValueError("WAIT_FAILED 结果必须带 transition 与 wait_result")
            if self.wait_result.status not in (
                PageWaitStatus.TIMEOUT_KNOWN_PAGE,
                PageWaitStatus.TIMEOUT_UNKNOWN,
                PageWaitStatus.ERROR,
            ):
                raise ValueError("WAIT_FAILED 的 wait_result 必须为超时/识别异常结果")
            if self.action_result is not None and not self.action_result.completed:
                raise ValueError("WAIT_FAILED 的 action_result 必须已完成或为 None")
            if self.error is None:
                raise ValueError("WAIT_FAILED 结果必须带 error")
        elif self.status is NavigationStatus.STOPPED:
            if self.transition is None:
                raise ValueError("STOPPED 结果必须带 transition")
            if self.action_result is None and self.wait_result is None:
                raise ValueError("STOPPED 结果必须带 action_result 或 wait_result")
            action_stopped: bool = (
                self.action_result is not None
                and self.action_result.status is ActionExecutionStatus.STOPPED
            )
            wait_stopped: bool = (
                self.wait_result is not None
                and self.wait_result.status is PageWaitStatus.STOPPED
            )
            if not (action_stopped or wait_stopped):
                raise ValueError("STOPPED 的 action_result 或 wait_result 必须为停止结果")
            if self.error is None:
                raise ValueError("STOPPED 结果必须带 error")

    @property
    def reached(self) -> bool:
        """是否已完成导航并到达目标结果页。"""
        return self.status is NavigationStatus.REACHED

    @property
    def visit(self) -> PageVisit | None:
        """最后等待阶段的页面观察结果（如有）。"""
        if self.wait_result is None:
            return None
        return self.wait_result.visit


class PageNavigationService:
    """基于不可变 ``PageGraph`` 的静态导航服务；不依赖旧 ``AutomationEngine``。"""

    _interpreter: PageNavigationInterpreter
    _executor: PrimitiveActionExecutor
    _graph: PageGraph
    _transition_index: dict[str, tuple[PageId, TransitionSpec]]

    def __init__(
        self,
        *,
        interpreter: PageNavigationInterpreter,
        executor: PrimitiveActionExecutor,
    ) -> None:
        if not isinstance(interpreter, PageNavigationInterpreter):
            raise TypeError("interpreter 必须是 PageNavigationInterpreter")
        if not isinstance(executor, PrimitiveActionExecutor):
            raise TypeError("executor 必须是 PrimitiveActionExecutor")
        self._interpreter = interpreter
        self._executor = executor
        self._graph = interpreter.graph
        index: dict[str, tuple[PageId, TransitionSpec]] = {}
        for page_id, page in self._graph.pages.items():
            for transition in page.next_pages:
                index[transition.transition_id] = (page_id, transition)
        self._transition_index = index

    @property
    def graph(self) -> PageGraph:
        return self._graph

    # ------------------------------------------------------------------ 查询/规划
    def resolve_route(
        self,
        current_page: PageId,
        targets: tuple[PageId, ...],
    ) -> RouteResolution:
        """按当前页与目标页面/目标集合查边；只接受直连或唯一多跳简单路径。"""
        if not isinstance(current_page, PageId):
            raise TypeError("current_page 必须是 PageId")
        target_tuple: tuple[PageId, ...] = _validate_targets(targets)
        if current_page not in self._graph.pages:
            raise ValueError(f"当前页面不在静态页面图中：{current_page.value}")
        for target in target_tuple:
            if target not in self._graph.pages:
                raise ValueError(f"目标页面不在静态页面图中：{target.value}")
        if current_page in target_tuple:
            return RouteResolution(
                status=RouteStatus.NO_PATH,
                current_page=current_page,
                targets=target_tuple,
                error=(
                    f"目标集合包含当前页面 {current_page.value}，不生成空路径/不猜测"
                ),
            )

        current_spec = self._graph.pages[current_page]
        target_set: frozenset[PageId] = frozenset(target_tuple)
        direct: list[TransitionSpec] = [
            transition
            for transition in current_spec.next_pages
            if frozenset(transition.targets) == target_set
        ]
        direct.sort(key=lambda transition: transition.transition_id)
        if len(direct) == 1:
            return self._resolve_path(current_page, target_tuple, (direct[0],))
        if len(direct) > 1:
            ids: str = "、".join(item.transition_id for item in direct)
            return RouteResolution(
                status=RouteStatus.AMBIGUOUS,
                current_page=current_page,
                targets=target_tuple,
                candidates=tuple(direct),
                error=(
                    f"当前页面 {current_page.value} 到目标集合 "
                    f"{[target.value for target in target_tuple]} 存在多条候选跳转边：{ids}"
                ),
            )

        if len(target_tuple) != 1:
            return RouteResolution(
                status=RouteStatus.NO_PATH,
                current_page=current_page,
                targets=target_tuple,
                error=(
                    f"当前页面 {current_page.value} 没有到目标集合 "
                    f"{[target.value for target in target_tuple]} 的直连边；"
                    "多目标集合不自动规划多跳路径"
                ),
            )

        target = target_tuple[0]
        paths: tuple[tuple[TransitionSpec, ...], ...] = _find_simple_paths(
            self._graph, current_page, target, limit=2
        )
        if not paths:
            return RouteResolution(
                status=RouteStatus.NO_PATH,
                current_page=current_page,
                targets=target_tuple,
                error=(
                    f"当前页面 {current_page.value} 到 {target.value} "
                    "没有直连边，且不存在只经单一确定目标边的多跳路径"
                ),
            )
        if len(paths) > 1:
            first_edges: dict[str, TransitionSpec] = {}
            for path in paths:
                first: TransitionSpec = path[0]
                first_edges[first.transition_id] = first
            candidates = tuple(
                first_edges[key] for key in sorted(first_edges)
            )
            return RouteResolution(
                status=RouteStatus.AMBIGUOUS,
                current_page=current_page,
                targets=target_tuple,
                candidates=candidates,
                error=(
                    f"当前页面 {current_page.value} 到 {target.value} "
                    "存在多条多跳路径，拒绝自动选择"
                ),
            )
        return self._resolve_path(current_page, target_tuple, paths[0])

    @staticmethod
    def _resolve_path(
        current_page: PageId,
        targets: tuple[PageId, ...],
        path: tuple[TransitionSpec, ...],
    ) -> RouteResolution:
        for transition in path:
            if transition.review_note:
                return RouteResolution(
                    status=RouteStatus.PENDING_REVIEW,
                    current_page=current_page,
                    targets=targets,
                    path=path,
                    pending_transition=transition,
                    error=(
                        f"跳转边 {transition.transition_id} 待人工核对："
                        f"{transition.review_note}"
                    ),
                )
        return RouteResolution(
            status=RouteStatus.FOUND,
            current_page=current_page,
            targets=targets,
            path=path,
        )

    # ------------------------------------------------------------------ 执行
    def execute_transition(self, transition_id: str) -> NavigationResult:
        """按跳转边 id 执行一条已选定的静态边；歧义场景由流程显式选择。"""
        if not isinstance(transition_id, str) or not transition_id:
            raise ValueError("transition_id 必须是非空 str")
        entry: tuple[PageId, TransitionSpec] | None = self._transition_index.get(
            transition_id
        )
        if entry is None:
            raise ValueError(f"静态页面图中不存在跳转边：{transition_id}")
        owner_page, transition = entry
        return self._execute_one(owner_page, transition)

    def navigate(
        self,
        current_page: PageId,
        targets: tuple[PageId, ...],
    ) -> NavigationResult:
        """按当前页与目标集合查找并执行；歧义/待核对/无路均不执行动作。"""
        resolution: RouteResolution = self.resolve_route(current_page, targets)
        target_tuple: tuple[PageId, ...] = resolution.targets
        if resolution.status is RouteStatus.PENDING_REVIEW:
            pending: TransitionSpec | None = resolution.pending_transition
            assert pending is not None
            return NavigationResult(
                status=NavigationStatus.PENDING_REVIEW,
                current_page=current_page,
                targets=target_tuple,
                route=resolution.path,
                transition=pending,
                error=resolution.error,
            )
        if resolution.status is RouteStatus.AMBIGUOUS:
            return NavigationResult(
                status=NavigationStatus.AMBIGUOUS,
                current_page=current_page,
                targets=target_tuple,
                candidates=resolution.candidates,
                error=resolution.error,
            )
        if resolution.status is RouteStatus.NO_PATH:
            return NavigationResult(
                status=NavigationStatus.NO_PATH,
                current_page=current_page,
                targets=target_tuple,
                error=resolution.error,
            )

        completed: list[str] = []
        last_result: NavigationResult | None = None
        for transition in resolution.path:
            owner_page = self._owner_for(transition)
            step_result: NavigationResult = self._execute_one(
                owner_page, transition
            )
            if step_result.status is not NavigationStatus.REACHED:
                return replace(
                    step_result,
                    current_page=current_page,
                    targets=target_tuple,
                    route=resolution.path,
                    completed_transition_ids=tuple(completed),
                )
            completed.append(transition.transition_id)
            last_result = step_result
        assert last_result is not None
        return replace(
            last_result,
            current_page=current_page,
            targets=target_tuple,
            route=resolution.path,
            completed_transition_ids=tuple(completed),
        )

    def _execute_one(
        self, owner_page: PageId, transition: TransitionSpec
    ) -> NavigationResult:
        if transition.review_note:
            return NavigationResult(
                status=NavigationStatus.PENDING_REVIEW,
                current_page=owner_page,
                targets=transition.targets,
                route=(transition,),
                transition=transition,
                error=(
                    f"跳转边 {transition.transition_id} 待人工核对："
                    f"{transition.review_note}"
                ),
            )

        action_result: ActionExecutionResult | None = None
        if transition.action is not None:
            action_result = self._executor.execute(
                transition.action,
                transition_id=transition.transition_id,
            )
            if action_result.status is ActionExecutionStatus.STOPPED:
                return NavigationResult(
                    status=NavigationStatus.STOPPED,
                    current_page=owner_page,
                    targets=transition.targets,
                    route=(transition,),
                    transition=transition,
                    action_result=action_result,
                    error=action_result.error or "执行前收到停止请求",
                )
            if action_result.status is ActionExecutionStatus.FAILED:
                return NavigationResult(
                    status=NavigationStatus.ACTION_FAILED,
                    current_page=owner_page,
                    targets=transition.targets,
                    route=(transition,),
                    transition=transition,
                    action_result=action_result,
                    error=action_result.error or "元动作执行失败",
                )

        wait_result = self._interpreter.wait_for(
            transition.targets,
            timeout_seconds=transition.timeout_seconds,
        )
        if wait_result.status is PageWaitStatus.REACHED:
            return NavigationResult(
                status=NavigationStatus.REACHED,
                current_page=owner_page,
                targets=transition.targets,
                route=(transition,),
                completed_transition_ids=(transition.transition_id,),
                transition=transition,
                action_result=action_result,
                wait_result=wait_result,
            )
        if wait_result.status is PageWaitStatus.STOPPED:
            return NavigationResult(
                status=NavigationStatus.STOPPED,
                current_page=owner_page,
                targets=transition.targets,
                route=(transition,),
                transition=transition,
                action_result=action_result,
                wait_result=wait_result,
                error="等待目标页期间收到停止请求",
            )
        return NavigationResult(
            status=NavigationStatus.WAIT_FAILED,
            current_page=owner_page,
            targets=transition.targets,
            route=(transition,),
            transition=transition,
            action_result=action_result,
            wait_result=wait_result,
            error=_wait_failure_message(wait_result),
        )

    def _owner_for(self, transition: TransitionSpec) -> PageId:
        entry: tuple[PageId, TransitionSpec] | None = self._transition_index.get(
            transition.transition_id
        )
        if entry is None:
            raise ValueError(
                f"静态页面图中不存在跳转边：{transition.transition_id}"
            )
        return entry[0]


def _validate_targets(targets: object) -> tuple[PageId, ...]:
    if not isinstance(targets, tuple) or not targets:
        raise ValueError("targets 必须是非空 tuple[PageId, ...]")
    for target in targets:
        if not isinstance(target, PageId):
            raise ValueError(f"targets 元素必须是 PageId：{target!r}")
    if len(set(targets)) != len(targets):
        raise ValueError("targets 不能重复")
    return targets


def _find_simple_paths(
    graph: PageGraph,
    start: PageId,
    target: PageId,
    *,
    limit: int,
) -> tuple[tuple[TransitionSpec, ...], ...]:
    """查找最多 ``limit`` 条只经单一确定目标边的简单路径（不重复页面）。"""
    results: list[tuple[TransitionSpec, ...]] = []
    path: list[TransitionSpec] = []
    visited: set[PageId] = {start}

    def walk(node: PageId) -> None:
        if len(results) >= limit:
            return
        if node == target:
            results.append(tuple(path))
            return
        page = graph.pages[node]
        for transition in sorted(
            page.next_pages, key=lambda item: item.transition_id
        ):
            if len(transition.targets) != 1:
                continue
            next_page: PageId = transition.targets[0]
            if next_page in visited:
                continue
            visited.add(next_page)
            path.append(transition)
            walk(next_page)
            path.pop()
            visited.remove(next_page)
            if len(results) >= limit:
                return

    walk(start)
    return tuple(results)


def _wait_failure_message(wait_result: PageWaitResult) -> str:
    if wait_result.status is PageWaitStatus.ERROR:
        return wait_result.error or "等待页面时抓屏/OCR 异常"
    if wait_result.status is PageWaitStatus.TIMEOUT_KNOWN_PAGE:
        page_text: str = (
            wait_result.visit.page_id.value
            if wait_result.visit is not None
            else "未知"
        )
        return f"等待目标页超时，全图兜底识别到其它已知页面：{page_text}"
    if wait_result.status is PageWaitStatus.TIMEOUT_UNKNOWN:
        return "等待目标页超时，全图兜底无法识别当前页面（UNKNOWN/占位页）"
    if wait_result.status is PageWaitStatus.STOPPED:
        return "等待目标页期间收到停止请求"
    return f"等待目标页未到达：{wait_result.status.value}"


__all__: list[str] = [
    "NavigationResult",
    "NavigationStatus",
    "PageNavigationService",
    "RouteResolution",
    "RouteStatus",
]
