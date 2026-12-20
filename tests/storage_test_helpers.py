"""P5 存储测试数据：覆盖全部结构化字段的完整对局与变体构造器。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from nte_auction.domain.actions import ActionRecord, InputReceipt
from nte_auction.domain.config import (
    ConditionRule,
    InstrumentPolicy,
    RunConfig,
    TimingConfig,
    direct_instrument,
    no_instrument,
)
from nte_auction.domain.decisions import (
    BiddingRecord,
    ConditionEvaluation,
    ConditionOutcome,
    ExitDecision,
    FinalBidPlan,
    InstrumentDecision,
    ReportCheckRecord,
    ReportSkipReason,
    ValuationRecord,
)
from nte_auction.domain.enums import (
    ActionKind,
    ActionLedgerStatus,
    BoxType,
    ConditionCombinator,
    ConditionKind,
    DispatchStatus,
    ExitDecisionReason,
    ExitStrategy,
    GameEndKind,
    GameResult,
    InstrumentBranch,
    InstrumentGroup,
    InstrumentId,
    InstrumentPolicyMode,
    InstrumentSkipReason,
    RoundOutcome,
    Venue,
)
from nte_auction.domain.observations import (
    PlayerLevelObservation,
    RoundObservation,
    SettlementObservation,
)
from nte_auction.domain.provenance import RunProvenance
from nte_auction.domain.records import GameRecord, RoundRecord
from nte_auction.models.bidding import (
    AssistantRole,
    BiddingIntent,
    BudgetRule,
    Player,
)
from nte_auction.models.bidding.simple_linear import SimpleLinearBiddingModel
from nte_auction.models.catalog import CATALOG_SCHEMA_VERSION, ItemType, Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.snapshot import ModelSnapshot
from nte_auction.models.valuation.single_cell_average import SingleCellAverageModel
from nte_auction.models.valuation.contracts import (
    CellsAvg,
    GridItem,
    InfoObservation,
    Reliability,
    TierAvg,
    TierCells,
    TierCount,
    TierSetCount,
    TierSum,
    TotalCells,
    TotalCount,
    ValueDistribution,
)

UTC = timezone.utc
DEFAULT_STARTED_AT: datetime = datetime(2026, 12, 20, 4, 0, 0, tzinfo=UTC)
DEFAULT_FINISHED_AT: datetime = datetime(2026, 12, 20, 4, 5, 30, 123456, tzinfo=UTC)

# 所有以 game_id 归属一局的子表（games 自身除外）；外键级联/回滚测试共用。
CHILD_TABLES: tuple[str, ...] = (
    "game_config",
    "config_rounds",
    "config_policy_instruments",
    "config_conditions",
    "config_condition_shapes",
    "config_condition_qualities",
    "config_budget_adjustments",
    "game_provenance",
    "game_model_snapshots",
    "game_model_parameters",
    "game_model_parameter_items",
    "game_rounds",
    "round_condition_evaluations",
    "round_condition_outcomes",
    "round_actions",
    "round_report_levels",
    "round_report_newly_exited",
    "round_grid_items",
    "round_infos",
    "round_info_qualities",
    "round_players",
    "round_player_histories",
    "game_items",
)


def shift_time(base: datetime, *, seconds: int = 0, minutes: int = 0) -> datetime:
    return base + timedelta(seconds=seconds, minutes=minutes)


def _snapshot_string(snapshot: ModelSnapshot, name: str) -> str:
    for parameter in snapshot.parameters:
        if parameter.name == name:
            return parameter.string_value
    raise AssertionError(f"生产模型快照缺少字符串参数：{name}")


def make_rich_config() -> RunConfig:
    """六个回合覆盖 NONE/DIRECT/CONDITIONAL、全部条件种类与预算/时间参数。"""
    r1_policy: InstrumentPolicy = InstrumentPolicy(
        mode=InstrumentPolicyMode.CONDITIONAL,
        primary_order=(InstrumentId.LARGE_APPRAISAL, InstrumentId.LARGE_SIZE),
        fallback_order=(InstrumentId.TWO_CELL_AVERAGE,),
        conditions=(
            ConditionRule(
                kind=ConditionKind.SHAPE_EXISTS,
                shapes=(GridShape(2, 1), GridShape(1, 2), GridShape(5, 5)),
            ),
            ConditionRule(
                kind=ConditionKind.QUALITY_EXISTS,
                qualities=(Quality.GOLD, Quality.RED, Quality.PURPLE),
                enabled=False,
            ),
            ConditionRule(kind=ConditionKind.BOX_IS, box=BoxType.CORAL_MECHANICAL),
        ),
        combinator=ConditionCombinator.ANY,
    )
    r2_policy: InstrumentPolicy = InstrumentPolicy(
        mode=InstrumentPolicyMode.CONDITIONAL,
        primary_order=(InstrumentId.LARGE_IDENTIFY,),
        fallback_order=(InstrumentId.TWO_CELL_AVERAGE,),
        conditions=(
            ConditionRule(kind=ConditionKind.BUFF_IS, buff=FieldBuff.GOLD_DOUBLE),
            ConditionRule(
                kind=ConditionKind.SYSTEM_ESTIMATE_ABOVE, threshold=100_000
            ),
            ConditionRule(kind=ConditionKind.TOTAL_CELLS_ABOVE, threshold=50),
        ),
        combinator=ConditionCombinator.ALL,
    )
    r3_policy: InstrumentPolicy = direct_instrument(
        (InstrumentId.GOLD_TOTAL, InstrumentId.GOLD_CELLS)
    )
    r4_policy: InstrumentPolicy = direct_instrument((InstrumentId.TWO_CELL_AVERAGE,))
    r5_policy: InstrumentPolicy = InstrumentPolicy(
        mode=InstrumentPolicyMode.CONDITIONAL,
        primary_order=(InstrumentId.LARGE_APPRAISAL,),
        conditions=(
            ConditionRule(
                kind=ConditionKind.SHAPE_EXISTS, shapes=(GridShape(1, 1),)
            ),
        ),
        combinator=ConditionCombinator.ALL,
    )
    r6_policy: InstrumentPolicy = no_instrument()
    # 测试夹具使用真实生产模型/配置生成的快照，而不是虚构参数名。
    valuation_snapshot: ModelSnapshot = SingleCellAverageModel().config_snapshot()
    bidding_snapshot: ModelSnapshot = SimpleLinearBiddingModel().config_snapshot()
    provenance: RunProvenance = RunProvenance(
        app_version="0.1.0-p5-test",
        catalog_schema_version=CATALOG_SCHEMA_VERSION,
        catalog_digest="a" * 64,
        weights_digest=_snapshot_string(valuation_snapshot, "weights_digest"),
        calibration_version=_snapshot_string(valuation_snapshot, "calibration_version"),
        layout_version="2026-12-20.p4.2",
        valuation_model=valuation_snapshot,
        bidding_model=bidding_snapshot,
    )
    return RunConfig(
        venue=Venue.CORAL,
        assistant=AssistantRole.HANIYA,
        instrument_group=InstrumentGroup.GENERAL_ADVANCED,
        budget_rule=BudgetRule(
            budget_ratio=0.125,
            budget_offset=-70_000,
            special_item_budget_adjustments={
                1: 50_000,
                6: -20_000,
                31: 0,
                32: 12_345,
            },
        ),
        round_instrument_policies=(
            r1_policy,
            r2_policy,
            r3_policy,
            r4_policy,
            r5_policy,
            r6_policy,
        ),
        exit_strategy=ExitStrategy.THRESHOLD_PER_ROUND,
        round_exit_thresholds=(50_000, 40_000, 30_000, 20_000, 10_000, 0),
        valuation_model_id="single_cell_average",
        valuation_config="standard",
        bidding_model_id="simple_linear",
        report_check_enabled=True,
        required_min_assets=5_000_000,
        max_games=9,
        timing=TimingConfig(
            poll_interval_seconds=0.25,
            observation_timeout_seconds=6.5,
            action_timeout_seconds=3.25,
            result_timeout_seconds=21.0,
            round_time_budget_seconds=37.5,
            bid_reserve_seconds=5.5,
            instrument_apply_budget_seconds=4.5,
            report_check_budget_seconds=2.5,
            setup_max_attempts=4,
            amount_entry_max_attempts=3,
            save_max_attempts=3,
        ),
        provenance=provenance,
    )


def make_players(round_no: int) -> tuple[Player, ...]:
    """自己位于 2 号位（索引 1），检验不假设 self 永远第一。"""
    if round_no == 1:
        return (
            Player(
                name="阿青",
                assistant=AssistantRole.ADLER,
                is_myself=False,
                has_exited=False,
                bidding_history=(0, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
            Player(
                name="我",
                assistant=AssistantRole.HANIYA,
                is_myself=True,
                has_exited=False,
                bidding_history=(0, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
            Player(
                name="老周",
                assistant=AssistantRole.XIAOZHI,
                is_myself=False,
                has_exited=False,
                bidding_history=(0, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
            Player(
                name="小满",
                assistant=AssistantRole.UNKNOWN,
                is_myself=False,
                has_exited=False,
                bidding_history=(0, 0, 0, 0, 0, 0),
                instrument_history=(0, 0, 0, 0, 0, 0),
            ),
        )
    return (
        Player(
            name="阿青",
            assistant=AssistantRole.ADLER,
            is_myself=False,
            has_exited=False,
            bidding_history=(300_000, 0, 0, 0, 0, 0),
            instrument_history=(1, 0, 0, 0, 0, 0),
        ),
        Player(
            name="我",
            assistant=AssistantRole.HANIYA,
            is_myself=True,
            has_exited=False,
            bidding_history=(1_000_000, 0, 0, 0, 0, 0),
            instrument_history=(2, 0, 0, 0, 0, 0),
        ),
        Player(
            name="老周",
            assistant=AssistantRole.XIAOZHI,
            is_myself=False,
            has_exited=False,
            bidding_history=(250_000, 0, 0, 0, 0, 0),
            instrument_history=(1, 0, 0, 0, 0, 0),
        ),
        Player(
            name="小满",
            assistant=AssistantRole.UNKNOWN,
            is_myself=False,
            has_exited=True,
            bidding_history=(0, 0, 0, 0, 0, 0),
            instrument_history=(0, 0, 0, 0, 0, 0),
        ),
    )


def make_grid(round_no: int) -> tuple[GridItem, ...]:
    """回合累计网格：故意不是行优先顺序，并覆盖 已知轮廓/仅展示格/部分未知 字段。"""
    first_round: tuple[GridItem, ...] = (
        GridItem(
            pos=GridPos(2, 0),
            shape=GridShape(3, 3),
            item_id=4,
            value=300_000,
            quality=Quality.PURPLE,
            item_type=ItemType.TECH,
        ),
        GridItem(
            pos=GridPos(0, 0),
            shape=GridShape(2, 2),
            item_id=1,
            value=500_000,
            quality=Quality.RED,
            item_type=ItemType.ANTIQUE,
        ),
        GridItem(
            pos=GridPos(0, 2),
            shape=GridShape(1, 2),
            item_id=2,
            value=200_000,
            quality=Quality.GOLD,
            item_type=ItemType.GEM,
        ),
        GridItem(
            display=GridPos(6, 5),
            item_id=7,
            quality=Quality.GOLD,
        ),
        GridItem(pos=GridPos(0, 4), shape=GridShape(1, 1), quality=Quality.BLUE),
    )
    if round_no == 1:
        return first_round
    return first_round + (
        GridItem(display=GridPos(8, 8), quality=Quality.GREEN),
        GridItem(
            pos=GridPos(20, 8),
            shape=GridShape(1, 2),
            item_type=ItemType.FOOD,
        ),
        GridItem(display=GridPos(9, 0), value=12_345),
    )


def make_infos(round_no: int) -> tuple[InfoObservation, ...]:
    if round_no == 1:
        return (
            CellsAvg(cells=63, value=25_000, is_public=True),
            TotalCount(n=12, is_public=True),
            TierSetCount(
                qualities=(Quality.PURPLE, Quality.GOLD), n=3, is_public=False
            ),
            TierCount(quality=Quality.GOLD, n=2, is_public=False),
            TotalCells(n=100, is_public=True),
            TierCells(quality=Quality.RED, n=5, is_public=False),
            TierSum(quality=Quality.GOLD, value=900_000, is_public=True),
            TierAvg(quality=Quality.PURPLE, value=120_000, is_public=True),
        )
    return (
        TotalCount(n=15, is_public=True),
        TierAvg(quality=Quality.GOLD, value=450_000, is_public=False),
        TierSetCount(
            qualities=(Quality.RED, Quality.GOLD, Quality.BLUE),
            n=4,
            is_public=True,
        ),
        CellsAvg(cells=9, value=88_888, is_public=True),
    )


def make_truth_grid_unsorted() -> tuple[GridItem, ...]:
    """最终真值网格：行优先排序应得到 [pos(0,0), display(0,1), pos(5,0)]。"""
    return (
        GridItem(
            pos=GridPos(5, 0),
            shape=GridShape(1, 1),
            item_id=11,
            value=90_000,
            quality=Quality.GREEN,
            item_type=ItemType.FOOD,
        ),
        GridItem(display=GridPos(0, 1), item_id=21, quality=Quality.WHITE),
        GridItem(
            pos=GridPos(0, 0),
            shape=GridShape(2, 2),
            item_id=31,
            value=1_080_000,
            quality=Quality.RED,
            item_type=ItemType.ANOMALY,
        ),
    )


def expected_truth_grid_sorted() -> tuple[GridItem, ...]:
    return (
        make_truth_grid_unsorted()[2],
        make_truth_grid_unsorted()[1],
        make_truth_grid_unsorted()[0],
    )


def _action(
    *,
    attempt_id: str,
    action: ActionKind,
    target: str,
    round_no: int,
    status: DispatchStatus,
    sent_at: float,
    error: str | None,
    ledger: ActionLedgerStatus | None,
    effect_confirmed: bool,
) -> ActionRecord:
    return ActionRecord(
        receipt=InputReceipt(
            attempt_id=attempt_id,
            action=action,
            target=target,
            round_no=round_no,
            dispatch_status=status,
            sent_at=sent_at,
            error=error,
        ),
        ledger_status=ledger,
        effect_confirmed=effect_confirmed,
    )


def make_condition_evaluations(round_no: int) -> ConditionEvaluation:
    if round_no == 1:
        return ConditionEvaluation(
            round_no=1,
            previous_round=0,
            combinator=ConditionCombinator.ANY,
            outcomes=(
                ConditionOutcome(
                    rule_index=0,
                    kind=ConditionKind.SHAPE_EXISTS,
                    enabled=True,
                    satisfied=False,
                ),
                ConditionOutcome(
                    rule_index=1,
                    kind=ConditionKind.QUALITY_EXISTS,
                    enabled=False,
                    satisfied=False,
                ),
                ConditionOutcome(
                    rule_index=2,
                    kind=ConditionKind.BOX_IS,
                    enabled=True,
                    satisfied=False,
                ),
            ),
            satisfied=False,
            total_cells=0,
            total_cells_precise=False,
        )
    return ConditionEvaluation(
        round_no=2,
        previous_round=1,
        combinator=ConditionCombinator.ALL,
        outcomes=(
            ConditionOutcome(
                rule_index=0,
                kind=ConditionKind.BUFF_IS,
                enabled=True,
                satisfied=True,
            ),
            ConditionOutcome(
                rule_index=1,
                kind=ConditionKind.SYSTEM_ESTIMATE_ABOVE,
                enabled=True,
                satisfied=True,
            ),
            ConditionOutcome(
                rule_index=2,
                kind=ConditionKind.TOTAL_CELLS_ABOVE,
                enabled=True,
                satisfied=True,
            ),
        ),
        satisfied=True,
        total_cells=108,
        total_cells_precise=True,
    )


def make_rich_round(round_no: int) -> RoundRecord:
    evaluation: ConditionEvaluation = make_condition_evaluations(round_no)
    if round_no == 1:
        snapshot: RoundObservation = RoundObservation(
            round_no=1,
            venue=Venue.CORAL,
            assistant=AssistantRole.HANIYA,
            box=BoxType.CORAL_MECHANICAL,
            buff=FieldBuff.GOLD_DOUBLE,
            players=make_players(1),
            grid=make_grid(1),
            infos=make_infos(1),
            system_estimate=120_000,
            assets=1_000_000,
            used_instrument_this_round=InstrumentId.TWO_CELL_AVERAGE,
        )
        decision: InstrumentDecision = InstrumentDecision(
            round_no=1,
            mode=InstrumentPolicyMode.CONDITIONAL,
            branch=InstrumentBranch.FALLBACK,
            chosen=InstrumentId.TWO_CELL_AVERAGE,
            conditions=evaluation,
        )
        instrument_action: ActionRecord | None = _action(
            attempt_id="g1-r1-use-instrument",
            action=ActionKind.USE_INSTRUMENT,
            target=InstrumentId.TWO_CELL_AVERAGE.value,
            round_no=1,
            status=DispatchStatus.SENT,
            sent_at=100.25,
            error=None,
            ledger=ActionLedgerStatus.CONFIRMED,
            effect_confirmed=True,
        )
        valuation: ValuationRecord | None = ValuationRecord(
            price_estimate=900_000,
            distribution=ValueDistribution(
                mean=880_000,
                p10=700_000,
                p25=780_000,
                p50=860_000,
                p75=950_000,
                p90=1_100_000,
            ),
            point_method="mean",
            config_name="config_alpha",
            known_value=420_000,
            unknown_expected_value=460_000,
            reliability=Reliability.OK,
        )
        report_check: ReportCheckRecord | None = ReportCheckRecord(
            performed=True,
            levels=(
                PlayerLevelObservation(player_index=0, level=2),
                PlayerLevelObservation(player_index=1, level=4),
                PlayerLevelObservation(player_index=2, level=5),
                PlayerLevelObservation(player_index=3, level=0),
            ),
            newly_exited_player_indices=(3, 0),
        )
        bidding: BiddingRecord | None = BiddingRecord(
            bid_decision=1_200_000,
            suggest_exit=False,
            intent=BiddingIntent.WIN,
        )
        exit_decision: ExitDecision | None = ExitDecision(
            round_no=1,
            strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            suggest_exit=False,
            system_estimate=120_000,
            threshold=50_000,
            requested=False,
            reason=ExitDecisionReason.THRESHOLD_NOT_MET,
        )
        final_bid_plan: FinalBidPlan | None = FinalBidPlan(
            round_no=1,
            original_bid=1_200_000,
            assets=1_000_000,
            final_bid=1_000_000,
            allowed=True,
            clamped_by_assets=True,
        )
        bid_actions: tuple[ActionRecord, ...] = (
            _action(
                attempt_id="g1-r1-clear-not-sent",
                action=ActionKind.CLEAR_BID_AMOUNT,
                target="bid_amount",
                round_no=1,
                status=DispatchStatus.NOT_SENT,
                sent_at=0.0,
                error="窗口不在前台",
                ledger=ActionLedgerStatus.FAILED,
                effect_confirmed=False,
            ),
            _action(
                attempt_id="g1-r1-clear-1",
                action=ActionKind.CLEAR_BID_AMOUNT,
                target="bid_amount",
                round_no=1,
                status=DispatchStatus.SENT,
                sent_at=101.1,
                error=None,
                ledger=ActionLedgerStatus.CONFIRMED,
                effect_confirmed=True,
            ),
            _action(
                attempt_id="g1-r1-enter-uncertain",
                action=ActionKind.ENTER_BID_AMOUNT,
                target="1000000",
                round_no=1,
                status=DispatchStatus.UNCERTAIN,
                sent_at=102.2,
                error="金额回读不一致",
                ledger=ActionLedgerStatus.UNCERTAIN,
                effect_confirmed=False,
            ),
            _action(
                attempt_id="g1-r1-clear-2",
                action=ActionKind.CLEAR_BID_AMOUNT,
                target="bid_amount",
                round_no=1,
                status=DispatchStatus.SENT,
                sent_at=103.3,
                error=None,
                ledger=None,
                effect_confirmed=False,
            ),
            _action(
                attempt_id="g1-r1-enter-final",
                action=ActionKind.ENTER_BID_AMOUNT,
                target="1000000",
                round_no=1,
                status=DispatchStatus.SENT,
                sent_at=104.4,
                error=None,
                ledger=ActionLedgerStatus.CONFIRMED,
                effect_confirmed=True,
            ),
            _action(
                attempt_id="g1-r1-submit",
                action=ActionKind.SUBMIT_BID,
                target="1000000",
                round_no=1,
                status=DispatchStatus.SENT,
                sent_at=105.5,
                error=None,
                ledger=ActionLedgerStatus.CONFIRMED,
                effect_confirmed=True,
            ),
        )
        exit_actions: tuple[ActionRecord, ...] = ()
    else:
        snapshot = RoundObservation(
            round_no=2,
            venue=Venue.CORAL,
            assistant=AssistantRole.HANIYA,
            box=BoxType.CORAL_MECHANICAL,
            buff=FieldBuff.GOLD_DOUBLE,
            players=make_players(2),
            grid=make_grid(2),
            infos=make_infos(2),
            system_estimate=150_000,
            assets=1_000_000,
            used_instrument_this_round=InstrumentId.LARGE_IDENTIFY,
        )
        decision = InstrumentDecision(
            round_no=2,
            mode=InstrumentPolicyMode.CONDITIONAL,
            branch=InstrumentBranch.PRIMARY,
            chosen=InstrumentId.LARGE_IDENTIFY,
            conditions=evaluation,
        )
        instrument_action = _action(
            attempt_id="g1-r2-use-instrument",
            action=ActionKind.USE_INSTRUMENT,
            target=InstrumentId.LARGE_IDENTIFY.value,
            round_no=2,
            status=DispatchStatus.SENT,
            sent_at=200.25,
            error=None,
            ledger=ActionLedgerStatus.CONFIRMED,
            effect_confirmed=True,
        )
        valuation = ValuationRecord(
            price_estimate=1_010_000,
            distribution=ValueDistribution(
                mean=1_000_000,
                p10=810_000,
                p25=900_000,
                p50=990_000,
                p75=1_090_000,
                p90=1_250_000,
            ),
            point_method="median",
            config_name="config_alpha",
            known_value=500_000,
            unknown_expected_value=500_000,
            reliability=Reliability.DEGRADED,
        )
        report_check = ReportCheckRecord(
            performed=False, skip_reason=ReportSkipReason.INSUFFICIENT_TIME
        )
        bidding = BiddingRecord(
            bid_decision=400_000,
            suggest_exit=False,
            intent=BiddingIntent.STICK,
        )
        exit_decision = ExitDecision(
            round_no=2,
            strategy=ExitStrategy.THRESHOLD_PER_ROUND,
            suggest_exit=False,
            system_estimate=150_000,
            threshold=40_000,
            requested=False,
            reason=ExitDecisionReason.THRESHOLD_NOT_MET,
        )
        final_bid_plan = FinalBidPlan(
            round_no=2,
            original_bid=400_000,
            assets=1_000_000,
            final_bid=400_000,
            allowed=True,
            clamped_by_assets=False,
        )
        bid_actions = (
            _action(
                attempt_id="g1-r2-clear",
                action=ActionKind.CLEAR_BID_AMOUNT,
                target="bid_amount",
                round_no=2,
                status=DispatchStatus.SENT,
                sent_at=201.1,
                error=None,
                ledger=ActionLedgerStatus.CONFIRMED,
                effect_confirmed=True,
            ),
            _action(
                attempt_id="g1-r2-enter",
                action=ActionKind.ENTER_BID_AMOUNT,
                target="400000",
                round_no=2,
                status=DispatchStatus.SENT,
                sent_at=202.2,
                error=None,
                ledger=ActionLedgerStatus.CONFIRMED,
                effect_confirmed=True,
            ),
            _action(
                attempt_id="g1-r2-submit",
                action=ActionKind.SUBMIT_BID,
                target="400000",
                round_no=2,
                status=DispatchStatus.SENT,
                sent_at=203.3,
                error=None,
                ledger=ActionLedgerStatus.CONFIRMED,
                effect_confirmed=True,
            ),
        )
        exit_actions = ()

    return RoundRecord(
        round_no=round_no,
        final_snapshot=snapshot,
        instrument_decision=decision,
        outcome=RoundOutcome.BID_CONFIRMED,
        condition_evaluation=evaluation,
        instrument_skip_reason=None,
        instrument_action=instrument_action,
        valuation=valuation,
        report_check=report_check,
        bidding=bidding,
        exit_decision=exit_decision,
        exit_actions=exit_actions,
        final_bid_plan=final_bid_plan,
        bid_actions=bid_actions,
    )


def make_settled_record(
    *,
    game_id: str = "game-settled-0001",
    run_id: str = "run-storage-001",
    game_index: int = 1,
    started_at: datetime = DEFAULT_STARTED_AT,
    finished_at: datetime = DEFAULT_FINISHED_AT,
    config: RunConfig | None = None,
    result: GameResult = GameResult.OTHER_WON,
    winner_name: str = "我",
    deal_price: int = 1_000_000,
    actual_value: int = 1_080_000,
    profit_loss: int = 80_000,
    bonus: int = 12_345,
) -> GameRecord:
    """两回合正常结算局：R1 覆盖全部可选字段，R2 覆盖不同枚举与第二轮快照。"""
    settlement: SettlementObservation = SettlementObservation(
        result=result,
        winner_name=winner_name,
        deal_price=deal_price,
        actual_value=actual_value,
        profit_loss=profit_loss,
        bonus=bonus,
        final_grid=make_truth_grid_unsorted(),
    )
    return GameRecord(
        run_id=run_id,
        game_id=game_id,
        game_index=game_index,
        config=config if config is not None else make_rich_config(),
        started_at=started_at,
        finished_at=finished_at,
        end_kind=GameEndKind.SETTLED,
        result=settlement.result,
        rounds=(make_rich_round(1), make_rich_round(2)),
        settlement=settlement,
    )


def make_simple_confirmed_round(round_no: int) -> RoundRecord:
    """R3+ 的简化已确认回合：不用仪器、无估价/举报；用于六回合覆盖。"""
    base: RoundRecord = make_rich_round(2)
    snapshot: RoundObservation = replace(
        base.final_snapshot,
        round_no=round_no,
        used_instrument_this_round=None,
    )
    decision: InstrumentDecision = InstrumentDecision(
        round_no=round_no,
        mode=InstrumentPolicyMode.NONE,
        branch=InstrumentBranch.NONE,
        chosen=None,
        skip_reason=InstrumentSkipReason.POLICY_DISABLED,
    )
    exit_decision: ExitDecision | None = None
    if base.exit_decision is not None:
        exit_decision = replace(
            base.exit_decision,
            round_no=round_no,
            threshold=0,
            requested=False,
            reason=ExitDecisionReason.THRESHOLD_DISABLED,
        )
    final_bid_plan: FinalBidPlan | None = None
    if base.final_bid_plan is not None:
        final_bid_plan = replace(base.final_bid_plan, round_no=round_no)
    bid_actions: tuple[ActionRecord, ...] = tuple(
        replace(
            action,
            receipt=replace(action.receipt, round_no=round_no),
        )
        for action in base.bid_actions
    )
    return RoundRecord(
        round_no=round_no,
        final_snapshot=snapshot,
        instrument_decision=decision,
        outcome=RoundOutcome.BID_CONFIRMED,
        condition_evaluation=None,
        instrument_skip_reason=InstrumentSkipReason.POLICY_DISABLED,
        instrument_action=None,
        valuation=None,
        report_check=None,
        bidding=base.bidding,
        exit_decision=exit_decision,
        exit_actions=(),
        final_bid_plan=final_bid_plan,
        bid_actions=bid_actions,
    )


def make_six_round_record() -> GameRecord:
    """六回合正常结算局：R1/R2 富字段，R3–R6 简化无仪器回合。"""
    base_config: RunConfig = make_rich_config()
    policies: list[InstrumentPolicy] = list(base_config.round_instrument_policies)
    for index in (2, 3, 4, 5):
        policies[index] = no_instrument()
    config: RunConfig = replace(
        base_config,
        round_instrument_policies=tuple(policies),
        round_exit_thresholds=(50_000, 40_000, 0, 0, 0, 0),
    )
    base: GameRecord = make_settled_record(
        game_id="game-six-rounds",
        config=config,
    )
    rounds: tuple[RoundRecord, ...] = (
        make_rich_round(1),
        make_rich_round(2),
        make_simple_confirmed_round(3),
        make_simple_confirmed_round(4),
        make_simple_confirmed_round(5),
        make_simple_confirmed_round(6),
    )
    return replace(base, rounds=rounds)


def make_exited_record(
    *,
    game_id: str = "game-exited-0001",
    run_id: str = "run-storage-001",
    game_index: int = 2,
    started_at: datetime = DEFAULT_STARTED_AT,
    finished_at: datetime = DEFAULT_FINISHED_AT,
    config: RunConfig | None = None,
) -> GameRecord:
    """R1 出价确认、R2 强制退出；无结算、无最终真值网格。"""
    base_config: RunConfig = config if config is not None else make_rich_config()
    base_policies: list[InstrumentPolicy] = list(
        base_config.round_instrument_policies
    )
    base_policies[1] = no_instrument()
    exited_config: RunConfig = replace(
        base_config,
        exit_strategy=ExitStrategy.MODEL_SUGGESTION,
        round_instrument_policies=tuple(base_policies),
    )
    round1: RoundRecord = make_rich_round(1)
    round1 = replace(
        round1,
        exit_decision=ExitDecision(
            round_no=1,
            strategy=ExitStrategy.MODEL_SUGGESTION,
            suggest_exit=False,
            system_estimate=120_000,
            threshold=0,
            requested=False,
            reason=ExitDecisionReason.MODEL_DECLINED,
        ),
    )
    exit_open: ActionRecord = _action(
        attempt_id="g2-r2-open-exit",
        action=ActionKind.OPEN_EXIT_CONFIRM,
        target="exit_confirm",
        round_no=2,
        status=DispatchStatus.SENT,
        sent_at=202.5,
        error=None,
        ledger=ActionLedgerStatus.CONFIRMED,
        effect_confirmed=True,
    )
    exit_confirm: ActionRecord = _action(
        attempt_id="g2-r2-confirm-exit",
        action=ActionKind.CONFIRM_EXIT,
        target="confirm_exit",
        round_no=2,
        status=DispatchStatus.SENT,
        sent_at=203.5,
        error=None,
        ledger=ActionLedgerStatus.CONFIRMED,
        effect_confirmed=True,
    )
    round2: RoundRecord = RoundRecord(
        round_no=2,
        final_snapshot=RoundObservation(
            round_no=2,
            venue=Venue.CORAL,
            assistant=AssistantRole.HANIYA,
            box=BoxType.CORAL_MECHANICAL,
            buff=FieldBuff.GOLD_DOUBLE,
            players=make_players(2),
            grid=make_grid(2),
            infos=make_infos(2),
            system_estimate=150_000,
            assets=1_000_000,
            used_instrument_this_round=None,
        ),
        instrument_decision=InstrumentDecision(
            round_no=2,
            mode=InstrumentPolicyMode.NONE,
            branch=InstrumentBranch.NONE,
            chosen=None,
            skip_reason=InstrumentSkipReason.POLICY_DISABLED,
        ),
        outcome=RoundOutcome.EXITED,
        instrument_skip_reason=InstrumentSkipReason.POLICY_DISABLED,
        valuation=None,
        report_check=None,
        bidding=BiddingRecord(
            bid_decision=50_000,
            suggest_exit=True,
            intent=BiddingIntent.WAIT,
        ),
        exit_decision=ExitDecision(
            round_no=2,
            strategy=ExitStrategy.MODEL_SUGGESTION,
            suggest_exit=True,
            system_estimate=150_000,
            threshold=0,
            requested=True,
            reason=ExitDecisionReason.MODEL_SUGGESTED,
        ),
        exit_actions=(exit_open, exit_confirm),
        final_bid_plan=None,
        bid_actions=(),
    )
    return GameRecord(
        run_id=run_id,
        game_id=game_id,
        game_index=game_index,
        config=exited_config,
        started_at=started_at,
        finished_at=finished_at,
        end_kind=GameEndKind.EXITED,
        result=None,
        rounds=(round1, round2),
        settlement=None,
    )


def make_round_one_exit_record() -> GameRecord:
    """第一回合就强制退出的最小 EXITED 局：无估价/出价/提交/真值。"""
    base_config: RunConfig = make_rich_config()
    config: RunConfig = replace(
        base_config,
        exit_strategy=ExitStrategy.MODEL_SUGGESTION,
        round_instrument_policies=tuple(no_instrument() for _ in range(6)),
    )
    record: GameRecord = GameRecord(
        run_id="run-exit-r1",
        game_id="game-exit-r1",
        game_index=1,
        config=config,
        started_at=DEFAULT_STARTED_AT,
        finished_at=DEFAULT_FINISHED_AT,
        end_kind=GameEndKind.EXITED,
        result=None,
        rounds=(
            RoundRecord(
                round_no=1,
                final_snapshot=RoundObservation(
                    round_no=1,
                    venue=Venue.CORAL,
                    assistant=AssistantRole.HANIYA,
                    box=BoxType.CORAL_MECHANICAL,
                    buff=FieldBuff.GOLD_DOUBLE,
                    players=make_players(1),
                    grid=make_grid(1),
                    infos=make_infos(1),
                    system_estimate=120_000,
                    assets=1_000_000,
                ),
                instrument_decision=InstrumentDecision(
                    round_no=1,
                    mode=InstrumentPolicyMode.NONE,
                    branch=InstrumentBranch.NONE,
                    chosen=None,
                    skip_reason=InstrumentSkipReason.POLICY_DISABLED,
                ),
                outcome=RoundOutcome.EXITED,
                instrument_skip_reason=InstrumentSkipReason.POLICY_DISABLED,
                exit_decision=ExitDecision(
                    round_no=1,
                    strategy=ExitStrategy.MODEL_SUGGESTION,
                    suggest_exit=True,
                    system_estimate=120_000,
                    threshold=0,
                    requested=True,
                    reason=ExitDecisionReason.MODEL_SUGGESTED,
                ),
                exit_actions=(
                    _action(
                        attempt_id="g-r1-exit-open",
                        action=ActionKind.OPEN_EXIT_CONFIRM,
                        target="exit_confirm",
                        round_no=1,
                        status=DispatchStatus.SENT,
                        sent_at=10.0,
                        error=None,
                        ledger=ActionLedgerStatus.CONFIRMED,
                        effect_confirmed=True,
                    ),
                    _action(
                        attempt_id="g-r1-exit-confirm",
                        action=ActionKind.CONFIRM_EXIT,
                        target="confirm_exit",
                        round_no=1,
                        status=DispatchStatus.SENT,
                        sent_at=11.0,
                        error=None,
                        ledger=ActionLedgerStatus.CONFIRMED,
                        effect_confirmed=True,
                    ),
                ),
            ),
        ),
        settlement=None,
    )
    return record


def with_config(record: GameRecord, config: RunConfig) -> GameRecord:
    """替换配置并同步每回合快照的场地/角色，保持夹具语义一致。"""
    rounds: tuple[RoundRecord, ...] = tuple(
        replace(
            round_record,
            final_snapshot=replace(
                round_record.final_snapshot,
                venue=config.venue,
                assistant=config.assistant,
            ),
        )
        for round_record in record.rounds
    )
    return replace(record, config=config, rounds=rounds)


def config_variant(
    config: RunConfig,
    *,
    venue: Venue | None = None,
    assistant: AssistantRole | None = None,
    valuation_model_id: str | None = None,
    valuation_config: str | None = None,
    bidding_model_id: str | None = None,
) -> RunConfig:
    """按需替换配置字段；字段为 None 表示沿用。"""
    new_valuation_model_id: str = (
        config.valuation_model_id
        if valuation_model_id is None
        else valuation_model_id
    )
    new_valuation_config: str = (
        config.valuation_config if valuation_config is None else valuation_config
    )
    new_bidding_model_id: str = (
        config.bidding_model_id if bidding_model_id is None else bidding_model_id
    )
    new_provenance: RunProvenance | None = None
    if config.provenance is not None:
        new_provenance = replace(
            config.provenance,
            valuation_model=replace(
                config.provenance.valuation_model,
                model_id=new_valuation_model_id,
                config_name=new_valuation_config,
            ),
            bidding_model=replace(
                config.provenance.bidding_model,
                model_id=new_bidding_model_id,
            ),
        )
    return replace(
        config,
        venue=config.venue if venue is None else venue,
        assistant=config.assistant if assistant is None else assistant,
        valuation_model_id=new_valuation_model_id,
        valuation_config=new_valuation_config,
        bidding_model_id=new_bidding_model_id,
        provenance=new_provenance,
    )


def with_box_buff(
    record: GameRecord, *, box: BoxType | None, buff: FieldBuff | None
) -> GameRecord:
    rounds: tuple[RoundRecord, ...] = tuple(
        replace(
            round_record,
            final_snapshot=replace(
                round_record.final_snapshot, box=box, buff=buff
            ),
        )
        for round_record in record.rounds
    )
    return replace(record, rounds=rounds)


def with_settlement(
    record: GameRecord, settlement: SettlementObservation
) -> GameRecord:
    """仅用于正常结算局；同步 result 对象必须与 settlement.result 同一枚举。"""
    return replace(record, result=settlement.result, settlement=settlement)


def expected_canonical(record: GameRecord) -> GameRecord:
    """测试侧独立定义真值网格的行优先排序，不调用生产规范化函数。"""
    if record.settlement is None:
        return record
    ordered: tuple[GridItem, ...] = tuple(
        sorted(record.settlement.final_grid, key=_truth_sort_key)
    )
    return replace(
        record,
        settlement=replace(record.settlement, final_grid=ordered),
    )


def _truth_sort_key(item: GridItem) -> tuple[int, int, int]:
    if item.pos is not None:
        return (item.pos.row, item.pos.col, 0)
    display: GridPos | None = item.display
    if display is None:
        raise AssertionError("测试 GridItem 必须带 pos 或 display")
    return (display.row, display.col, 1)


def set_game_times(
    record: GameRecord,
    *,
    started_at: datetime,
    finished_at: datetime,
) -> GameRecord:
    return replace(record, started_at=started_at, finished_at=finished_at)


def make_minimal_config() -> RunConfig:
    """压力测试/最小局的轻配置：六回合不用仪器、无预算调整、默认时序。"""
    return RunConfig(
        venue=Venue.SEA_SHELL,
        assistant=AssistantRole.ADLER,
        instrument_group=InstrumentGroup.GENERAL_ADVANCED,
        budget_rule=BudgetRule(),
        round_instrument_policies=tuple(no_instrument() for _ in range(6)),
        exit_strategy=ExitStrategy.NEVER,
        round_exit_thresholds=(0, 0, 0, 0, 0, 0),
    )


def make_stress_template() -> GameRecord:
    """最小一回合 SETTLED 模板；10,000 局压力测试用 replace 改 id/时间后保存。"""
    players: tuple[Player, ...] = (
        Player(
            name="我",
            assistant=AssistantRole.ADLER,
            is_myself=True,
            has_exited=False,
            bidding_history=(0, 0, 0, 0, 0, 0),
            instrument_history=(0, 0, 0, 0, 0, 0),
        ),
        Player(
            name="对手1",
            assistant=AssistantRole.HANIYA,
            is_myself=False,
            has_exited=False,
            bidding_history=(0, 0, 0, 0, 0, 0),
            instrument_history=(0, 0, 0, 0, 0, 0),
        ),
        Player(
            name="对手2",
            assistant=AssistantRole.XIAOZHI,
            is_myself=False,
            has_exited=False,
            bidding_history=(0, 0, 0, 0, 0, 0),
            instrument_history=(0, 0, 0, 0, 0, 0),
        ),
        Player(
            name="对手3",
            assistant=AssistantRole.UNKNOWN,
            is_myself=False,
            has_exited=False,
            bidding_history=(0, 0, 0, 0, 0, 0),
            instrument_history=(0, 0, 0, 0, 0, 0),
        ),
    )
    grid: tuple[GridItem, ...] = (
        GridItem(
            pos=GridPos(0, 0),
            shape=GridShape(1, 1),
            item_id=1,
            value=100_000,
            quality=Quality.RED,
            item_type=ItemType.ANOMALY,
        ),
        GridItem(display=GridPos(0, 1), item_id=31, quality=Quality.GOLD),
    )
    round_record: RoundRecord = RoundRecord(
        round_no=1,
        final_snapshot=RoundObservation(
            round_no=1,
            venue=Venue.SEA_SHELL,
            assistant=AssistantRole.ADLER,
            box=BoxType.SHELL_COMPLETE,
            buff=FieldBuff.STANDARD,
            players=players,
            grid=grid,
            infos=(
                TotalCells(n=2, is_public=True),
                TotalCount(n=2, is_public=True),
            ),
            system_estimate=1_000,
            assets=10_000,
        ),
        instrument_decision=InstrumentDecision(
            round_no=1,
            mode=InstrumentPolicyMode.NONE,
            branch=InstrumentBranch.NONE,
            chosen=None,
            skip_reason=InstrumentSkipReason.POLICY_DISABLED,
        ),
        outcome=RoundOutcome.BID_CONFIRMED,
        instrument_skip_reason=InstrumentSkipReason.POLICY_DISABLED,
        bidding=BiddingRecord(
            bid_decision=1_000,
            suggest_exit=False,
            intent=BiddingIntent.WAIT,
        ),
        final_bid_plan=FinalBidPlan(
            round_no=1,
            original_bid=1_000,
            assets=10_000,
            final_bid=1_000,
            allowed=True,
            clamped_by_assets=False,
        ),
        bid_actions=(
            _action(
                attempt_id="stress-r1-submit",
                action=ActionKind.SUBMIT_BID,
                target="1000",
                round_no=1,
                status=DispatchStatus.SENT,
                sent_at=1.5,
                error=None,
                ledger=ActionLedgerStatus.CONFIRMED,
                effect_confirmed=True,
            ),
        ),
    )
    return GameRecord(
        run_id="run-stress",
        game_id="game-stress-00000",
        game_index=1,
        config=make_minimal_config(),
        started_at=DEFAULT_STARTED_AT,
        finished_at=DEFAULT_FINISHED_AT,
        end_kind=GameEndKind.SETTLED,
        result=GameResult.OTHER_WON,
        rounds=(round_record,),
        settlement=SettlementObservation(
            result=GameResult.OTHER_WON,
            winner_name="对手1",
            deal_price=1_000,
            actual_value=1_100,
            profit_loss=100,
            bonus=0,
            final_grid=grid,
        ),
    )
