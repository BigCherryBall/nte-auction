"""P6 桌面应用的无 Qt 装配：路径、模型目录、历史库与历史查询服务。

P7 会在此/入口层继续装配真实眼睛、手、会话工厂与运行期动作账本；P6 只装配
离线可用的部分，自动拍卖使用 ``AutoRunWorker`` 的“未接线”默认工厂。
"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.storage import SqliteGameStore

from .history import FilterOption, HistoryFilterOptions, HistoryService
from .model_catalog import ModelCatalog
from .paths import ApplicationPaths


@dataclass(slots=True)
class AppServices:
    """入口创建、窗口消费并在退出时释放的离线服务集合。"""

    paths: ApplicationPaths
    catalog: ModelCatalog
    store: SqliteGameStore
    history: HistoryService
    history_options: HistoryFilterOptions

    def close(self) -> None:
        """关闭历史库连接；幂等。"""
        self.store.close()


def build_history_options(catalog: ModelCatalog) -> HistoryFilterOptions:
    """把显式模型目录转成历史筛选下拉项（包含当前已知模型/配置档）。"""
    if not isinstance(catalog, ModelCatalog):
        raise TypeError("catalog 必须是 ModelCatalog")
    valuation_models: list[FilterOption] = []
    configs: list[FilterOption] = []
    seen_configs: set[str] = set()
    for info in catalog.valuation_models:
        valuation_models.append(
            FilterOption(
                value=info.model_id,
                label=f"{info.display_name}（{info.model_id}）",
            )
        )
        for option in info.configs:
            if option.name in seen_configs:
                continue
            seen_configs.add(option.name)
            configs.append(
                FilterOption(
                    value=option.name,
                    label=f"{option.display_name}（{option.name}）",
                )
            )
    bidding_models: list[FilterOption] = [
        FilterOption(
            value=info.model_id,
            label=f"{info.display_name}（{info.model_id}）",
        )
        for info in catalog.bidding_models
    ]
    return HistoryFilterOptions(
        valuation_models=tuple(valuation_models),
        valuation_configs=tuple(configs),
        bidding_models=tuple(bidding_models),
    )


def build_services(paths: ApplicationPaths) -> AppServices:
    """装配离线服务：加载模型资源、打开/迁移历史库、构造历史查询服务。

    任一步失败都关闭已打开的存储后抛出，由入口显示错误并退出；不会触碰游戏窗口。
    """
    if not isinstance(paths, ApplicationPaths):
        raise TypeError("paths 必须是 ApplicationPaths")
    paths.ensure_directories()
    catalog: ModelCatalog = ModelCatalog.load_default()
    store: SqliteGameStore = SqliteGameStore(paths.database_path)
    try:
        history: HistoryService = HistoryService(store, catalog.catalog)
        options: HistoryFilterOptions = build_history_options(catalog)
    except Exception:
        store.close()
        raise
    return AppServices(
        paths=paths,
        catalog=catalog,
        store=store,
        history=history,
        history_options=options,
    )
