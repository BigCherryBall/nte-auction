"""跨模块共享的纯枚举：页面、场地、道具、运行阶段与退出原因。"""

from __future__ import annotations

from enum import Enum


class PageKind(Enum):
    """眼睛识别到的页面类型；回合号是独立字段，不编码进页面枚举。"""

    UNKNOWN = "unknown"
    GAME_MAIN = "game_main"
    AUCTION_HOME = "auction_home"
    AUCTION_ROUND = "auction_round"
    AUCTION_SETTLEMENT = "auction_settlement"
    REPORT = "report"
    EXIT_CONFIRM = "exit_confirm"


class Venue(Enum):
    """拍卖会场。"""

    SEA_SHELL = "海贝场"
    CORAL = "珊瑚场"
    PEARL = "真珠场"


class InstrumentId(Enum):
    """分析仪器（16 种不同仪器；同名仪器可属于多个仪器组）。"""

    LARGE_APPRAISAL = "大型品鉴仪器"
    LARGE_SIZE = "大型尺寸仪器"
    LARGE_IDENTIFY = "大型鉴定仪器"
    GOLD_TOTAL = "金色总额"
    GOLD_CELLS = "金品占格仪器"
    TWO_CELL_AVERAGE = "2格均价"
    PURPLE_COUNT = "紫品计数仪器"
    GOLD_AVERAGE = "金色均价"
    SPECIAL_APPRAISAL = "特殊品鉴仪器"
    SPECIAL_IDENTIFY = "特殊鉴定仪器"
    SUPER_APPRAISAL = "超级品鉴仪器"
    SUPER_SIZE = "超级尺寸仪器"
    SUPER_IDENTIFY = "超级鉴定仪器"
    GOLD_COUNT = "金品计数仪器"
    SUPREME_IDENTIFY = "至尊鉴定仪器"
    NINE_CELL_AVERAGE = "9格均价"


class InstrumentGroup(Enum):
    """可携带的分析仪器组合（一套 / 局）。"""

    GENERAL_ADVANCED = "高级泛用仪器组"
    APPRAISAL_ADVANCED = "高级品鉴仪器组"
    SUPER_APPRAISAL = "超级品鉴仪器组"
    SUPREME = "至尊仪器组"

    @property
    def instruments(self) -> tuple[InstrumentId, ...]:
        """该组合包含的仪器（按游戏内资料顺序）。"""
        return _GROUP_INSTRUMENTS[self]


_GROUP_INSTRUMENTS: dict[InstrumentGroup, tuple[InstrumentId, ...]] = {
    InstrumentGroup.GENERAL_ADVANCED: (
        InstrumentId.LARGE_APPRAISAL,
        InstrumentId.LARGE_SIZE,
        InstrumentId.LARGE_IDENTIFY,
        InstrumentId.GOLD_TOTAL,
        InstrumentId.GOLD_CELLS,
        InstrumentId.TWO_CELL_AVERAGE,
    ),
    InstrumentGroup.APPRAISAL_ADVANCED: (
        InstrumentId.LARGE_APPRAISAL,
        InstrumentId.LARGE_SIZE,
        InstrumentId.LARGE_IDENTIFY,
        InstrumentId.PURPLE_COUNT,
        InstrumentId.GOLD_AVERAGE,
        InstrumentId.SPECIAL_APPRAISAL,
    ),
    InstrumentGroup.SUPER_APPRAISAL: (
        InstrumentId.SPECIAL_IDENTIFY,
        InstrumentId.SUPER_APPRAISAL,
        InstrumentId.SUPER_SIZE,
        InstrumentId.SUPER_IDENTIFY,
        InstrumentId.GOLD_COUNT,
    ),
    InstrumentGroup.SUPREME: (
        InstrumentId.SUPREME_IDENTIFY,
        InstrumentId.SUPER_APPRAISAL,
        InstrumentId.SUPER_SIZE,
        InstrumentId.SUPER_IDENTIFY,
        InstrumentId.NINE_CELL_AVERAGE,
    ),
}


