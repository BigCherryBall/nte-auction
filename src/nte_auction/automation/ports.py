"""神经中枢依赖的端口抽象：眼睛、手、环境、模型、存储、时钟、动作账本。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from nte_auction.domain.actions import (
    ActiveGameMarker,
    ActionLedgerEntry,
    InputReceipt,
)
from nte_auction.domain.config import RunConfig
from nte_auction.domain.enums import ActionKind, ActionLedgerStatus, InstrumentGroup, InstrumentId, Venue
from nte_auction.domain.observations import (
    BidAmountObservation,
    PageObservation,
    PreflightReport,
    ReportObservation,
    RoundObservation,
    SaveResult,
    SetupObservation,
    SettlementObservation,
)
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import BiddingModelInput, BiddingModelOutput
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
)


class ClockPort(Protocol):
    """单调时钟 + 墙钟 + 休眠；业务等待只使用单调时钟绝对截止时间。"""

    def monotonic(self) -> float: ...

    def utc_now(self) -> datetime: ...

    def sleep(self, seconds: float) -> None: ...


class EyePort(Protocol):
    """眼睛：只读观测；任何方法都不得产生输入副作用。"""

    def sample_page(self) -> PageObservation: ...

    def read_setup(self) -> SetupObservation | None: ...

    def read_round(self) -> RoundObservation | None: ...

    def read_settlement(self) -> SettlementObservation | None: ...

    def read_report(self) -> ReportObservation | None: ...

    def read_bid_amount(self) -> BidAmountObservation | None: ...


@dataclass(frozen=True, slots=True)
class SetupPreparation:
    """一次原子“准备到可开局状态”的结果。

    ``setup`` 用于中枢继续做角色/资产/场地/仪器组最终校验；``receipts`` 为本次
    准备中真实发送的语义动作回执（选场地/补全/预览/选组），由中枢统一记录与
    发出事件；``error`` 非空表示准备失败（已发生的回执仍保留供审计）。实时
    编排遇到 SENT/UNCERTAIN 后的不确定状态绝不重试，直接返回 error 交中枢中止。
    """

    setup: SetupObservation | None
    receipts: tuple[InputReceipt, ...] = ()
    error: str | None = None

    def __post_init__(self) -> None:
        if self.setup is not None and not isinstance(self.setup, SetupObservation):
            raise ValueError("SetupPreparation.setup 必须是 SetupObservation 或 None")
        if not isinstance(self.receipts, tuple):
            raise ValueError("SetupPreparation.receipts 必须是 tuple")
        for receipt in self.receipts:
            if not isinstance(receipt, InputReceipt):
                raise ValueError("SetupPreparation.receipts 元素必须是 InputReceipt")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("SetupPreparation.error 必须是非空 str 或 None")


class SetupPreparationPort(Protocol):
    """实时准备页原子编排端口（P7 生产实现见 ``app.live_setup``）。

    只由真实会话工厂注入；自动化引擎的通用假端口路径仍走 ``EyePort.read_setup``
    + ``HandPort.refill_instruments/select_instrument_group``。实现内部负责：读主页、
    校验前置换场地、开一次面板、按“先补全当前组再换目标组”执行并逐步等到画面
    确认；不重试已 SENT/UNCERTAIN 的购买/补全/选组动作。``checkpoint`` 用于在
    等待/动作间响应用户停止请求（抛异常即可，由中枢按停止语义收尾）。
    """

    def prepare(
        self,
        config: RunConfig,
        checkpoint: Callable[[], None] | None = None,
    ) -> SetupPreparation: ...


class HandPort(Protocol):
    """手：固定动作，返回回执；不判断成功/前置页面、不维护回合或面板状态、不等待结果、不自行重试。"""

    def open_auction_home(self, attempt_id: str) -> InputReceipt: ...

    def select_venue(self, attempt_id: str, venue: Venue) -> InputReceipt: ...

    def select_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt: ...

    def refill_instruments(
        self, attempt_id: str, instrument_ids: tuple[InstrumentId, ...]
    ) -> InputReceipt: ...

    def start_game(self, attempt_id: str) -> InputReceipt: ...

    def use_instrument(
        self, attempt_id: str, instrument_id: InstrumentId
    ) -> InputReceipt: ...

    def open_report(self, attempt_id: str) -> InputReceipt: ...

    def close_report(self, attempt_id: str) -> InputReceipt: ...

    def open_exit_confirm(self, attempt_id: str) -> InputReceipt: ...

    def confirm_exit(self, attempt_id: str) -> InputReceipt: ...

    def clear_bid_amount(
        self, attempt_id: str, *, open_panel: bool
    ) -> InputReceipt: ...

    def enter_bid_amount(self, attempt_id: str, amount: int) -> InputReceipt: ...

    def submit_bid(self, attempt_id: str, amount: int) -> InputReceipt: ...

    def leave_settlement(self, attempt_id: str) -> InputReceipt: ...


class EnvironmentPort(Protocol):
    """环境预检：模型/图鉴/标定/窗口/余额/资源可加载性；只读。"""

    def preflight(self, config: RunConfig) -> PreflightReport: ...


class ValuationPort(Protocol):
    """估价模型边界（真实模型可用适配器包一层）。"""

    def estimate(
        self, model_input: EstimationModelInput
    ) -> EstimationModelOutput: ...


class BiddingPort(Protocol):
    """出价模型边界（真实模型可用适配器包一层）。"""

    def bid(self, model_input: BiddingModelInput) -> BiddingModelOutput: ...


class GameStorePort(Protocol):
    """对局历史库边界；每局结束后只调用一次，重试由中枢决定。"""

    def save_game(self, record: GameRecord) -> SaveResult: ...


class ActionLedgerPort(Protocol):
    """运行期安全动作账本；必须先落盘再发送不可撤销动作。"""

    def pending_actions(self) -> tuple[ActionLedgerEntry, ...]: ...

    def entries_for_game(self, game_id: str) -> tuple[ActionLedgerEntry, ...]: ...

    def plan(self, entry: ActionLedgerEntry) -> None: ...

    def mark_sent(self, attempt_id: str, sent_at: float) -> ActionLedgerEntry: ...

    def mark_status(
        self,
        attempt_id: str,
        status: ActionLedgerStatus,
        detail: str | None = None,
    ) -> ActionLedgerEntry: ...

    def resolve_pending_by_user(self) -> int: ...

    def clear_game(self, game_id: str) -> int: ...

    def has_action(
        self, game_id: str, round_no: int, kind: ActionKind
    ) -> bool: ...

    def set_active_game(self, marker: ActiveGameMarker) -> None: ...

    def active_game(self) -> ActiveGameMarker | None: ...

    def clear_active_game(self) -> None: ...
