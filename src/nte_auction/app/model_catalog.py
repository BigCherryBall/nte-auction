"""显式模型目录：P6 唯一允许界面选择的估价/出价模型及配置档。

第一版只登记当前确定的两套模型，不做通用反射表单：
- 估价：``single_cell_average``，配置档来自资源目录（standard 默认）；
- 出价：``simple_linear``，高级参数为 ``SimpleLinearSettings`` 的 11 项。

公共预算（出价修正值/系数、特别关注藏品预算）不属于任何模型私有参数，
只在界面公共区域配置并经 ``BiddingModelInput.budget_rule`` 注入。
"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.bidding.simple_linear import (
    SimpleLinearBiddingModel,
    SimpleLinearSettings,
)
from nte_auction.models.catalog import JsonCatalog
from nte_auction.models.valuation.config import (
    DEFAULT_CONFIG_NAME,
    ValuationConfig,
    load_valuation_configs,
)
from nte_auction.models.valuation.single_cell_average import (
    SingleCellAverageModel,
    WeightTable,
)

VALUATION_MODEL_ID: str = "single_cell_average"
BIDDING_MODEL_ID: str = "simple_linear"

_CONFIG_ORDER: tuple[str, ...] = (
    DEFAULT_CONFIG_NAME,
    "conservative",
    "aggressive",
)


class ModelCatalogError(ValueError):
    """界面选择不在显式模型目录内，或目录资源不完整。"""


@dataclass(frozen=True, slots=True)
class ValuationConfigOption:
    name: str
    display_name: str
    description: str
    config: ValuationConfig
    is_default: bool


@dataclass(frozen=True, slots=True)
class ValuationModelInfo:
    model_id: str
    display_name: str
    description: str
    configs: tuple[ValuationConfigOption, ...]

    @property
    def default_config_name(self) -> str:
        for option in self.configs:
            if option.is_default:
                return option.name
        return self.configs[0].name


@dataclass(frozen=True, slots=True)
class BiddingModelInfo:
    model_id: str
    display_name: str
    description: str
    default_settings: SimpleLinearSettings


@dataclass(frozen=True, slots=True)
class ModelCatalog:
    """已加载资源与显式模型目录；构造后只读，可跨 UI/装配层共享。"""

    catalog: JsonCatalog
    weights: WeightTable
    valuation_models: tuple[ValuationModelInfo, ...]
    bidding_models: tuple[BiddingModelInfo, ...]

    @classmethod
    def load_default(cls) -> ModelCatalog:
        catalog: JsonCatalog = JsonCatalog.load_default()
        weights: WeightTable = WeightTable.load_default()
        raw_configs: dict[str, ValuationConfig] = load_valuation_configs()
        if DEFAULT_CONFIG_NAME not in raw_configs:
            raise ModelCatalogError(
                f"估价模型配置缺少默认档 {DEFAULT_CONFIG_NAME!r}，无法装配"
            )
        ordered_names: list[str] = [
            name for name in _CONFIG_ORDER if name in raw_configs
        ]
        ordered_names.extend(
            sorted(name for name in raw_configs if name not in _CONFIG_ORDER)
        )
        config_options: tuple[ValuationConfigOption, ...] = tuple(
            ValuationConfigOption(
                name=name,
                display_name=raw_configs[name].display_name,
                description=raw_configs[name].description,
                config=raw_configs[name],
                is_default=name == DEFAULT_CONFIG_NAME,
            )
            for name in ordered_names
        )
        valuation: ValuationModelInfo = ValuationModelInfo(
            model_id=VALUATION_MODEL_ID,
            display_name="单格均价基线模型",
            description=(
                "所见即所得的轻量基线：按已见藏品的加权单格均价外推隐藏格，"
                "并用公开情报修正，输出本局总价值分布。预算口径“预估价”取该分布"
                "的均值 mean；配置档只改变报告统计量，不改变分布。仅适配金色加倍。"
            ),
            configs=config_options,
        )
        bidding: BiddingModelInfo = BiddingModelInfo(
            model_id=BIDDING_MODEL_ID,
            display_name="线性出价模型 simple_linear",
            description=(
                "按公共预算与特别关注藏品预算计算预算上限，结合“天黑了”固定比例、"
                "对手历史出价 H 三档情景，以及拿下/黏人/观望/装糖等目的给出报价和"
                "退出建议。公共预算不在此模型的私有参数内重复配置。"
            ),
            default_settings=SimpleLinearSettings(),
        )
        return cls(
            catalog=catalog,
            weights=weights,
            valuation_models=(valuation,),
            bidding_models=(bidding,),
        )

    def valuation_model(self, model_id: str) -> ValuationModelInfo:
        for info in self.valuation_models:
            if info.model_id == model_id:
                return info
        raise ModelCatalogError(f"未知的估价模型：{model_id!r}")

    def valuation_config(self, model_id: str, config_name: str) -> ValuationConfigOption:
        info: ValuationModelInfo = self.valuation_model(model_id)
        for option in info.configs:
            if option.name == config_name:
                return option
        raise ModelCatalogError(
            f"估价模型 {model_id!r} 没有配置档 {config_name!r}"
        )

    def bidding_model(self, model_id: str) -> BiddingModelInfo:
        for info in self.bidding_models:
            if info.model_id == model_id:
                return info
        raise ModelCatalogError(f"未知的出价模型：{model_id!r}")

    def build_valuation_model(
        self, model_id: str, config_name: str
    ) -> SingleCellAverageModel:
        """按显式选择构造实际估价模型；参数/配置/权重来自本目录已加载资源。"""
        self.valuation_config(model_id, config_name)
        if model_id != VALUATION_MODEL_ID:
            raise ModelCatalogError(f"不支持构造估价模型：{model_id!r}")
        return SingleCellAverageModel(
            catalog=self.catalog,
            weights=self.weights,
            config_name=config_name,
        )

    def build_bidding_model(
        self, model_id: str, settings: SimpleLinearSettings
    ) -> SimpleLinearBiddingModel:
        """按显式选择与已校验设置构造实际出价模型。"""
        self.bidding_model(model_id)
        if model_id != BIDDING_MODEL_ID:
            raise ModelCatalogError(f"不支持构造出价模型：{model_id!r}")
        if not isinstance(settings, SimpleLinearSettings):
            raise ModelCatalogError("settings 必须是 SimpleLinearSettings")
        return SimpleLinearBiddingModel(settings=settings)
