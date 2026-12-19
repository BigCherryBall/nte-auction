"""模型通用抽象基类。

所有模型都实现 ``ForwardModel.forward``：完整输入快照 -> 输出对象。
可配置的估价模型再继承 ``BaseModel``，额外实现：
- ``config_apply``：按配置名切换开发者预制配置；
- ``config_list``：列出可用配置名（无可用配置返回空列表）。

出价模型不提供配置切换接口，只继承 ``ForwardModel`` 实现 ``forward``。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Generic, TypeVar

ModelInputT = TypeVar("ModelInputT")
ModelOutputT = TypeVar("ModelOutputT")


class ForwardModel(ABC, Generic[ModelInputT, ModelOutputT]):
    """只要求 ``forward`` 的模型抽象基类（出价模型等使用）。"""

    @abstractmethod
    def forward(self, model_input: ModelInputT) -> ModelOutputT:
        raise NotImplementedError


class BaseModel(ForwardModel[ModelInputT, ModelOutputT], ABC):
    """可配置模型（估价模型）的抽象基类。"""

    @abstractmethod
    def config_apply(self, config_name: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def config_list(self) -> list[str]:
        raise NotImplementedError
