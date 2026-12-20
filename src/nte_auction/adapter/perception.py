"""P3 真实感知结果 → 领域观测 / 模型输入的安全适配器。

职责边界：
- 只接受已由感知层解释出的 ``ScreenRead`` 与通过完整/对账校验的 ``GridCaptureResult``；
- 校验“同一回合 / 完整 / 对账通过 / 必填字段存在”，绝不把半页网格、缺失的
  buff、未读到的等级或公示动画中间帧当成完整观测；
- 真正的模型输入仍由 :mod:`nte_auction.adapter.inputs` 的纯函数构造，不在这里
  重复实现预算、总格数或高价值身份规则。

``SettlementObservation`` 需要 ``self_name`` 才能区分“我拿下 / 别人拿下”；该
信息来自上一回合观测或运行上下文，不会从结算单帧猜。``ReportObservation`` 只
包含当前版本的对手三行，由上一回合的玩家顺序/昵称映射到 0..3 玩家索引。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence

from nte_auction.adapter.inputs import (
    build_bidding_input,
    build_estimation_input,
)
from nte_auction.domain.enums import GameResult, InstrumentId, PageKind
from nte_auction.domain.observations import (
    BidAmountObservation,
    PageObservation,
    PlayerLevelObservation,
    ReportObservation,
    RoundObservation,
    SettlementObservation,
    SetupObservation,
)
from nte_auction.models.bidding import (
    AssistantRole,
    BiddingModelInput,
    BudgetRule,
    Player,
)
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
)
from nte_auction.perception.frame import FrameQuality
from nte_auction.perception.grid import (
    GridCaptureResult,
    GridReconciliationStatus,
)
from nte_auction.perception.hud import (
    BidAmountHudObservation,
    ReportHudObservation,
    ReportRowObservation,
    RoundHudObservation,
    ScreenRead,
    SettlementHudObservation,
    SetupHudObservation,
)
from nte_auction.perception.observations import (
    InstrumentPanelObservation,
    RoundDisplayMode,
)
from nte_auction.perception.page import HomeOverlay, RoundOverlay

__all__: list[str] = [
    "PerceptionAssemblyError",
    "page_observation_from_read",
    "round_observation_from_read",
    "estimation_input_from_read",
    "bidding_input_from_read",
    "bid_amount_observation_from_read",
    "report_observation_from_read",
    "settlement_observation_from_read",
    "setup_observation_from_read",
]


class PerceptionAssemblyError(ValueError):
    """感知结果不足以安全构造领域观测/模型输入。"""


def page_observation_from_read(
    read: ScreenRead,
    quality: FrameQuality,
) -> PageObservation:
    """把页面匹配 + 帧质量标记组装为中枢使用的 ``PageObservation``。"""
    _require_read(read)
    if not isinstance(quality, FrameQuality):
        raise PerceptionAssemblyError("quality 必须是 FrameQuality")
    return PageObservation(
        page=read.page.page,
        round_no=read.page.round_no,
        stable=quality.stable,
        foreground=quality.foreground,
        window_ok=quality.window_ok,
    )


def bid_amount_observation_from_read(
    read: ScreenRead,
    quality: FrameQuality,
) -> BidAmountObservation | None:
    """出价输入层读屏 → 中枢 ``BidAmountObservation``；未读到/不可信结构时返回 None。

    - 仅回合页 ``BID_ENTRY`` 且 ``bid_amount_hud.read_ok=True`` 才可返回；
    - ``empty=True`` 的合法空输入用 ``amount=0`` 返回（自动化会与正数目标比对为
      不一致再清空重输，不会把 0 当作“没读到”而跳过比对）；
    - 帧的 ``stable/foreground/window_ok`` 原样带出；中枢以 ``is_trustworthy``
      再决定是否接受。读取失败、页面/回合不一致返回 None，绝不猜金额；
    - 本函数不校验资产上限或“与提交目标相等”，那是中枢的职责。
    """
    _require_read(read)
    if not isinstance(quality, FrameQuality):
        raise PerceptionAssemblyError("bid_amount_observation_from_read 需要 FrameQuality")
    hud: BidAmountHudObservation | None = read.bid_amount_hud
    if (
        read.page.page is not PageKind.AUCTION_ROUND
        or hud is None
        or not hud.read_ok
    ):
        return None
    if hud.page is not read.page.page or hud.round_no != read.page.round_no:
        return None
    try:
        return BidAmountObservation(
            page=hud.page,
            round_no=hud.round_no,
            amount=hud.amount,
            stable=quality.stable,
            foreground=quality.foreground,
            window_ok=quality.window_ok,
        )
    except ValueError as exc:
        raise PerceptionAssemblyError(
            f"出价金额观测不满足领域契约：{exc}"
        ) from exc


def round_observation_from_read(
    read: ScreenRead,
    grid: GridCaptureResult,
    *,
    assistant: AssistantRole | None = None,
    require_verified: bool = True,
    used_instrument_this_round: InstrumentId | None = None,
) -> RoundObservation:
    """把同回合的屏幕读取与整仓网格合成 ``RoundObservation``。

    - 要求页面为 ``AUCTION_ROUND``、处于正常槽位布局且历史读取完整（公示动画
      中间/完整帧都没有历史槽，不能当完整回合快照）；
    - 要求网格 ``round_no`` 与 HUD 回合号一致、识别结构完整且（默认）对账精确通过；
    - 要求 ``buff``、``venue`` 已知；``system_estimate`` 可为 0（公共契约的未知）；
    - ``assistant`` 可传上一帧 Setup 读到的本人帮手，用于补齐 HUD 画面不提供的
      角色；不传则保持 ``UNKNOWN``。其它玩家角色仍为 ``UNKNOWN``。
    - ``used_instrument_this_round``：P3 当前版本画面没有可靠可分离的“本回合已用
      哪件仪器”字段，默认 None；P4/P7 若已由自己刚发出的动作/回执确认，可显式
      传入（不从中央情报文案猜）。
    """
    _require_read(read)
    if not isinstance(grid, GridCaptureResult):
        raise PerceptionAssemblyError("grid 必须是 GridCaptureResult")
    hud: RoundHudObservation | None = read.round_hud
    if read.page.page is not PageKind.AUCTION_ROUND or hud is None:
        raise PerceptionAssemblyError(
            f"当前页面 {read.page.page.value} 不是可组装回合观测的 AUCTION_ROUND"
        )
    if read.page.round_no != hud.round_no:
        raise PerceptionAssemblyError(
            f"页面回合 {read.page.round_no} 与 HUD 回合 {hud.round_no} 不一致"
        )
    if hud.overlay is not RoundOverlay.NONE:
        raise PerceptionAssemblyError(
            f"回合页存在弹层 {hud.overlay.value}（如出价输入），不能当完整回合快照"
        )
    _ensure_only_benign_round_issues(hud.issues)
    _ensure_only_benign_round_issues(read.issues)
    effective_assistant: AssistantRole = hud.assistant
    if assistant is not None:
        if not isinstance(assistant, AssistantRole):
            raise PerceptionAssemblyError("assistant 必须是 AssistantRole 或 None")
        effective_assistant = assistant

    if hud.round_no != grid.round_no:
        raise PerceptionAssemblyError(
            f"页面回合 {hud.round_no} 与网格采集回合 {grid.round_no} 不一致，"
            "拒绝拼装跨回合观测"
        )
    if grid.round_no == 0:
        raise PerceptionAssemblyError("网格采集未带回合号，无法校验同回合")
    if not grid.complete:
        reason: str = (
            f"网格结构不完整：complete={grid.complete}, "
            f"verified={grid.verified}, status={grid.reconciliation.status.value}, "
            f"delta={grid.reconciliation.delta}"
        )
        if grid.issues:
            reason += "；" + "；".join(grid.issues[:3])
        raise PerceptionAssemblyError(reason)
    if require_verified and (
        not grid.verified
        or grid.reconciliation.status is not GridReconciliationStatus.EXACT
        or grid.reconciliation.delta != 0
    ):
        reason = (
            f"网格未通过对账：verified={grid.verified}, "
            f"status={grid.reconciliation.status.value}, "
            f"delta={grid.reconciliation.delta}"
        )
        if grid.issues:
            reason += "；" + "；".join(grid.issues[:3])
        raise PerceptionAssemblyError(reason)
    if hud.display_mode is not RoundDisplayMode.NORMAL or not hud.history_complete:
        raise PerceptionAssemblyError(
            "回合页处于公示动画或历史槽读取不完整，不能作为完整回合观测"
        )
    if hud.buff is None:
        raise PerceptionAssemblyError("回合页未读到 buff，拒绝补默认值")
    if hud.venue is None:
        raise PerceptionAssemblyError("回合页未读到会场（box 未识别），拒绝构造观测")
    if grid.system_estimate != hud.system_estimate:
        raise PerceptionAssemblyError(
            f"页面当前估价 {hud.system_estimate} 与网格对账估价 "
            f"{grid.system_estimate} 不一致"
        )
    if grid.buff is not None and grid.buff is not hud.buff:
        raise PerceptionAssemblyError(
            f"页面 buff {hud.buff.value} 与网格采集 buff {grid.buff.value} 不一致"
        )

    players: tuple[Player, ...] = hud.players
    self_count: int = sum(1 for player in players if player.is_myself)
    if len(players) != 4 or self_count != 1:
        raise PerceptionAssemblyError("HUD 玩家必须恰好 4 人且恰好一名 is_myself")
    for player in players:
        for index in range(hud.round_no - 1, 6):
            if player.bidding_history[index] != 0:
                raise PerceptionAssemblyError(
                    f"玩家 {player.name!r} 的当前/未来回合历史占位非 0，拒绝当作完整观测"
                )
        for index in range(6):
            if player.instrument_history[index] != 0:
                raise PerceptionAssemblyError(
                    "instrument_history 目前只支持占位 0；遇到非 0 值不擅自解释"
                )

    contextual_players: tuple[Player, ...] = players
    if effective_assistant is not AssistantRole.UNKNOWN:
        from dataclasses import replace

        contextual_players = tuple(
            replace(player, assistant=effective_assistant) if player.is_myself else player
            for player in players
        )

    try:
        return RoundObservation(
            round_no=hud.round_no,
            venue=hud.venue,
            assistant=effective_assistant,
            box=hud.box,
            buff=hud.buff,
            players=contextual_players,
            grid=grid.items,
            infos=hud.infos,
            system_estimate=hud.system_estimate,
            assets=hud.assets,
            used_instrument_this_round=used_instrument_this_round,
        )
    except ValueError as exc:
        raise PerceptionAssemblyError(f"回合观测不满足领域契约：{exc}") from exc


def estimation_input_from_read(
    read: ScreenRead,
    grid: GridCaptureResult,
    *,
    assistant: AssistantRole | None = None,
    require_verified: bool = True,
) -> EstimationModelInput:
    """同回合感知结果 → ``EstimationModelInput``（复用 P2 装配器）。"""
    observation: RoundObservation = round_observation_from_read(
        read,
        grid,
        assistant=assistant,
        require_verified=require_verified,
    )
    return build_estimation_input(observation)


def bidding_input_from_read(
    read: ScreenRead,
    grid: GridCaptureResult,
    valuation_output: EstimationModelOutput,
    budget_rule: BudgetRule,
    *,
    players: Sequence[Player] | None = None,
    assistant: AssistantRole | None = None,
    require_verified: bool = True,
    own_bidding_history: Sequence[int] | None = None,
) -> BiddingModelInput:
    """同回合感知结果 + 估价输出 + 公共预算 → ``BiddingModelInput``。

    ``players`` 可传经举报检查/退出逻辑合并后的玩家；默认使用 HUD 观测到的 4 人。
    ``own_bidding_history`` 用于“天黑了第 2 回合起”：此时屏幕历史是名次，必须由
    调用方另行提供本人实际出价金额；不提供会拒绝，而不是把名次当金额。
    """
    observation: RoundObservation = round_observation_from_read(
        read,
        grid,
        assistant=assistant,
        require_verified=require_verified,
    )
    effective_players: tuple[Player, ...] = (
        tuple(players) if players is not None else observation.players
    )
    if not isinstance(valuation_output, EstimationModelOutput):
        raise PerceptionAssemblyError("valuation_output 必须是 EstimationModelOutput")
    if not isinstance(budget_rule, BudgetRule):
        raise PerceptionAssemblyError("budget_rule 必须是 BudgetRule")
    try:
        return build_bidding_input(
            observation,
            valuation_output,
            budget_rule,
            effective_players,
            own_bidding_history=own_bidding_history,
        )
    except ValueError as exc:
        raise PerceptionAssemblyError(f"出价输入不满足模型契约：{exc}") from exc


def report_observation_from_read(
    report_read: ScreenRead,
    round_read: ScreenRead,
) -> ReportObservation:
    """把举报界面的 3 行对手等级映射为按玩家索引排列的 ``ReportObservation``。

    当前版本举报页不含自己。三行昵称都必须唯一匹配上一回合的非自己玩家；匹配
    不了、重名或行数不符一律拒绝，不按玩家位置顺序猜。任一行等级未成功读取时
    拒绝，绝不把读取失败当成等级 0（那会误判为已退出）。
    """
    _require_read(report_read)
    _require_read(round_read)
    report_hud: ReportHudObservation | None = report_read.report_hud
    round_hud: RoundHudObservation | None = round_read.round_hud
    if report_read.page.page is not PageKind.REPORT or report_hud is None:
        raise PerceptionAssemblyError("report_read 不是可用的举报界面读取结果")
    if round_read.page.page is not PageKind.AUCTION_ROUND or round_hud is None:
        raise PerceptionAssemblyError("round_read 不是可用的回合页面读取结果")
    players: tuple[Player, ...] = round_hud.players
    if len(players) != 4:
        raise PerceptionAssemblyError("上一回合玩家必须恰好 4 人")
    non_self_indices: tuple[int, ...] = tuple(
        index for index, player in enumerate(players) if not player.is_myself
    )
    if len(non_self_indices) != 3:
        raise PerceptionAssemblyError("上一回合必须恰好一名自己、三名对手")
    rows: tuple[ReportRowObservation, ...] = report_hud.rows
    if len(rows) != len(non_self_indices):
        raise PerceptionAssemblyError(
            f"举报界面读到 {len(rows)} 行，但上一回合有 {len(non_self_indices)} 名对手；"
            "不完整/多出的举报行不能用于退出判定"
        )
    for row in rows:
        if not row.level_read_ok:
            raise PerceptionAssemblyError(
                f"举报界面 UID={row.uid!r} 的等级未成功读取，不能当作 0/已退出"
            )
    if any("等级未读到" in issue for issue in report_hud.issues):
        raise PerceptionAssemblyError("举报界面存在未读到的等级，拒绝映射为退出证据")

    mapping: dict[int, int] = {}
    used_indices: set[int] = set()
    name_mapping_ok: bool = True
    for row_index, row in enumerate(rows):
        candidates: list[int] = [
            index
            for index in non_self_indices
            if index not in used_indices
            and _display_names_match(players[index].name, row.name)
        ]
        if len(candidates) == 1:
            mapping[row_index] = candidates[0]
            used_indices.add(candidates[0])
        else:
            name_mapping_ok = False
            break
    if not name_mapping_ok or len(mapping) != len(rows):
        raise PerceptionAssemblyError(
            "举报界面存在无法与上一回合非自己玩家唯一匹配的昵称；"
            "拒绝按位置猜测退出对象"
        )
    ordered_indices: tuple[int, ...] = tuple(
        mapping[row_index] for row_index in range(len(rows))
    )

    levels: list[PlayerLevelObservation] = []
    for row_index, row in enumerate(rows):
        levels.append(
            PlayerLevelObservation(
                player_index=ordered_indices[row_index],
                level=row.level,
            )
        )
    try:
        return ReportObservation(levels=tuple(levels))
    except ValueError as exc:
        raise PerceptionAssemblyError(f"举报观测不满足领域契约：{exc}") from exc


def settlement_observation_from_read(
    settlement_read: ScreenRead,
    grid: GridCaptureResult,
    *,
    self_name: str,
    require_verified_grid: bool = True,
    expected_round: int = 0,
) -> SettlementObservation:
    """结算屏 + 全揭示网格 + 已知自己昵称 → ``SettlementObservation``。

    - ``self_name`` 必填，用于把胜者昵称映射为 ``SELF_WON / OTHER_WON``；
      “流拍”需要额外证据，当前版本未提供截图，不凭空推断；
    - 默认要求结算网格完整且对账精确（避免把错误真值写入后续历史库）；
    - ``expected_round`` 非 0 时校验网格回合号。
    """
    _require_read(settlement_read)
    if not isinstance(grid, GridCaptureResult):
        raise PerceptionAssemblyError("grid 必须是 GridCaptureResult")
    hud: SettlementHudObservation | None = settlement_read.settlement_hud
    if settlement_read.page.page is not PageKind.AUCTION_SETTLEMENT or hud is None:
        raise PerceptionAssemblyError("settlement_read 不是可用的结算界面读取结果")
    if not isinstance(self_name, str) or not self_name.strip():
        raise PerceptionAssemblyError("结算组装必须提供非空 self_name（来自上一回合/运行上下文）")
    self_name = self_name.strip()

    _raise_if_unread(
        hud.issues,
        ("winner_name", "deal_price", "actual_value", "profit_loss", "bonus"),
        "结算",
    )
    if expected_round != 0 and grid.round_no != expected_round:
        raise PerceptionAssemblyError(
            f"结算网格回合 {grid.round_no} 与期望回合 {expected_round} 不一致"
        )
    if hud.actual_value != grid.system_estimate and grid.system_estimate != 0:
        raise PerceptionAssemblyError(
            f"结算屏实际价值 {hud.actual_value} 与网格对账当前估价 "
            f"{grid.system_estimate} 不一致"
        )
    if not grid.complete:
        raise PerceptionAssemblyError(
            "结算全揭示网格识别转换结构不完整："
            f"complete=False, status={grid.reconciliation.status.value}；"
            "不能作为真值写入历史库"
        )
    if require_verified_grid and (
        not grid.verified
        or grid.reconciliation.status is not GridReconciliationStatus.EXACT
        or grid.reconciliation.delta != 0
    ):
        raise PerceptionAssemblyError(
            "结算全揭示网格未通过完整性/对账校验："
            f"complete={grid.complete}, status={grid.reconciliation.status.value}, "
            f"delta={grid.reconciliation.delta}；不得作为真值写入历史库"
        )

    if hud.profit_loss != hud.actual_value - hud.deal_price:
        raise PerceptionAssemblyError(
            f"结算利润不等于实际价值-成交价：{hud.profit_loss} != "
            f"{hud.actual_value - hud.deal_price}"
        )
    if hud.system_estimate != 0 and hud.actual_value != hud.system_estimate:
        raise PerceptionAssemblyError(
            f"结算实际价值 {hud.actual_value} 与当前估价 {hud.system_estimate} 不一致"
        )
    for issue in hud.issues:
        if "不一致" in issue or "矛盾" in issue:
            raise PerceptionAssemblyError(f"结算 HUD 存在未解决的一致性告警：{issue}")

    winner_name: str = hud.winner_name.strip()
    if not winner_name:
        raise PerceptionAssemblyError("结算胜者昵称为空：无法区分流拍与 OCR 漏读")
    winner_key: str = _normalize_display_name(winner_name)
    self_key: str = _normalize_display_name(self_name)
    if not winner_key or not self_key:
        raise PerceptionAssemblyError(
            f"胜者昵称/self_name 归一化后为空（winner={winner_name!r}, self={self_name!r}），"
            "无法安全判定 SELF_WON/OTHER_WON"
        )
    if winner_key == self_key:
        result: GameResult = GameResult.SELF_WON
    else:
        result = GameResult.OTHER_WON
    try:
        return SettlementObservation(
            result=result,
            winner_name=winner_name,
            deal_price=hud.deal_price,
            actual_value=hud.actual_value,
            profit_loss=hud.profit_loss,
            bonus=hud.bonus,
            final_grid=grid.items,
        )
    except ValueError as exc:
        raise PerceptionAssemblyError(f"结算观测不满足领域契约：{exc}") from exc


def setup_observation_from_read(
    read: ScreenRead,
    *,
    available_instrument_ids: tuple[InstrumentId, ...] | None = None,
    instrument_panel: InstrumentPanelObservation | None = None,
) -> SetupObservation:
    """拍卖主页读屏 + 由仪器组弹层/后续手读到的可用仪器 → ``SetupObservation``。

    ``available_instrument_ids`` 属于仪器栏弹层的“已使用”语义（P4 补充读取），
    不从 group 猜测。三种合法输入：

    - 未装备：HUD ``instrument_group_absent_confirmed=True`` 且 group=None，
      available 为空（可不传或传 ``()``），返回合法的“未装备仪器组”观测；
    - 已装备且有可用：显式传非空 ``available_instrument_ids``（向后兼容）；
    - 已装备且**全部已使用**：必须同时传 ``instrument_panel``，且
      ``panel.complete=True``、``panel.group`` 与 HUD 一致、无阻断 issue；
      此时 ``available=()`` 是合法完整结果。仅传空 tuple 而没有完整面板证据
      会拒绝——空 tuple 本身不能区分“全部已使用”与“没读到”。
    """
    _require_read(read)
    hud: SetupHudObservation | None = read.setup_hud
    if read.page.page is not PageKind.AUCTION_HOME or hud is None:
        raise PerceptionAssemblyError("read 不是拍卖主页的读取结果")
    if instrument_panel is not None and not isinstance(
        instrument_panel, InstrumentPanelObservation
    ):
        raise PerceptionAssemblyError(
            "instrument_panel 必须是 InstrumentPanelObservation 或 None"
        )
    if available_instrument_ids is not None and not isinstance(
        available_instrument_ids, tuple
    ):
        raise PerceptionAssemblyError("available_instrument_ids 必须是 tuple 或 None")
    if hud.overlay is not HomeOverlay.NONE:
        raise PerceptionAssemblyError(
            f"拍卖主页存在弹层 {hud.overlay.value}，不能当作可核对的主页准备状态"
        )
    if hud.venue is None:
        raise PerceptionAssemblyError("拍卖主页未读到当前会场，不能构造 SetupObservation")
    if hud.assistant is AssistantRole.UNKNOWN:
        raise PerceptionAssemblyError("拍卖主页未读到角色/竞拍帮手")
    if hud.instrument_group is None and not hud.instrument_group_absent_confirmed:
        raise PerceptionAssemblyError(
            "拍卖主页既未读到仪器组，也未确认“请选择仪器组合”未装备占位"
        )
    effective_available: tuple[InstrumentId, ...]
    if hud.instrument_group is None:
        if instrument_panel is not None:
            raise PerceptionAssemblyError(
                "HUD 确认未装备仪器组，不能同时提供已装备组面板观测"
            )
        if available_instrument_ids not in (None, ()):
            raise PerceptionAssemblyError(
                "未装备仪器组时 available_instrument_ids 必须为空，不能虚报可用仪器"
            )
        effective_available = ()
    elif instrument_panel is not None:
        if instrument_panel.group is not hud.instrument_group:
            raise PerceptionAssemblyError(
                f"仪器面板的组 {instrument_panel.group!r} 与主页 HUD 的 "
                f"{hud.instrument_group.value!r} 不一致"
            )
        if not instrument_panel.complete or instrument_panel.issues:
            raise PerceptionAssemblyError(
                "仪器面板不完整或存在阻断 issue，不能据此确认可用仪器（包括全部已使用）"
            )
        if (
            available_instrument_ids is not None
            and available_instrument_ids
            != instrument_panel.available_instrument_ids
        ):
            raise PerceptionAssemblyError(
                "available_instrument_ids 与完整仪器面板的可用列表不一致"
            )
        effective_available = instrument_panel.available_instrument_ids
    elif not available_instrument_ids:
        raise PerceptionAssemblyError(
            "已装备仪器组时 available_instrument_ids 不能为空；"
            "若完整面板确认全部已使用，请传 instrument_panel=完整面板观测"
        )
    else:
        effective_available = available_instrument_ids

    validated_instruments: list[InstrumentId] = []
    for item in effective_available:
        if not isinstance(item, InstrumentId):
            raise PerceptionAssemblyError("available_instrument_ids 元素必须是 InstrumentId")
        validated_instruments.append(item)
    try:
        return SetupObservation(
            venue=hud.venue,
            assistant=hud.assistant,
            instrument_group=hud.instrument_group,
            available_instrument_ids=tuple(validated_instruments),
            assets=hud.assets,
        )
    except ValueError as exc:
        raise PerceptionAssemblyError(f"准备页观测不满足领域契约：{exc}") from exc


# ── 内部辅助 ───────────────────────────────────────────────────────────────


def _require_read(read: ScreenRead) -> None:
    if not isinstance(read, ScreenRead):
        raise PerceptionAssemblyError("需要 ScreenRead（由 ReadOnlyInterpreter.interpret 得到）")


def _ensure_only_benign_round_issues(issues: tuple[str, ...]) -> None:
    """回合页只允许“局内无法映射官方角色名”这一条已知无害 issue；其余拒绝。"""
    blocking: list[str] = [
        issue
        for issue in issues
        if not issue.startswith("assistant:")
    ]
    if blocking:
        raise PerceptionAssemblyError(
            "回合 HUD 存在未解决的质量问题，拒绝组装完整观测："
            + "；".join(blocking)
        )


def _raise_if_unread(
    issues: tuple[str, ...],
    required_fields: tuple[str, ...],
    screen_label: str,
) -> None:
    missing: list[str] = []
    for issue in issues:
        for field in required_fields:
            if issue.startswith(field + ":") and "未读到" in issue:
                missing.append(field)
                break
    if missing:
        raise PerceptionAssemblyError(
            f"{screen_label}关键字段未读到：{', '.join(sorted(set(missing)))}，"
            "拒绝使用缺省 0 构造观测"
        )


def _normalize_display_name(name: str) -> str:
    normalized: str = unicodedata.normalize("NFKC", name).lower()
    kept: list[str] = []
    for char in normalized:
        if char.isspace():
            continue
        if char in "「」『』（）()！!“”\"'·-—–_：:，,。.":
            continue
        kept.append(char)
    return "".join(kept)


def _display_names_match(player_name: str, row_name: str) -> bool:
    player_text: str = _normalize_display_name(player_name)
    row_text: str = _normalize_display_name(row_name)
    if not player_text or not row_text:
        return False
    if player_text == row_text:
        return True
    # 举报行可能把昵称与称号/徽章 OCR 成一行；只在短名是长文本的完整子串时匹配。
    if len(player_text) >= 1 and player_text in row_text:
        return True
    return False
