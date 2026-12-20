"""一次运行的只读配置快照：场地/角色/仪器策略/退出策略/预算/时间预算。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from nte_auction.models.bidding import AssistantRole, BudgetRule
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import MAX_ROUND, FieldBuff
from nte_auction.models.geometry import GridShape
from nte_auction.models.snapshot import ModelParameter, ParameterKind

from .enums import (
    BoxType,
    ConditionCombinator,
    ConditionKind,
    ExitStrategy,
    InstrumentGroup,
    InstrumentId,
    InstrumentPolicyMode,
    Venue,
)
from .provenance import RunProvenance


@dataclass(frozen=True, slots=True)
class TimingConfig:
    """自动化的轮询与每回合时间预算（秒，单调时钟口径）。

    默认值为 **P7 实机档**：P7 测到单次全图 OCR 约 3.3~4.1 秒、游戏回合倒计时
    约 40 秒、匹配约 15~30 秒、结算离开加载约 15~20 秒。P7 用“回合页只做一次
    全图 OCR + 三页网格仅稳定抓屏”的采样方式，把带道具的 R1 从回合识别到提交
    压到约 21 秒；回合预算 35 秒为慢 OCR/缓存未命中保留余量，并在实际提交前
    仍检查硬截止。举报可选步骤预算 14 秒：默认关闭；开启时时间不足会按既定策略
    跳过，不会牺牲出价保留时间。
    P1–P6 测试通过显式 ``DEFAULT_TEST_TIMING`` 使用快速假时钟，不受这里影响。
    """

    poll_interval_seconds: float = 0.2
    observation_timeout_seconds: float = 90.0
    action_timeout_seconds: float = 20.0
    result_timeout_seconds: float = 60.0
    round_time_budget_seconds: float = 35.0
    bid_reserve_seconds: float = 10.0
    instrument_apply_budget_seconds: float = 18.0
    report_check_budget_seconds: float = 14.0
    setup_max_attempts: int = 5
    amount_entry_max_attempts: int = 2
    save_max_attempts: int = 2

    def __post_init__(self) -> None:
        for name, value in (
            ("poll_interval_seconds", self.poll_interval_seconds),
            ("observation_timeout_seconds", self.observation_timeout_seconds),
            ("action_timeout_seconds", self.action_timeout_seconds),
            ("result_timeout_seconds", self.result_timeout_seconds),
            ("round_time_budget_seconds", self.round_time_budget_seconds),
            ("instrument_apply_budget_seconds", self.instrument_apply_budget_seconds),
            ("report_check_budget_seconds", self.report_check_budget_seconds),
        ):
            _ensure_positive_float(name, value)
        _ensure_non_negative_float("bid_reserve_seconds", self.bid_reserve_seconds)
        if self.bid_reserve_seconds >= self.round_time_budget_seconds:
            raise ValueError("bid_reserve_seconds 必须小于 round_time_budget_seconds")
        for name, value in (
            ("setup_max_attempts", self.setup_max_attempts),
            ("amount_entry_max_attempts", self.amount_entry_max_attempts),
            ("save_max_attempts", self.save_max_attempts),
        ):
            _ensure_positive_int(name, value)


@dataclass(frozen=True, slots=True)
class ConditionRule:
    """一行道具条件。

    各类条件的 0/空/None 均表示“未设置这一项约束”，该行成立：
    - 存在轮廓/存在品质：空 tuple = 不限制；
    - 箱子/场地：None = 不限制；
    - 系统估价/总格数：threshold == 0 = 不限制，正阈值用严格大于。

    所有条件统一读取**上一已完成回合的最终快照**；第一回合没有上一回合，
    因此整个条件策略直接走不满足分支。
    """

    kind: ConditionKind
    enabled: bool = True
    shapes: tuple[GridShape, ...] = ()
    qualities: tuple[Quality, ...] = ()
    box: BoxType | None = None
    buff: FieldBuff | None = None
    threshold: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ConditionKind):
            raise ValueError(f"非法 ConditionRule.kind：{self.kind!r}")
        if not isinstance(self.enabled, bool):
            raise ValueError("ConditionRule.enabled 必须是 bool")
        _ensure_shape_tuple(self.shapes)
        _ensure_quality_tuple(self.qualities)
        if self.box is not None and not isinstance(self.box, BoxType):
            raise ValueError(f"非法 ConditionRule.box：{self.box!r}")
        if self.buff is not None and not isinstance(self.buff, FieldBuff):
            raise ValueError(f"非法 ConditionRule.buff：{self.buff!r}")
        _ensure_non_negative_int("ConditionRule.threshold", self.threshold)

        if self.kind is ConditionKind.SHAPE_EXISTS:
            self._ensure_only("shapes")
        elif self.kind is ConditionKind.QUALITY_EXISTS:
            self._ensure_only("qualities")
        elif self.kind is ConditionKind.BOX_IS:
            self._ensure_only("box")
        elif self.kind is ConditionKind.BUFF_IS:
            self._ensure_only("buff")
        elif self.kind in (
            ConditionKind.SYSTEM_ESTIMATE_ABOVE,
            ConditionKind.TOTAL_CELLS_ABOVE,
        ):
            self._ensure_only("threshold")

    def _ensure_only(self, allowed: str) -> None:
        empty_values: dict[str, bool] = {
            "shapes": len(self.shapes) == 0,
            "qualities": len(self.qualities) == 0,
            "box": self.box is None,
            "buff": self.buff is None,
            "threshold": self.threshold == 0,
        }
        for name, is_empty in empty_values.items():
            if name != allowed and not is_empty:
                raise ValueError(
                    f"ConditionRule(kind={self.kind.value}) 不允许设置 {name}"
                )


@dataclass(frozen=True, slots=True)
class InstrumentPolicy:
    """每回合道具策略；一个回合最多使用一件，按分支顺序取第一个本局未用项。"""

    mode: InstrumentPolicyMode
    primary_order: tuple[InstrumentId, ...] = ()
    fallback_order: tuple[InstrumentId, ...] = ()
    conditions: tuple[ConditionRule, ...] = ()
    combinator: ConditionCombinator = ConditionCombinator.ALL

    def __post_init__(self) -> None:
        if not isinstance(self.mode, InstrumentPolicyMode):
            raise ValueError(f"非法 InstrumentPolicy.mode：{self.mode!r}")
        _ensure_instrument_tuple("primary_order", self.primary_order)
        _ensure_instrument_tuple("fallback_order", self.fallback_order)
        if not isinstance(self.conditions, tuple):
            raise ValueError("InstrumentPolicy.conditions 必须是 tuple")
        for condition in self.conditions:
            if not isinstance(condition, ConditionRule):
                raise ValueError("InstrumentPolicy.conditions 元素必须是 ConditionRule")
        if len(self.conditions) > 3:
            raise ValueError("每回合条件最多 3 条")
        if not isinstance(self.combinator, ConditionCombinator):
            raise ValueError(f"非法 combinator：{self.combinator!r}")

        if self.mode is InstrumentPolicyMode.NONE:
            if self.primary_order or self.fallback_order or self.conditions:
                raise ValueError("NONE 策略不能配置道具或条件")
            if self.combinator is not ConditionCombinator.ALL:
                raise ValueError("NONE 策略的 combinator 必须为 ALL")
        elif self.mode is InstrumentPolicyMode.DIRECT:
            if not self.primary_order:
                raise ValueError("DIRECT 策略的 primary_order 不能为空")
            if self.fallback_order or self.conditions:
                raise ValueError("DIRECT 策略不能配置 fallback_order/conditions")
            if self.combinator is not ConditionCombinator.ALL:
                raise ValueError("DIRECT 策略的 combinator 必须为 ALL")
        else:
            if not self.primary_order and not self.fallback_order:
                raise ValueError("CONDITIONAL 策略至少需要一个主选或候补道具")


def no_instrument() -> InstrumentPolicy:
    """返回“不使用道具”的回合策略。"""
    return InstrumentPolicy(mode=InstrumentPolicyMode.NONE)


def direct_instrument(primary_order: Sequence[InstrumentId]) -> InstrumentPolicy:
    """返回“直接按顺序使用”的回合策略。"""
    return InstrumentPolicy(
        mode=InstrumentPolicyMode.DIRECT,
        primary_order=tuple(primary_order),
    )


def conditional_instrument(
    *,
    conditions: Sequence[ConditionRule],
    primary_order: Sequence[InstrumentId],
    fallback_order: Sequence[InstrumentId] = (),
    combinator: ConditionCombinator = ConditionCombinator.ALL,
) -> InstrumentPolicy:
    """返回“条件使用”的回合策略；不满足时走 fallback（可为空）。"""
    return InstrumentPolicy(
        mode=InstrumentPolicyMode.CONDITIONAL,
        primary_order=tuple(primary_order),
        fallback_order=tuple(fallback_order),
        conditions=tuple(conditions),
        combinator=combinator,
    )


@dataclass(frozen=True, slots=True)
class RunConfig:
    """一次运行的完整只读配置（运行中 UI 修改不应改变本对象）。"""

    venue: Venue
    assistant: AssistantRole
    instrument_group: InstrumentGroup
    budget_rule: BudgetRule
    round_instrument_policies: tuple[InstrumentPolicy, ...]
    exit_strategy: ExitStrategy
    round_exit_thresholds: tuple[int, ...]
    valuation_model_id: str = "single_cell_average"
    valuation_config: str = "standard"
    bidding_model_id: str = "simple_linear"
    report_check_enabled: bool = False
    required_min_assets: int = 0
    max_games: int = 0
    timing: TimingConfig = field(default_factory=TimingConfig)
    provenance: RunProvenance | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.venue, Venue):
            raise ValueError(f"非法 venue：{self.venue!r}")
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 assistant：{self.assistant!r}")
        if not isinstance(self.instrument_group, InstrumentGroup):
            raise ValueError(f"非法 instrument_group：{self.instrument_group!r}")
        if not isinstance(self.budget_rule, BudgetRule):
            raise ValueError("budget_rule 必须是 BudgetRule")
        if not isinstance(self.round_instrument_policies, tuple):
            raise ValueError("round_instrument_policies 必须是 tuple")
        if len(self.round_instrument_policies) != MAX_ROUND:
            raise ValueError(
                f"round_instrument_policies 必须包含 {MAX_ROUND} 个回合"
            )
        for index, policy in enumerate(self.round_instrument_policies):
            if not isinstance(policy, InstrumentPolicy):
                raise ValueError(f"round_instrument_policies[{index}] 必须是 InstrumentPolicy")
            for instrument in policy.primary_order + policy.fallback_order:
                if instrument not in self.instrument_group.instruments:
                    raise ValueError(
                        f"round_instrument_policies[{index}] 的 {instrument.value} "
                        f"不属于 {self.instrument_group.value}"
                    )
        if self.round_instrument_policies[-1].mode is not InstrumentPolicyMode.NONE:
            raise ValueError("第 6 回合不允许使用道具，round_instrument_policies[5] 必须为 NONE")
        if not isinstance(self.exit_strategy, ExitStrategy):
            raise ValueError(f"非法 exit_strategy：{self.exit_strategy!r}")
        if not isinstance(self.round_exit_thresholds, tuple):
            raise ValueError("round_exit_thresholds 必须是 tuple")
        if len(self.round_exit_thresholds) != MAX_ROUND:
            raise ValueError(
                f"round_exit_thresholds 必须包含 {MAX_ROUND} 个回合"
            )
        for threshold in self.round_exit_thresholds:
            _ensure_non_negative_int("round_exit_thresholds 元素", threshold)
        _ensure_nonempty_str("valuation_model_id", self.valuation_model_id)
        _ensure_nonempty_str("valuation_config", self.valuation_config)
        _ensure_nonempty_str("bidding_model_id", self.bidding_model_id)
        if not isinstance(self.report_check_enabled, bool):
            raise ValueError("report_check_enabled 必须是 bool")
        _ensure_non_negative_int("required_min_assets", self.required_min_assets)
        _ensure_non_negative_int("max_games", self.max_games)
        if not isinstance(self.timing, TimingConfig):
            raise ValueError("timing 必须是 TimingConfig")
        if self.provenance is not None:
            if not isinstance(self.provenance, RunProvenance):
                raise ValueError("provenance 必须是 RunProvenance 或 None")
            if (
                self.provenance.valuation_model.model_id
                != self.valuation_model_id
            ):
                raise ValueError(
                    "provenance.valuation_model.model_id 必须等于 valuation_model_id"
                )
            if (
                self.provenance.valuation_model.config_name
                != self.valuation_config
            ):
                raise ValueError(
                    "provenance.valuation_model.config_name 必须等于 valuation_config"
                )
            if self.provenance.bidding_model.model_id != self.bidding_model_id:
                raise ValueError(
                    "provenance.bidding_model.model_id 必须等于 bidding_model_id"
                )
            if (
                self.bidding_model_id == "simple_linear"
                and self.provenance.bidding_model.config_name != ""
            ):
                raise ValueError(
                    "simple_linear 没有命名配置档，"
                    "provenance.bidding_model.config_name 必须为空串"
                )
            valuation_parameters: dict[str, ModelParameter] = {
                parameter.name: parameter
                for parameter in self.provenance.valuation_model.parameters
            }
            cross_checks: tuple[tuple[str, str], ...] = (
                ("weights_digest", self.provenance.weights_digest),
                ("calibration_version", self.provenance.calibration_version),
            )
            for parameter_name, expected_value in cross_checks:
                parameter: ModelParameter | None = valuation_parameters.get(
                    parameter_name
                )
                if (
                    self.valuation_model_id == "single_cell_average"
                    and parameter is None
                ):
                    raise ValueError(
                        "single_cell_average 的 provenance.valuation_model "
                        f"缺少参数 {parameter_name}"
                    )
                if parameter is not None and (
                    parameter.kind is not ParameterKind.STRING
                    or parameter.string_value != expected_value
                ):
                    raise ValueError(
                        f"provenance.{parameter_name} 与 valuation_model 快照的"
                        f"同名参数不一致"
                    )

@dataclass(frozen=True, slots=True)
class RunRequest:
    """UI/runner 提交给中枢的一次运行请求。"""

    run_id: str
    config: RunConfig
    confirm_pending_clear: bool = False

    def __post_init__(self) -> None:
        _ensure_nonempty_str("RunRequest.run_id", self.run_id)
        if not isinstance(self.config, RunConfig):
            raise ValueError("RunRequest.config 必须是 RunConfig")
        if not isinstance(self.confirm_pending_clear, bool):
            raise ValueError("RunRequest.confirm_pending_clear 必须是 bool")


def _ensure_shape_tuple(value: tuple[GridShape, ...]) -> None:
    if not isinstance(value, tuple):
        raise ValueError("ConditionRule.shapes 必须是 tuple")
    for shape in value:
        if not isinstance(shape, GridShape):
            raise ValueError("ConditionRule.shapes 元素必须是 GridShape")
    if len(set(value)) != len(value):
        raise ValueError("ConditionRule.shapes 不能重复")


def _ensure_quality_tuple(value: tuple[Quality, ...]) -> None:
    if not isinstance(value, tuple):
        raise ValueError("ConditionRule.qualities 必须是 tuple")
    for quality in value:
        if not isinstance(quality, Quality):
            raise ValueError("ConditionRule.qualities 元素必须是 Quality")
        if quality is Quality.UNKNOWN:
            raise ValueError("ConditionRule.qualities 不能包含 UNKNOWN")
    if len(set(value)) != len(value):
        raise ValueError("ConditionRule.qualities 不能重复")


def _ensure_instrument_tuple(name: str, value: tuple[InstrumentId, ...]) -> None:
    if not isinstance(value, tuple):
        raise ValueError(f"{name} 必须是 tuple")
    for instrument in value:
        if not isinstance(instrument, InstrumentId):
            raise ValueError(f"{name} 元素必须是 InstrumentId")
    if len(set(value)) != len(value):
        raise ValueError(f"{name} 不能包含重复仪器")


def _ensure_nonempty_str(name: str, value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须是非空 str：{value!r}")


def _ensure_positive_float(name: str, value: float) -> None:
    if not isinstance(value, float) or not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} 必须是有限正 float：{value!r}")


def _ensure_non_negative_float(name: str, value: float) -> None:
    if not isinstance(value, float) or not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{name} 必须是非负有限 float：{value!r}")


def _ensure_non_negative_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} 必须是非负 int：{value!r}")


def _ensure_positive_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{name} 必须是正整数：{value!r}")
