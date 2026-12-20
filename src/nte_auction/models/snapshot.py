"""模型只读参数快照契约（出价模型公共契约；P5 的 RunProvenance 也用于估价快照）。

快照描述模型**装配时实际生效**的参数，而不是默认值或界面草稿：

- ``ParameterKind``：参数值类型，决定唯一生效的值字段；
- ``ModelParameter``：具名参数，只允许当前 ``kind`` 对应的值字段非默认；
- ``ModelSnapshot``：一个模型的完整只读快照（``model_id`` / ``config_name`` /
  有序 ``parameters``）。

所有类型都是冻结 dataclass + tuple，可安全跨层传递、比较与哈希；构造即校验，
任何非法输入抛 ``ValueError``。本模块不依赖模型实现、不读屏、不做 IO。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum


class ParameterKind(Enum):
    """模型参数的存储类型；与 ``ModelParameter`` 的六个值字段一一对应。"""

    INT = "int"
    FLOAT = "float"
    BOOL = "bool"
    STRING = "string"
    INT_TUPLE = "int_tuple"
    FLOAT_TUPLE = "float_tuple"


@dataclass(frozen=True, slots=True)
class ModelParameter:
    """一个具名、带类型的只读参数。

    ``kind`` 决定唯一有意义的值字段，其余值字段必须保持默认值；同一个参数因此
    只有一种合法表示，存储往返不会出现“等值但字段不同”的歧义。整数不接受
    ``bool``，浮点只接受有限 ``float``（不接受 ``int``），tuple 元素规则相同，
    tuple 可为空。
    """

    name: str
    kind: ParameterKind
    int_value: int = 0
    float_value: float = 0.0
    bool_value: bool = False
    string_value: str = ""
    int_values: tuple[int, ...] = ()
    float_values: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        _ensure_non_empty_str("ModelParameter.name", self.name)
        if not isinstance(self.kind, ParameterKind):
            raise ValueError(f"非法 ModelParameter.kind：{self.kind!r}")
        kind: ParameterKind = self.kind

        # 非当前 kind 的值字段必须严格保持默认值（含类型），避免多余字段。
        if kind is not ParameterKind.INT:
            _ensure_default_int("ModelParameter.int_value", self.int_value)
        if kind is not ParameterKind.FLOAT:
            _ensure_default_float("ModelParameter.float_value", self.float_value)
        if kind is not ParameterKind.BOOL:
            _ensure_default_bool("ModelParameter.bool_value", self.bool_value)
        if kind is not ParameterKind.STRING:
            _ensure_default_str("ModelParameter.string_value", self.string_value)
        if kind is not ParameterKind.INT_TUPLE:
            _ensure_default_int_tuple("ModelParameter.int_values", self.int_values)
        if kind is not ParameterKind.FLOAT_TUPLE:
            _ensure_default_float_tuple(
                "ModelParameter.float_values", self.float_values
            )

        # 当前 kind 的值字段必须类型正确且合法。
        if kind is ParameterKind.INT:
            _ensure_int("ModelParameter.int_value", self.int_value)
        elif kind is ParameterKind.FLOAT:
            _ensure_finite_float("ModelParameter.float_value", self.float_value)
        elif kind is ParameterKind.BOOL:
            _ensure_bool("ModelParameter.bool_value", self.bool_value)
        elif kind is ParameterKind.STRING:
            _ensure_str("ModelParameter.string_value", self.string_value)
        elif kind is ParameterKind.INT_TUPLE:
            _ensure_int_tuple("ModelParameter.int_values", self.int_values)
        elif kind is ParameterKind.FLOAT_TUPLE:
            _ensure_float_tuple("ModelParameter.float_values", self.float_values)
        else:
            raise ValueError(f"非法 ModelParameter.kind：{kind!r}")

    @classmethod
    def from_int(cls, name: str, value: int) -> ModelParameter:
        """构造 INT 参数（拒绝 bool）。"""
        return cls(name=name, kind=ParameterKind.INT, int_value=value)

    @classmethod
    def from_float(cls, name: str, value: float) -> ModelParameter:
        """构造 FLOAT 参数（只接受有限 float，不接受 int/bool）。"""
        return cls(name=name, kind=ParameterKind.FLOAT, float_value=value)

    @classmethod
    def from_bool(cls, name: str, value: bool) -> ModelParameter:
        """构造 BOOL 参数。"""
        return cls(name=name, kind=ParameterKind.BOOL, bool_value=value)

    @classmethod
    def from_string(cls, name: str, value: str) -> ModelParameter:
        """构造 STRING 参数（允许空串）。"""
        return cls(name=name, kind=ParameterKind.STRING, string_value=value)

    @classmethod
    def from_int_tuple(cls, name: str, values: tuple[int, ...]) -> ModelParameter:
        """构造 INT_TUPLE 参数（元素为非 bool int，允许空 tuple）。"""
        return cls(name=name, kind=ParameterKind.INT_TUPLE, int_values=values)

    @classmethod
    def from_float_tuple(
        cls, name: str, values: tuple[float, ...]
    ) -> ModelParameter:
        """构造 FLOAT_TUPLE 参数（元素为有限 float，允许空 tuple）。"""
        return cls(name=name, kind=ParameterKind.FLOAT_TUPLE, float_values=values)


@dataclass(frozen=True, slots=True)
class ModelSnapshot:
    """某个模型装配时生效参数的只读快照。

    - ``model_id``：稳定模型标识（如 ``simple_linear``），非空 str；
    - ``config_name``：命名配置档名；无命名预设的模型用空串 ``""``；
    - ``parameters``：有序参数 tuple，名称不得重复，按模型给出的业务顺序保留
      （不排序、不去重）；同名参数即使值相同也视为非法。
    """

    model_id: str
    config_name: str = ""
    parameters: tuple[ModelParameter, ...] = ()

    def __post_init__(self) -> None:
        _ensure_non_empty_str("ModelSnapshot.model_id", self.model_id)
        if not isinstance(self.config_name, str):
            raise ValueError(
                f"ModelSnapshot.config_name 必须是 str：{self.config_name!r}"
            )
        if not isinstance(self.parameters, tuple):
            raise ValueError(
                f"ModelSnapshot.parameters 必须是 tuple：{self.parameters!r}"
            )
        seen_names: set[str] = set()
        for index, parameter in enumerate(self.parameters):
            if not isinstance(parameter, ModelParameter):
                raise ValueError(
                    f"ModelSnapshot.parameters[{index}] 必须是 ModelParameter："
                    f"{parameter!r}"
                )
            _ensure_non_empty_str(
                f"ModelSnapshot.parameters[{index}].name", parameter.name
            )
            if parameter.name in seen_names:
                raise ValueError(
                    f"ModelSnapshot.parameters 存在重名参数：{parameter.name!r}"
                )
            seen_names.add(parameter.name)


def _ensure_non_empty_str(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 必须是非空 str：{value!r}")


def _ensure_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是 int（不接受 bool）：{value!r}")


def _ensure_finite_float(name: str, value: float) -> None:
    if not isinstance(value, float) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限 float：{value!r}")


def _ensure_bool(name: str, value: bool) -> None:
    if not isinstance(value, bool):
        raise ValueError(f"{name} 必须是 bool：{value!r}")


def _ensure_str(name: str, value: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是 str：{value!r}")


def _ensure_int_tuple(name: str, values: tuple[int, ...]) -> None:
    if not isinstance(values, tuple):
        raise ValueError(f"{name} 必须是 tuple：{values!r}")
    for index, value in enumerate(values):
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(
                f"{name}[{index}] 必须是 int（不接受 bool）：{value!r}"
            )


def _ensure_float_tuple(name: str, values: tuple[float, ...]) -> None:
    if not isinstance(values, tuple):
        raise ValueError(f"{name} 必须是 tuple：{values!r}")
    for index, value in enumerate(values):
        if not isinstance(value, float) or not math.isfinite(value):
            raise ValueError(f"{name}[{index}] 必须是有限 float：{value!r}")


def _ensure_default_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value != 0:
        raise ValueError(
            f"{name} 不是当前 kind 的值字段，必须保持默认值 0：{value!r}"
        )


def _ensure_default_float(name: str, value: float) -> None:
    if not isinstance(value, float) or value != 0.0:
        raise ValueError(
            f"{name} 不是当前 kind 的值字段，必须保持默认值 0.0：{value!r}"
        )


def _ensure_default_bool(name: str, value: bool) -> None:
    if value is not False:
        raise ValueError(
            f"{name} 不是当前 kind 的值字段，必须保持默认值 False：{value!r}"
        )


def _ensure_default_str(name: str, value: str) -> None:
    if not isinstance(value, str) or value != "":
        raise ValueError(
            f"{name} 不是当前 kind 的值字段，必须保持默认值 ''：{value!r}"
        )


def _ensure_default_int_tuple(name: str, value: tuple[int, ...]) -> None:
    if not isinstance(value, tuple) or len(value) != 0:
        raise ValueError(
            f"{name} 不是当前 kind 的值字段，必须保持默认值 ()：{value!r}"
        )


def _ensure_default_float_tuple(name: str, value: tuple[float, ...]) -> None:
    if not isinstance(value, tuple) or len(value) != 0:
        raise ValueError(
            f"{name} 不是当前 kind 的值字段，必须保持默认值 ()：{value!r}"
        )
