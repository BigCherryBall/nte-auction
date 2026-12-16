"""模型通用抽象基类。

估价模型和后续出价模型都实现统一的模型接口：
- ``forward``：完整输入快照 -> 输出对象；
- ``config_apply``：按配置名切换开发者预制配置；
- ``config_list``：列出可用配置名（无可用配置返回空列表）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Generic, TypeVar

ModelInputT = TypeVar("ModelInputT")
ModelOutputT = TypeVar("ModelOutputT")


class BaseModel(ABC, Generic[ModelInputT, ModelOutputT]):
    """所有模型的抽象基类。"""

    @abstractmethod
    def forward(self, model_input: ModelInputT) -> ModelOutputT:
        raise NotImplementedError

    @abstractmethod
    def config_apply(self, config_name: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def config_list(self) -> list[str]:
        raise NotImplementedError