class BoxType(Enum):
    """货箱类型（当前规则中三档会场共 16 种）。"""

    # 海贝场
    SHELL_SOAKED = "浸水的包裹"
    SHELL_DAMAGED = "破损的包裹"
    SHELL_COMPLETE = "完整的包裹"
    SHELL_NAMELESS = "无名包裹"
    # 珊瑚场
    CORAL_MOTHER_OF_PEARL = "螺钿宝箱"
    CORAL_GLAZED = "琉璃宝箱"
    CORAL_GOURMET = "美食宝箱"
    CORAL_MECHANICAL = "机械宝箱"
    CORAL_LEATHER = "皮制宝箱"
    CORAL_SOLID_WOOD = "实木宝箱"
    # 真珠场
    PEARL_COMPLETE = "完整的保险箱"
    PEARL_BRIGHT = "璀璨的保险箱"
    PEARL_FINE = "精工的保险箱"
    PEARL_QUIRKY = "奇趣的保险箱"
    PEARL_CLASSICAL = "古典的保险箱"
    PEARL_RUSTED = "锈蚀的保险箱"


class ExitStrategy(Enum):
    """退出策略：始终不退出 / 信任模型建议 / 每回合系统估价阈值。"""

    NEVER = "never"
    MODEL_SUGGESTION = "model_suggestion"
    THRESHOLD_PER_ROUND = "threshold_per_round"


class ConditionKind(Enum):
    """道具使用条件行的类型。"""

    SHAPE_EXISTS = "shape_exists"
    QUALITY_EXISTS = "quality_exists"
    BOX_IS = "box_is"
    BUFF_IS = "buff_is"
    SYSTEM_ESTIMATE_ABOVE = "system_estimate_above"
    TOTAL_CELLS_ABOVE = "total_cells_above"


class ConditionCombinator(Enum):
    """多条启用条件的组合方式。"""

    ALL = "all"
    ANY = "any"


class InstrumentPolicyMode(Enum):
    """每回合道具策略类型。"""

    NONE = "none"
    DIRECT = "direct"
    CONDITIONAL = "conditional"


class InstrumentBranch(Enum):
    """条件策略最终选中的分支。"""

    NONE = "none"
    PRIMARY = "primary"
    FALLBACK = "fallback"


class InstrumentSkipReason(Enum):
    """本回合没有使用道具的纯策略/运行时原因。"""

    POLICY_DISABLED = "policy_disabled"
    ROUND_SIX_FORBIDDEN = "round_six_forbidden"
    PRIMARY_EXHAUSTED = "primary_exhausted"
    FALLBACK_EXHAUSTED = "fallback_exhausted"
    INSUFFICIENT_TIME = "insufficient_time"
    NOT_SENT = "not_sent"


class ExitDecisionReason(Enum):
    """退出策略产生当前决定的原因。"""

    POLICY_NEVER = "policy_never"
    MODEL_SUGGESTED = "model_suggested"
    MODEL_DECLINED = "model_declined"
    THRESHOLD_TRIGGERED = "threshold_triggered"
    THRESHOLD_NOT_MET = "threshold_not_met"
    THRESHOLD_DISABLED = "threshold_disabled"
    ESTIMATE_UNKNOWN = "estimate_unknown"


class BidGateRejection(Enum):
    """最终出价安全门拒绝提交的原因。"""

    STALE_ROUND = "stale_round"
    ALREADY_ATTEMPTED = "already_attempted"
    INVALID_ORIGINAL_BID = "invalid_original_bid"
    NO_ASSETS = "no_assets"
    INSUFFICIENT_TIME = "insufficient_time"


class DispatchStatus(Enum):
    """手回执：输入是否确已送出（不代表游戏接受或生效）。"""

    NOT_SENT = "not_sent"
    SENT = "sent"
    UNCERTAIN = "uncertain"


class ActionKind(Enum):
    """固定动作的语义类型（供回执、账本、记录关联）。"""

    OPEN_AUCTION_HOME = "open_auction_home"
    SELECT_VENUE = "select_venue"
    SELECT_INSTRUMENT_GROUP = "select_instrument_group"
    REFILL_INSTRUMENTS = "refill_instruments"
    START_GAME = "start_game"
    USE_INSTRUMENT = "use_instrument"
    OPEN_REPORT = "open_report"
    CLOSE_REPORT = "close_report"
    OPEN_EXIT_CONFIRM = "open_exit_confirm"
    CONFIRM_EXIT = "confirm_exit"
    CLEAR_BID_AMOUNT = "clear_bid_amount"
    ENTER_BID_AMOUNT = "enter_bid_amount"
    SUBMIT_BID = "submit_bid"
    SCROLL_GRID = "scroll_grid"
    LEAVE_SETTLEMENT = "leave_settlement"


