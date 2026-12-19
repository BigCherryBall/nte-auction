"""神经中枢依赖的端口抽象：眼睛、手、环境、模型、存储、时钟、动作账本。"""

from __future__ import annotations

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


class HandPort(Protocol):
    """手：固定动作，返回回执；不判断成功、不等待结果、不自行重试。"""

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

    def clear_bid_amount(self, attempt_id: str) -> InputReceipt: ...

    def enter_bid_amount(self, attempt_id: str, amount: int) -> InputReceipt: ...

    def submit_bid(self, attempt_id: str) -> InputReceipt: ...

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
