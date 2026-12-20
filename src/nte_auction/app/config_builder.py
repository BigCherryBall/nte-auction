"""界面草稿 → 不可变 ``RunConfig`` 的显式适配与校验（不依赖 Qt）。

映射口径（与评审确认一致）：
- ``budget_ratio = 出价修正系数（%） / 100``，范围 -50..50；
- ``budget_offset = 出价修正值``，范围 -500000..500000；
- 特别关注藏品六项按稳定 ``item_id`` 进入
  ``BudgetRule.special_item_budget_adjustments``，只在金额非零时写入；
- 出价模型高级参数只映射 ``SimpleLinearSettings``，不包含任何公共预算；
- 六回合道具策略、退出阈值、举报开关、模型/场地/角色/仪器组直接固化。

所有错误以 ``ConfigBuildError``（可含多条 ``FieldError``）返回，中文可定位，
不静默截断、不自动修正用户数值。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from nte_auction.agent.layout import CALIBRATION_VERSION
from nte_auction.domain.config import (
    InstrumentPolicy,
    RunConfig,
    TimingConfig,
    no_instrument,
)
from nte_auction.domain.enums import (
    ExitStrategy,
    InstrumentGroup,
    InstrumentPolicyMode,
    Venue,
)
from nte_auction.models.bidding import AssistantRole, BudgetRule
from nte_auction.models.bidding.simple_linear import SimpleLinearSettings
from nte_auction.models.contracts import MAX_ROUND

from .assembly import ModelAssembly, assemble_models
from .budget import special_budget_items
from .model_catalog import ModelCatalog, ModelCatalogError
from .version import APP_VERSION

_MAX_BUDGET_OFFSET_ABS: int = 500_000
_MAX_BUDGET_RATIO_PERCENT: float = 50.0


@dataclass(frozen=True, slots=True)
class FieldError:
    """一条可定位的表单/配置错误；``field`` 是稳定字段键，``message`` 面向用户。"""

    field: str
    message: str


class ConfigBuildError(ValueError):
    """草稿无法构成合法 ``RunConfig``；``errors`` 至少一条。"""

    errors: tuple[FieldError, ...]

    def __init__(self, errors: tuple[FieldError, ...]) -> None:
        if not errors:
            raise ValueError("ConfigBuildError 至少需要一条 FieldError")
        self.errors = errors
        super().__init__("；".join(error.message for error in errors))


@dataclass(frozen=True, slots=True)
class BiddingSettingsDraft:
    """简单线性出价模型 11 项高级参数的界面草稿（全部取自控件值）。"""

    exit_small_grid_max: int
    exit_low_mean_max: int
    exit_street_premium: int
    exit_unknown_ratio: float
    dark_bid_percentages: tuple[int, ...]
    opening_h_ratios: tuple[float, ...]
    opening_h_probabilities: tuple[float, ...]
    opponent_scenario_probabilities: tuple[float, ...]
    first_raise_ratio: float
    high_extra_raise_ratio: float
    trend_weight: float

    @classmethod
    def from_settings(cls, settings: SimpleLinearSettings) -> BiddingSettingsDraft:
        """用目录默认设置初始化草稿；界面打开时使用，避免复制默认常量。"""
        if not isinstance(settings, SimpleLinearSettings):
            raise TypeError("settings 必须是 SimpleLinearSettings")
        return cls(
            exit_small_grid_max=settings.exit_small_grid_max,
            exit_low_mean_max=settings.exit_low_mean_max,
            exit_street_premium=settings.exit_street_premium,
            exit_unknown_ratio=settings.exit_unknown_ratio,
            dark_bid_percentages=settings.dark_bid_percentages,
            opening_h_ratios=settings.opening_h_ratios,
            opening_h_probabilities=settings.opening_h_probabilities,
            opponent_scenario_probabilities=settings.opponent_scenario_probabilities,
            first_raise_ratio=settings.first_raise_ratio,
            high_extra_raise_ratio=settings.high_extra_raise_ratio,
            trend_weight=settings.trend_weight,
        )


@dataclass(frozen=True, slots=True)
class SpecialItemBudget:
    """一项特别关注藏品预算（item_id 为图鉴稳定编号，amount 为 0 表示不修正）。"""

    item_id: int
    amount: int


@dataclass(frozen=True, slots=True)
class RunConfigDraft:
    """一次“开始拍卖”提交的完整界面草稿；构造 ``RunConfig`` 前仍须校验。"""

    venue: Venue
    assistant: AssistantRole
    instrument_group: InstrumentGroup
    valuation_model_id: str
    valuation_config: str
    bidding_model_id: str
    budget_ratio_percent: float
    budget_offset: int
    special_item_budgets: tuple[SpecialItemBudget, ...]
    round_instrument_policies: tuple[InstrumentPolicy, ...]
    exit_strategy: ExitStrategy
    round_exit_thresholds: tuple[int, ...]
    report_check_enabled: bool
    bidding_settings: BiddingSettingsDraft
    max_games: int = 0
    required_min_assets: int = 0


@dataclass(frozen=True, slots=True)
class BuiltRun:
    """校验通过后的不可变配置、实际模型与溯源；P7 可复用同一组模型。"""

    config: RunConfig
    assembly: ModelAssembly


_BIDDING_FIELD_LABELS: dict[str, str] = {
    "exit_small_grid_max": "退出建议：小格阈值",
    "exit_low_mean_max": "退出建议：低均价阈值",
    "exit_street_premium": "退出建议：街头溢价",
    "exit_unknown_ratio": "退出建议：未知比例",
    "dark_bid_percentages": "天黑了各回合比例",
    "opening_h_ratios": "R1 对手 H 三档比例",
    "opening_h_probabilities": "R1 对手 H 三档概率",
    "opponent_scenario_probabilities": "R2+ 对手 H 三档概率",
    "first_raise_ratio": "仅一次历史出价时的加价比例",
    "high_extra_raise_ratio": "高场景额外加价比例",
    "trend_weight": "趋势外推权重",
}


def _is_plain_int(value: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_float(value: float) -> bool:
    return isinstance(value, float) and math.isfinite(value)


def _error(errors: list[FieldError], field: str, message: str) -> None:
    errors.append(FieldError(field=field, message=message))


def build_bidding_settings(draft: BiddingSettingsDraft) -> SimpleLinearSettings:
    """校验并构造 ``SimpleLinearSettings``；失败抛带字段定位的 ``ConfigBuildError``。"""
    if not isinstance(draft, BiddingSettingsDraft):
        raise ConfigBuildError(
            (FieldError("bidding_settings", "出价模型高级参数草稿类型非法"),)
        )
    errors: list[FieldError] = []
    labels: dict[str, str] = _BIDDING_FIELD_LABELS

    for field_name, value in (
        ("exit_small_grid_max", draft.exit_small_grid_max),
        ("exit_low_mean_max", draft.exit_low_mean_max),
        ("exit_street_premium", draft.exit_street_premium),
    ):
        if not _is_plain_int(value) or value < 0:
            _error(
                errors,
                field_name,
                f"“{labels[field_name]}”必须是非负整数（当前：{value!r}）",
            )

    if not _is_finite_float(draft.exit_unknown_ratio) or not (
        0.0 <= draft.exit_unknown_ratio <= 1.0
    ):
        _error(
            errors,
            "exit_unknown_ratio",
            f"“{labels['exit_unknown_ratio']}”必须是 0~1 的有限小数",
        )

    _validate_dark_percentages(draft.dark_bid_percentages, errors, labels)
    _validate_ratios(draft.opening_h_ratios, errors, labels)
    _validate_probabilities(
        draft.opening_h_probabilities,
        "opening_h_probabilities",
        errors,
        labels,
    )
    _validate_probabilities(
        draft.opponent_scenario_probabilities,
        "opponent_scenario_probabilities",
        errors,
        labels,
    )
    for field_name, value in (
        ("first_raise_ratio", draft.first_raise_ratio),
        ("high_extra_raise_ratio", draft.high_extra_raise_ratio),
        ("trend_weight", draft.trend_weight),
    ):
        if not _is_finite_float(value) or value < 0.0:
            _error(
                errors,
                field_name,
                f"“{labels[field_name]}”必须是非负有限小数",
            )
    if errors:
        raise ConfigBuildError(tuple(errors))

    try:
        return SimpleLinearSettings(
            exit_small_grid_max=draft.exit_small_grid_max,
            exit_low_mean_max=draft.exit_low_mean_max,
            exit_street_premium=draft.exit_street_premium,
            exit_unknown_ratio=draft.exit_unknown_ratio,
            dark_bid_percentages=draft.dark_bid_percentages,
            opening_h_ratios=draft.opening_h_ratios,
            opening_h_probabilities=draft.opening_h_probabilities,
            opponent_scenario_probabilities=draft.opponent_scenario_probabilities,
            first_raise_ratio=draft.first_raise_ratio,
            high_extra_raise_ratio=draft.high_extra_raise_ratio,
            trend_weight=draft.trend_weight,
        )
    except ValueError as exc:
        raise ConfigBuildError(
            (FieldError("bidding_settings", f"出价模型高级参数非法：{exc}"),)
        ) from exc


def _validate_dark_percentages(
    values: tuple[int, ...],
    errors: list[FieldError],
    labels: dict[str, str],
) -> None:
    field_name: str = "dark_bid_percentages"
    if not isinstance(values, tuple) or len(values) != MAX_ROUND:
        _error(
            errors,
            field_name,
            f"“{labels[field_name]}”必须包含 {MAX_ROUND} 个整数",
        )
        return
    for index, value in enumerate(values, start=1):
        if not _is_plain_int(value) or not 1 <= value <= 100:
            _error(
                errors,
                field_name,
                f"“{labels[field_name]}”R{index} 必须是 1~100 的整数",
            )


def _validate_ratios(
    values: tuple[float, ...],
    errors: list[FieldError],
    labels: dict[str, str],
) -> None:
    field_name: str = "opening_h_ratios"
    if not isinstance(values, tuple) or len(values) != 3:
        _error(
            errors,
            field_name,
            f"“{labels[field_name]}”必须包含 3 个小数",
        )
        return
    previous: float = 0.0
    for index, value in enumerate(values, start=1):
        if not _is_finite_float(value) or value < 0.0:
            _error(
                errors,
                field_name,
                f"“{labels[field_name]}”第 {index} 档必须是非负有限小数",
            )
            continue
        if value < previous:
            _error(
                errors,
                field_name,
                f"“{labels[field_name]}”必须按低到高非递减",
            )
        previous = value


def _validate_probabilities(
    values: tuple[float, ...],
    field_name: str,
    errors: list[FieldError],
    labels: dict[str, str],
) -> None:
    if not isinstance(values, tuple) or len(values) != 3:
        _error(
            errors,
            field_name,
            f"“{labels[field_name]}”必须包含 3 个概率",
        )
        return
    total: float = 0.0
    valid: bool = True
    for index, value in enumerate(values, start=1):
        if not _is_finite_float(value) or not 0.0 < value <= 1.0:
            _error(
                errors,
                field_name,
                f"“{labels[field_name]}”第 {index} 档必须在 (0, 1] 内",
            )
            valid = False
            continue
        total += value
    if valid and abs(total - 1.0) > 1e-9:
        _error(
            errors,
            field_name,
            f"“{labels[field_name]}”三档概率之和必须为 1（当前 {total:g}）",
        )


def build_run_config(
    draft: RunConfigDraft,
    *,
    catalog: ModelCatalog,
    app_version: str = APP_VERSION,
    layout_version: str = CALIBRATION_VERSION,
) -> BuiltRun:
    """校验整份草稿并生成 ``RunConfig`` + 实际模型装配 + ``RunProvenance``。"""
    if not isinstance(draft, RunConfigDraft):
        raise TypeError("draft 必须是 RunConfigDraft")
    if not isinstance(catalog, ModelCatalog):
        raise TypeError("catalog 必须是 ModelCatalog")
    errors: list[FieldError] = []

    if not isinstance(draft.venue, Venue):
        _error(errors, "venue", "必须选择有效场地")
    if not isinstance(draft.assistant, AssistantRole) or (
        draft.assistant is AssistantRole.UNKNOWN
    ):
        _error(errors, "assistant", "必须选择有效角色（不能是“未知”）")
    if not isinstance(draft.instrument_group, InstrumentGroup):
        _error(errors, "instrument_group", "必须选择有效仪器组")
    if not isinstance(draft.exit_strategy, ExitStrategy):
        _error(errors, "exit_strategy", "必须选择有效退出策略")
    if not isinstance(draft.report_check_enabled, bool):
        _error(errors, "report_check_enabled", "逃跑判定开关必须是布尔值")

    ratio: float = draft.budget_ratio_percent
    if not _is_finite_float(ratio) or not (
        -_MAX_BUDGET_RATIO_PERCENT <= ratio <= _MAX_BUDGET_RATIO_PERCENT
    ):
        _error(
            errors,
            "budget_ratio_percent",
            "出价修正系数必须是 -50~50 的有限小数（单位：%）",
        )
    if (
        not _is_plain_int(draft.budget_offset)
        or abs(draft.budget_offset) > _MAX_BUDGET_OFFSET_ABS
    ):
        _error(
            errors,
            "budget_offset",
            "出价修正值必须是 -500000~500000 的整数",
        )

    if not isinstance(draft.valuation_model_id, str) or not isinstance(
        draft.valuation_config, str
    ):
        _error(errors, "valuation_model_id", "估价模型/配置选择非法")
    else:
        try:
            catalog.valuation_config(
                draft.valuation_model_id, draft.valuation_config
            )
        except ModelCatalogError as exc:
            _error(errors, "valuation_model_id", f"估价模型选择非法：{exc}")
    if not isinstance(draft.bidding_model_id, str):
        _error(errors, "bidding_model_id", "出价模型选择非法")
    else:
        try:
            catalog.bidding_model(draft.bidding_model_id)
        except ModelCatalogError as exc:
            _error(errors, "bidding_model_id", f"出价模型选择非法：{exc}")

    adjustments: dict[int, int] = _validate_special_budgets(
        draft.special_item_budgets, catalog, errors
    )
    _validate_round_policies(draft, errors)
    _validate_exit_thresholds(draft.round_exit_thresholds, errors)
    if not _is_plain_int(draft.max_games) or draft.max_games < 0:
        _error(errors, "max_games", "最多连续局数必须是非负整数（0 = 不限）")
    if not _is_plain_int(draft.required_min_assets) or draft.required_min_assets < 0:
        _error(errors, "required_min_assets", "最低资产要求必须是非负整数")

    try:
        settings: SimpleLinearSettings = build_bidding_settings(
            draft.bidding_settings
        )
    except ConfigBuildError as exc:
        errors.extend(exc.errors)
        settings = SimpleLinearSettings()

    if errors:
        raise ConfigBuildError(tuple(errors))

    # 到这里枚举/范围/模型选择均已校验；出错只能是装配资源或内部约束。
    try:
        budget_rule: BudgetRule = BudgetRule(
            budget_ratio=(
                0.0 if ratio == 0.0 else ratio / 100.0
            ),
            budget_offset=draft.budget_offset,
            special_item_budget_adjustments=adjustments,
        )
        assembly: ModelAssembly = assemble_models(
            catalog,
            valuation_model_id=draft.valuation_model_id,
            valuation_config=draft.valuation_config,
            bidding_model_id=draft.bidding_model_id,
            bidding_settings=settings,
            app_version=app_version,
            layout_version=layout_version,
        )
        config: RunConfig = RunConfig(
            venue=draft.venue,
            assistant=draft.assistant,
            instrument_group=draft.instrument_group,
            budget_rule=budget_rule,
            round_instrument_policies=draft.round_instrument_policies,
            exit_strategy=draft.exit_strategy,
            round_exit_thresholds=draft.round_exit_thresholds,
            valuation_model_id=draft.valuation_model_id,
            valuation_config=draft.valuation_config,
            bidding_model_id=draft.bidding_model_id,
            report_check_enabled=draft.report_check_enabled,
            required_min_assets=draft.required_min_assets,
            max_games=draft.max_games,
            timing=TimingConfig(),
            provenance=assembly.provenance,
        )
    except (ModelCatalogError, ValueError) as exc:
        raise ConfigBuildError(
            (FieldError("run_config", f"模型装配或运行配置校验失败：{exc}"),)
        ) from exc
    return BuiltRun(config=config, assembly=assembly)


def _validate_special_budgets(
    budgets: tuple[SpecialItemBudget, ...],
    catalog: ModelCatalog,
    errors: list[FieldError],
) -> dict[int, int]:
    if not isinstance(budgets, tuple):
        _error(errors, "special_item_budgets", "特别关注藏品预算必须是条目元组")
        return {}
    try:
        options = special_budget_items(catalog.catalog)
    except ValueError as exc:
        _error(errors, "special_item_budgets", f"特别关注藏品清单不可用：{exc}")
        return {}
    limits: dict[int, int] = {item.item_id: item.maximum for item in options}
    labels: dict[int, str] = {item.item_id: item.name for item in options}
    seen: set[int] = set()
    adjustments: dict[int, int] = {}
    for entry in budgets:
        if not isinstance(entry, SpecialItemBudget):
            _error(errors, "special_item_budgets", "特别关注藏品预算条目类型非法")
            continue
        if not _is_plain_int(entry.item_id) or entry.item_id not in limits:
            _error(
                errors,
                "special_item_budgets",
                f"特别关注藏品 item_id={entry.item_id!r} 不在已确认的六项清单内",
            )
            continue
        if entry.item_id in seen:
            _error(
                errors,
                "special_item_budgets",
                f"特别关注藏品 {labels[entry.item_id]} 重复配置",
            )
            continue
        seen.add(entry.item_id)
        amount: int = entry.amount
        if not _is_plain_int(amount) or not 0 <= amount <= limits[entry.item_id]:
            _error(
                errors,
                "special_item_budgets",
                f"“{labels[entry.item_id]}”预算必须是 0~{limits[entry.item_id]:,} 的整数",
            )
            continue
        if amount != 0:
            adjustments[entry.item_id] = amount
    return adjustments


def _validate_round_policies(draft: RunConfigDraft, errors: list[FieldError]) -> None:
    policies: tuple[InstrumentPolicy, ...] = draft.round_instrument_policies
    if not isinstance(policies, tuple) or len(policies) != MAX_ROUND:
        _error(
            errors,
            "round_instrument_policies",
            f"道具策略必须包含 R1~R6 共 {MAX_ROUND} 个回合",
        )
        return
    for index, policy in enumerate(policies, start=1):
        if not isinstance(policy, InstrumentPolicy):
            _error(
                errors,
                "round_instrument_policies",
                f"R{index} 道具策略类型非法",
            )
            continue
        if index == MAX_ROUND and policy.mode is not InstrumentPolicyMode.NONE:
            _error(
                errors,
                "round_instrument_policies",
                "第 6 回合不允许使用道具",
            )
        if not isinstance(draft.instrument_group, InstrumentGroup):
            continue
        for instrument in policy.primary_order + policy.fallback_order:
            if instrument not in draft.instrument_group.instruments:
                _error(
                    errors,
                    "round_instrument_policies",
                    f"R{index} 的“{instrument.value}”不属于所选仪器组",
                )
def _validate_exit_thresholds(
    thresholds: tuple[int, ...], errors: list[FieldError]
) -> None:
    if not isinstance(thresholds, tuple) or len(thresholds) != MAX_ROUND:
        _error(
            errors,
            "round_exit_thresholds",
            f"退出阈值必须包含 R1~R6 共 {MAX_ROUND} 个数值",
        )
        return
    for index, threshold in enumerate(thresholds, start=1):
        if not _is_plain_int(threshold) or threshold < 0:
            _error(
                errors,
                "round_exit_thresholds",
                f"R{index} 退出阈值必须是非负整数（0 = 不设限）",
            )


def default_round_policies() -> tuple[InstrumentPolicy, ...]:
    """六个回合均不使用道具的默认策略（供界面初始化与测试夹具复用）。"""
    return tuple(no_instrument() for _ in range(MAX_ROUND))