class ActionLedgerStatus(Enum):
    """持久化动作账本中的状态。"""

    PLANNED = "planned"
    SENT = "sent"
    CONFIRMED = "confirmed"
    FAILED = "failed"
    UNCERTAIN = "uncertain"
    RESOLVED_BY_USER = "resolved_by_user"

    @property
    def is_pending(self) -> bool:
        """是否属于启动时必须阻断自动运行的未决动作。"""
        return self in (
            ActionLedgerStatus.PLANNED,
            ActionLedgerStatus.SENT,
            ActionLedgerStatus.UNCERTAIN,
        )


class SessionState(Enum):
    """会话级状态机状态。"""

    BOOT = "boot"
    PREFLIGHT = "preflight"
    ENSURE_AUCTION_HOME = "ensure_auction_home"
    PREPARE_SETUP = "prepare_setup"
    START_GAME = "start_game"
    IN_GAME = "in_game"
    SETTLEMENT = "settlement"
    PERSIST_GAME = "persist_game"
    RETURN_HOME = "return_home"
    STOPPED = "stopped"
    BLOCKED = "blocked"
    FAILED = "failed"
    COMPLETED = "completed"


class RoundState(Enum):
    """单回合状态机状态。"""

    ROUND_SYNC = "round_sync"
    INSTRUMENT_DECIDE = "instrument_decide"
    INSTRUMENT_APPLY = "instrument_apply"
    COLLECT_FINAL = "collect_final"
    VALUATION = "valuation"
    REPORT_CHECK = "report_check"
    BIDDING = "bidding"
    EXIT_GATE = "exit_gate"
    EXIT_APPLY = "exit_apply"
    BID_PLAN = "bid_plan"
    ENTER_AMOUNT = "enter_amount"
    VERIFY_AMOUNT = "verify_amount"
    SUBMIT_BID = "submit_bid"
    WAIT_RESULT = "wait_result"


class RunStatus(Enum):
    """一次运行的最终/当前状态。"""

    RUNNING = "running"
    COMPLETED = "completed"
    STOPPED = "stopped"
    BLOCKED = "blocked"
    FAILED = "failed"


class RunEndReason(Enum):
    """一次运行结束的结构化原因。"""

    NONE = "none"
    MAX_GAMES_REACHED = "max_games_reached"
    USER_STOPPED = "user_stopped"
    USER_STOPPED_ACTIVE_ROUND = "user_stopped_active_round"
    PENDING_ACTIONS_BLOCKED = "pending_actions_blocked"
    ACTIVE_ROUND_BLOCKED = "active_round_blocked"
    PREFLIGHT_FAILED = "preflight_failed"
    NAVIGATION_FAILED = "navigation_failed"
    OBSERVATION_TIMEOUT = "observation_timeout"
    UNEXPECTED_PAGE = "unexpected_page"
    ROUND_SEQUENCE_VIOLATION = "round_sequence_violation"
    ROLE_MISMATCH = "role_mismatch"
    SETUP_FAILED = "setup_failed"
    START_GAME_FAILED = "start_game_failed"
    VALUATION_FAILED = "valuation_failed"
    VALUATION_NOT_RELIABLE = "valuation_not_reliable"
    BIDDING_FAILED = "bidding_failed"
    BID_GATE_REJECTED = "bid_gate_rejected"
    AMOUNT_VERIFY_FAILED = "amount_verify_failed"
    BID_NOT_SENT = "bid_not_sent"
    BID_NOT_CONFIRMED = "bid_not_confirmed"
    SAVE_FAILED = "save_failed"
    EXIT_NOT_CONFIRMED = "exit_not_confirmed"
    REPORT_CHECK_FAILED = "report_check_failed"
    LEDGER_FAILED = "ledger_failed"
    SELF_ALREADY_EXITED = "self_already_exited"
    INTERNAL_ERROR = "internal_error"


class GameEndKind(Enum):
    """整局结束方式；用于后续历史库的终态字段。"""

    SETTLED = "settled"
    EXITED = "exited"


class GameResult(Enum):
    """正常结算局的胜负结果（退出局不使用本枚举）。"""

    SELF_WON = "self_won"
    OTHER_WON = "other_won"
    NO_SALE = "no_sale"


class RoundOutcome(Enum):
    """回合的最终结构结果（只记录已确认的情况）。"""

    BID_CONFIRMED = "bid_confirmed"
    EXITED = "exited"


class EventKind(Enum):
    """UI/调试事件类型；只用于运行期，不属于对局历史库。"""

    STATE_CHANGED = "state_changed"
    DECISION = "decision"
    ACTION = "action"
    WARNING = "warning"
    ERROR = "error"
    GAME_SAVED = "game_saved"
    STOP_REQUESTED = "stop_requested"
