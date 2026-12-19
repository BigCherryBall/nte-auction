"""所有出价模型共用的抽象基类。

出价模型只实现 ``forward``（完整输入快照 -> 输出对象），不提供估价模型的
``config_apply`` / ``config_list`` 配置切换接口；参数通过构造时的只读设置注入。
"""

from __future__ import annotations

from abc import ABC

from nte_auction.models.base import ForwardModel

from .contracts import BiddingModelInput, BiddingModelOutput


class BiddingModel(ForwardModel[BiddingModelInput, BiddingModelOutput], ABC):
    """所有出价模型的共用抽象基类（子类只需实现 ``forward``）。"""
