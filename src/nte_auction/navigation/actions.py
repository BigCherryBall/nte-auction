"""界面跳转元动作执行器：按顺序执行 ``ActionSpec.steps``。

本模块只执行静态跳转边里的元动作封装列表（点击/按键/滚动/停顿），不包含
出价、选择仪器等复杂业务操作，也不修改旧 ``GameHand``/``ActionRun``/
``InputReceipt``；静态动作以 ``PageActionId`` 标识，结果使用
``ActionExecutionResult``，底层输入统一复用 ``GuardedInput``：

- 每个输入原语都经现有 ``GuardedInput`` 发送，因此发送前仍经过
  ``WindowGuard`` 的窗口身份/前台/DPI/客户区尺寸守卫；长滚动由
  ``GuardedInput`` 分批重查守卫；
- 不自动重试；第一步明确未发送则整条结果 ``NOT_SENT``；前序输入已发出/可能
  发出后任何步骤失败，整条结果必须为 ``UNCERTAIN``，不能谎报未发送；
- 动作列表视为一个固定跳转动作：开始前检查停止请求；一旦开始就按列表顺序执行
  完成（与旧手固定动作的原子语义一致），不在步骤间插入停止点。停止请求会在
  后续等待目标页时立即生效；若前置检查已停止，则不发送任何输入。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

from nte_auction.agent.input import GuardedInput, PrimitiveResult
from nte_auction.domain.enums import DispatchStatus

from .model import (
    ActionSpec,
    ClickAction,
    KeyAction,
    PageActionId,
    PauseAction,
    PrimitiveAction,
    ScrollAction,
)
from .ports import NavigationClockPort, NavigationStopPort


class ActionExecutionStatus(Enum):
    """一次静态界面跳转动作列表的执行状态。"""

    COMPLETED = "completed"
    """全部步骤执行完毕，且至少有一个输入元动作已发送。"""

    STOPPED = "stopped"
    """开始执行前检测到停止请求，未发送任何输入。"""

    FAILED = "failed"
    """某一步未发送、发送状态不确定或执行异常。"""


@dataclass(frozen=True, slots=True)
class ActionExecutionResult:
    """元动作列表的结构化执行结果。

    ``step_index`` 是从 0 开始的动作列表步骤下标：失败时为对应步骤；完成或
    开始前停止时为 ``None``。``dispatch_status`` 描述整条动作列表的派发结果：
    全部完成且已发送为 ``SENT``；一步未发且此前无输入为 ``NOT_SENT``；此前已
    有输入发出/可能发出后失败或部分发送为 ``UNCERTAIN``。``sent_at`` 为首次
    已发送/可能发送输入的单调时间，未发送时为 0。
    """

    action_id: PageActionId
    transition_id: str | None
    status: ActionExecutionStatus
    dispatch_status: DispatchStatus
    step_index: int | None = None
    sent_at: float = 0.0
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.action_id, PageActionId):
            raise ValueError(f"ActionExecutionResult.action_id 非法：{self.action_id!r}")
        if self.transition_id is not None and (
            not isinstance(self.transition_id, str) or not self.transition_id.strip()
        ):
            raise ValueError("ActionExecutionResult.transition_id 必须是非空 str 或 None")
        if not isinstance(self.status, ActionExecutionStatus):
            raise ValueError(f"非法 ActionExecutionStatus：{self.status!r}")
        if not isinstance(self.dispatch_status, DispatchStatus):
            raise ValueError(
                f"非法 DispatchStatus：{self.dispatch_status!r}"
            )
        if self.step_index is not None and (
            not isinstance(self.step_index, int)
            or isinstance(self.step_index, bool)
            or self.step_index < 0
        ):
            raise ValueError("ActionExecutionResult.step_index 必须是非负 int 或 None")
        if (
            not isinstance(self.sent_at, (int, float))
            or isinstance(self.sent_at, bool)
            or not math.isfinite(float(self.sent_at))
            or float(self.sent_at) < 0.0
        ):
            raise ValueError("ActionExecutionResult.sent_at 必须是非负有限数")
        if self.dispatch_status is DispatchStatus.NOT_SENT and float(self.sent_at) > 0.0:
            raise ValueError("NOT_SENT 结果的 sent_at 必须为 0")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("ActionExecutionResult.error 必须是非空 str 或 None")

        if self.status is ActionExecutionStatus.COMPLETED:
            if self.dispatch_status is not DispatchStatus.SENT:
                raise ValueError("COMPLETED 结果必须为 DispatchStatus.SENT")
            if self.step_index is not None:
                raise ValueError("COMPLETED 结果 step_index 必须为 None")
            if self.error is not None:
                raise ValueError("COMPLETED 结果不能带 error")
        elif self.status is ActionExecutionStatus.STOPPED:
            if self.dispatch_status is not DispatchStatus.NOT_SENT:
                raise ValueError("STOPPED 结果必须为 DispatchStatus.NOT_SENT")
            if self.step_index is not None:
                raise ValueError("STOPPED 结果 step_index 必须为 None")
            if self.error is None:
                raise ValueError("STOPPED 结果必须说明原因")
        elif self.status is ActionExecutionStatus.FAILED:
            if self.dispatch_status is DispatchStatus.SENT:
                raise ValueError("FAILED 结果不能为 DispatchStatus.SENT")
            if self.error is None:
                raise ValueError("FAILED 结果必须带 error")

    @property
    def completed(self) -> bool:
        """是否已完整执行全部步骤。"""
        return self.status is ActionExecutionStatus.COMPLETED


class PrimitiveActionExecutor:
    """按顺序执行 ``ActionSpec.steps`` 的元动作执行器。"""

    _guarded: GuardedInput
    _clock: NavigationClockPort
    _stop: NavigationStopPort | None

    def __init__(
        self,
        guarded: GuardedInput,
        *,
        clock: NavigationClockPort | None = None,
        stop: NavigationStopPort | None = None,
    ) -> None:
        if not isinstance(guarded, GuardedInput):
            raise TypeError("guarded 必须是 GuardedInput")
        effective_clock: NavigationClockPort = (
            clock if clock is not None else guarded.clock
        )
        if not callable(getattr(effective_clock, "monotonic", None)):
            raise TypeError("clock 必须提供 monotonic()")
        if not callable(getattr(effective_clock, "sleep", None)):
            raise TypeError("clock 必须提供 sleep(seconds)")
        if stop is not None and not callable(getattr(stop, "is_requested", None)):
            raise TypeError("stop 必须提供 is_requested() 或为 None")
        self._guarded = guarded
        self._clock = effective_clock
        self._stop = stop

    def execute(
        self,
        action: ActionSpec,
        *,
        transition_id: str | None = None,
    ) -> ActionExecutionResult:
        """按顺序执行一条静态跳转动作列表；不自动重试，不读取页面状态。"""
        if not isinstance(action, ActionSpec):
            raise TypeError("action 必须是 ActionSpec")
        if transition_id is not None and (
            not isinstance(transition_id, str) or not transition_id.strip()
        ):
            raise ValueError("transition_id 必须是非空 str 或 None")
        if self._stop_requested():
            return self._result(
                action,
                transition_id,
                ActionExecutionStatus.STOPPED,
                DispatchStatus.NOT_SENT,
                step_index=None,
                sent_at=0.0,
                error="执行前收到停止请求，未发送任何输入",
            )

        sent_count: int = 0
        may_have_sent: bool = False
        first_sent_at: float | None = None
        for step_index, step in enumerate(action.steps):
            if isinstance(step, PauseAction):
                delay: float = float(step.seconds)
                if delay <= 0.0:
                    continue
                try:
                    self._clock.sleep(delay)
                except Exception as exc:
                    dispatch: DispatchStatus = (
                        DispatchStatus.UNCERTAIN
                        if may_have_sent
                        else DispatchStatus.NOT_SENT
                    )
                    prefix: str = (
                        "输入已发出后的等待异常"
                        if may_have_sent
                        else "等待异常（尚未发送输入）"
                    )
                    return self._result(
                        action,
                        transition_id,
                        ActionExecutionStatus.FAILED,
                        dispatch,
                        step_index=step_index,
                        sent_at=first_sent_at if first_sent_at is not None else 0.0,
                        error=f"{prefix}：{_exception_text(exc)}",
                    )
                continue

            try:
                primitive: PrimitiveResult = self._dispatch_step(step)
            except Exception as exc:
                dispatch = (
                    DispatchStatus.UNCERTAIN
                    if may_have_sent
                    else DispatchStatus.NOT_SENT
                )
                prefix = (
                    "部分输入已发出后，"
                    if may_have_sent
                    else ""
                )
                return self._result(
                    action,
                    transition_id,
                    ActionExecutionStatus.FAILED,
                    dispatch,
                    step_index=step_index,
                    sent_at=first_sent_at if first_sent_at is not None else 0.0,
                    error=(
                        f"{prefix}{_step_label(step)}异常："
                        f"{_exception_text(exc)}"
                    ),
                )
            if not isinstance(primitive, PrimitiveResult):
                dispatch = (
                    DispatchStatus.UNCERTAIN
                    if may_have_sent
                    else DispatchStatus.NOT_SENT
                )
                return self._result(
                    action,
                    transition_id,
                    ActionExecutionStatus.FAILED,
                    dispatch,
                    step_index=step_index,
                    sent_at=first_sent_at if first_sent_at is not None else 0.0,
                    error=(
                        f"{_step_label(step)}异常：Input 原语未返回 PrimitiveResult"
                    ),
                )

            if primitive.status is DispatchStatus.SENT:
                sent_count += 1
                may_have_sent = True
                if first_sent_at is None:
                    first_sent_at = float(primitive.sent_at)
                continue

            if primitive.status is DispatchStatus.NOT_SENT:
                if may_have_sent or sent_count > 0:
                    return self._result(
                        action,
                        transition_id,
                        ActionExecutionStatus.FAILED,
                        DispatchStatus.UNCERTAIN,
                        step_index=step_index,
                        sent_at=first_sent_at if first_sent_at is not None else 0.0,
                        error=(
                            f"部分输入已发出后，{_step_label(step)}未发送："
                            f"{primitive.error or '原因未知'}"
                        ),
                    )
                return self._result(
                    action,
                    transition_id,
                    ActionExecutionStatus.FAILED,
                    DispatchStatus.NOT_SENT,
                    step_index=step_index,
                    sent_at=0.0,
                    error=(
                        f"{_step_label(step)}未发送："
                        f"{primitive.error or '原因未知'}"
                    ),
                )

            return self._result(
                action,
                transition_id,
                ActionExecutionStatus.FAILED,
                DispatchStatus.UNCERTAIN,
                step_index=step_index,
                sent_at=(
                    first_sent_at
                    if first_sent_at is not None
                    else float(primitive.sent_at)
                ),
                error=(
                    f"{_step_label(step)}发送状态不确定："
                    f"{primitive.error or '原因未知'}"
                ),
            )

        if sent_count == 0:
            return self._result(
                action,
                transition_id,
                ActionExecutionStatus.FAILED,
                DispatchStatus.NOT_SENT,
                step_index=None,
                sent_at=0.0,
                error="动作列表未包含任何输入元动作",
            )
        return self._result(
            action,
            transition_id,
            ActionExecutionStatus.COMPLETED,
            DispatchStatus.SENT,
            step_index=None,
            sent_at=first_sent_at if first_sent_at is not None else 0.0,
            error=None,
        )

    def _dispatch_step(self, step: PrimitiveAction) -> PrimitiveResult:
        if isinstance(step, ClickAction):
            return self._guarded.click(step.point)
        if isinstance(step, KeyAction):
            return self._guarded.press_key(step.virtual_key)
        if isinstance(step, ScrollAction):
            return self._guarded.scroll(step.point, step.notches)
        raise ValueError(f"不支持的元动作类型：{step!r}")

    def _stop_requested(self) -> bool:
        return self._stop is not None and bool(self._stop.is_requested())

    @staticmethod
    def _result(
        action: ActionSpec,
        transition_id: str | None,
        status: ActionExecutionStatus,
        dispatch_status: DispatchStatus,
        *,
        step_index: int | None,
        sent_at: float,
        error: str | None,
    ) -> ActionExecutionResult:
        return ActionExecutionResult(
            action_id=action.action_id,
            transition_id=transition_id,
            status=status,
            dispatch_status=dispatch_status,
            step_index=step_index,
            sent_at=float(sent_at),
            error=error,
        )


def _step_label(step: PrimitiveAction) -> str:
    if isinstance(step, ClickAction):
        return "点击"
    if isinstance(step, KeyAction):
        return "按键"
    if isinstance(step, ScrollAction):
        return "滚轮"
    if isinstance(step, PauseAction):
        return "停顿"
    return "元动作"


def _exception_text(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


__all__: list[str] = [
    "ActionExecutionResult",
    "ActionExecutionStatus",
    "PrimitiveActionExecutor",
]
