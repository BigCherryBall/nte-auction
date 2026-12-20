"""所有出价模型共用的抽象基类。

出价模型实现 ``forward``（完整输入快照 -> 输出对象）与 ``config_snapshot``
（返回模型装配时生效的只读参数快照），不提供估价模型的 ``config_apply`` /
``config_list`` 配置切换接口；参数通过构造时的只读设置注入。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from nte_auction.models.base import ForwardModel
from nte_auction.models.snapshot import ModelSnapshot

from .contracts import BiddingModelInput, BiddingModelOutput


class BiddingModel(ForwardModel[BiddingModelInput, BiddingModelOutput], ABC):
    """所有出价模型的共用抽象基类（子类实现 ``forward`` 与 ``config_snapshot``）。"""

    @abstractmethod
    def config_snapshot(self) -> ModelSnapshot:
        """返回模型装配时生效的只读参数快照。

        用于 P5 历史库落库与 P6/P7 运行快照，调用方在模型装配完成后、运行/落库前
        读取。实现要求：

        - 快照取自装配时**实际生效**的参数（不是新建的默认值、不是界面草稿）；
        - 只读、不可变；确定性、无副作用、不读屏、不做 IO；
        - 可在任意时刻重复调用，每次可返回新对象，调用方不得依赖对象同一性；
        - 无命名配置档（预制配置）的模型 ``config_name`` 用空串 ``""``；
        - 出价模型仍不提供 ``config_apply`` / ``config_list``。
        """
        raise NotImplementedError
