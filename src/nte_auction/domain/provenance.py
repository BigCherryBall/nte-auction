"""一次运行的回放溯源快照（P5 落库；P6/P7 应用装配提供）。

当前 ``RunConfig`` 已固化用户可见的模型 ID、估价配置名、公共预算与策略；本对象
再记录运行开始时**实际注入模型**的参数快照与资源版本，避免历史记录只能靠当前
代码/资源猜测。所有字段都是必需的非空值：构造 ``RunProvenance`` 即声明“这些
信息已经采集”。没有采集时 ``RunConfig.provenance`` 保持 ``None``（明确未采集），
不得用默认模型参数或猜测版本伪造。

P6 已在 ``app.assembly.assemble_models`` 落实以下装配（P7 会话接线沿用同一组
实际模型与版本；未装配时保持 ``None``）：
- ``bidding_model``：调用出价模型实例的 ``config_snapshot()``（P5 新增的模型
  公共契约），取得实际生效设置；
- ``valuation_model``：由模型目录/装配层构造 ``ModelSnapshot``（模型 ID、配置名、
  实际生效的参数；参数名与值稳定、可比较）；
- 版本/摘要：应用版本、图鉴 schema 与内容摘要、权重内容摘要、校准版本与 UI
  布局版本。摘要算法与取得路径由装配层统一，P5 只原样保存/还原。
"""

from __future__ import annotations

from dataclasses import dataclass

from nte_auction.models.snapshot import ModelSnapshot


@dataclass(frozen=True, slots=True)
class RunProvenance:
    """一次运行实际模型参数与资源版本；挂在 ``RunConfig.provenance`` 上。"""

    app_version: str
    catalog_schema_version: int
    catalog_digest: str
    weights_digest: str
    calibration_version: str
    layout_version: str
    valuation_model: ModelSnapshot
    bidding_model: ModelSnapshot

    def __post_init__(self) -> None:
        for name, value in (
            ("RunProvenance.app_version", self.app_version),
            ("RunProvenance.catalog_digest", self.catalog_digest),
            ("RunProvenance.weights_digest", self.weights_digest),
            ("RunProvenance.calibration_version", self.calibration_version),
            ("RunProvenance.layout_version", self.layout_version),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} 必须是非空 str：{value!r}")
        catalog_version: int = self.catalog_schema_version
        if (
            not isinstance(catalog_version, int)
            or isinstance(catalog_version, bool)
            or catalog_version < 1
        ):
            raise ValueError(
                "RunProvenance.catalog_schema_version 必须是 >=1 的 int："
                f"{catalog_version!r}"
            )
        if not isinstance(self.valuation_model, ModelSnapshot):
            raise ValueError("RunProvenance.valuation_model 必须是 ModelSnapshot")
        if not isinstance(self.bidding_model, ModelSnapshot):
            raise ValueError("RunProvenance.bidding_model 必须是 ModelSnapshot")
