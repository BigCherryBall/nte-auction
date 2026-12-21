"""P7 实机会话装配：真实眼睛/手/环境/模型/存储/账本 → ``AutomationEngine``。

唯一生产装配入口是 :class:`RealRunSessionFactory`。UI 每次开始都传入刚构建的
``BuiltRun.assembly``；工厂核对它与 ``RunConfig.provenance`` 完全一致后才构造
引擎，确保模型快照/权重摘要与实际运行的估价/出价模型是同一组实例。

本模块不依赖 Qt；实际 OCR/输入在 :mod:`live_eye` 与 ``agent.GameHand``。测试可
注入重建器/观察器/环境/账本，以离线假端口验证装配与失败路径，不触碰游戏。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path

from nte_auction.agent.hand import GameHand
from nte_auction.automation.action_ledger import JsonActionLedger
from nte_auction.automation.engine import AutomationEngine
from nte_auction.automation.ports import (
    ActionLedgerPort,
    ClockPort,
    EnvironmentPort,
    GameStorePort,
    HandPort,
    SetupPreparationPort,
)
from nte_auction.automation.time_budget import SystemClock
from nte_auction.common.log import get_logger
from nte_auction.domain.config import RunConfig, RunRequest
from nte_auction.domain.records import RunEvent, RunOutcome, RunSnapshot
from nte_auction.models.bidding import BiddingModelInput, BiddingModelOutput
from nte_auction.models.bidding.simple_linear import SimpleLinearBiddingModel
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
)
from nte_auction.models.valuation.single_cell_average import SingleCellAverageModel
from nte_auction.perception.hud import ReadOnlyInterpreter

from . import paths as app_paths
from .assembly import ModelAssembly
from .live_context import ContextHand, LiveRoundContext
from .live_environment import LiveEnvironment
from .live_eye import GameEye, InspectionHand, LiveScreenObserver, ScreenObserver
from .live_setup import LiveSetupController
from .paths import ApplicationPaths

_LOGGER: logging.Logger = get_logger("app.live_session")
_SAFE_NAME_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9._-]+")


class _ValuationAdapter:
    """``ValuationPort`` → 实际 ``SingleCellAverageModel.forward`` 的薄适配。"""

    _model: SingleCellAverageModel

    def __init__(self, model: SingleCellAverageModel) -> None:
        self._model = model

    def estimate(self, model_input: EstimationModelInput) -> EstimationModelOutput:
        return self._model.forward(model_input)


class _BiddingAdapter:
    """``BiddingPort`` → 实际 ``SimpleLinearBiddingModel.forward`` 的薄适配。"""

    _model: SimpleLinearBiddingModel

    def __init__(self, model: SimpleLinearBiddingModel) -> None:
        self._model = model

    def bid(self, model_input: BiddingModelInput) -> BiddingModelOutput:
        return self._model.forward(model_input)


class RealRunSession:
    """真实会话包装：委托 ``AutomationEngine``，并在结束后写一份可读运行日志。"""

    _engine: AutomationEngine
    _eye: GameEye
    _journal_path: Path
    _write_journal: bool

    def __init__(
        self,
        *,
        engine: AutomationEngine,
        eye: GameEye,
        journal_path: Path,
        write_journal: bool = True,
    ) -> None:
        if not isinstance(engine, AutomationEngine):
            raise TypeError("engine 必须是 AutomationEngine")
        if not isinstance(eye, GameEye):
            raise TypeError("eye 必须是 GameEye")
        if not isinstance(journal_path, Path):
            raise TypeError("journal_path 必须是 Path")
        self._engine = engine
        self._eye = eye
        self._journal_path = journal_path
        self._write_journal = write_journal

    @property
    def eye_last_error(self) -> str | None:
        return self._eye.last_error

    @property
    def journal_path(self) -> Path:
        return self._journal_path

    def run(self) -> RunOutcome:
        try:
            outcome: RunOutcome = self._engine.run()
        finally:
            # 正常/异常收尾都尽量留下与 run_id 关联的诊断；日志失败不改变运行结果。
            self._safe_write_journal()
        _LOGGER.info(
            "实机会话结束：run_id=%s status=%s reason=%s saved=%s",
            outcome.run_id,
            outcome.status.value,
            outcome.reason.value,
            outcome.saved_games,
        )
        return outcome

    def snapshot(self) -> RunSnapshot:
        return self._engine.snapshot()

    def events(self) -> tuple[RunEvent, ...]:
        return self._engine.events()

    def request_stop(self) -> None:
        self._engine.request_stop()

    def game_records(self) -> tuple[object, ...]:
        """已成功保存的对局（诊断用；UI 仍从历史库读取）。"""
        return tuple(self._engine.game_records())

    def _safe_write_journal(self) -> None:
        if not self._write_journal:
            return
        try:
            self._journal_path.parent.mkdir(parents=True, exist_ok=True)
            lines: list[str] = [
                f"run_id={self._engine.snapshot().run_id}",
                f"status={self._engine.snapshot().status.value}",
                f"eye_last_error={self._eye.last_error or ''}",
                "--- events ---",
            ]
            for event in self._engine.events():
                lines.append(
                    f"#{event.seq:04d} [{event.kind.value}] "
                    f"session={event.session_state.value} "
                    f"round={event.round_state.value if event.round_state is not None else '-'} "
                    f"R{event.round_no} at={event.at:.3f} {event.message}"
                )
            temp: Path = self._journal_path.with_suffix(self._journal_path.suffix + ".tmp")
            temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            temp.replace(self._journal_path)
        except Exception:
            _LOGGER.exception("写运行诊断日志失败（不影响运行结果）：%s", self._journal_path)


def compose_engine(
    request: RunRequest,
    assembly: ModelAssembly,
    *,
    eye: GameEye,
    hand: HandPort,
    environment: EnvironmentPort,
    store: GameStorePort,
    ledger: ActionLedgerPort,
    clock: ClockPort,
    setup_preparer: SetupPreparationPort,
) -> AutomationEngine:
    """按给定端口组装 ``AutomationEngine``；模型来自同一 ``assembly``。

    纯装配函数；测试可传入假端口，不要求真实窗口/OCR。它不再次校验
    ``request.config.provenance``（见 :func:`_validate_assembly`），供组合测试。
    """
    return AutomationEngine(
        request,
        eye=eye,
        hand=hand,
        environment=environment,
        valuation=_ValuationAdapter(assembly.valuation_model),
        bidding=_BiddingAdapter(assembly.bidding_model),
        store=store,
        ledger=ledger,
        clock=clock,
        setup_preparer=setup_preparer,
    )


def _validate_assembly(request: RunRequest, assembly: ModelAssembly) -> None:
    """真实运行必须携带与请求完全一致的模型装配/溯源。"""
    if not isinstance(request, RunRequest):
        raise TypeError("request 必须是 RunRequest")
    if not isinstance(assembly, ModelAssembly):
        raise TypeError("真实会话需要 BuiltRun.assembly（ModelAssembly）")
    config: RunConfig = request.config
    if config.provenance is None:
        raise ValueError("真实运行请求缺少 RunConfig.provenance")
    if assembly.provenance != config.provenance:
        raise ValueError(
            "BuiltRun.assembly 的模型快照/溯源与 RunConfig.provenance 不一致；"
            "拒绝用不同参数模型运行"
        )
    if assembly.valuation_snapshot != assembly.provenance.valuation_model:
        raise ValueError("装配的估价模型快照与溯源不一致")
    if assembly.bidding_snapshot != assembly.provenance.bidding_model:
        raise ValueError("装配的出价模型快照与溯源不一致")


def _safe_run_id(run_id: str) -> str:
    cleaned: str = _SAFE_NAME_RE.sub("_", run_id).strip("._")
    return cleaned[:120] if cleaned else "run"


class RealRunSessionFactory:
    """P7 默认真实 ``RunSessionFactory``；入口装配一次，每次 ``start`` 新建会话。

    可选注入用于测试：``observer_builder`` 替换真实桌面观察；``hand_builder``
    替换真实手；``environment_builder`` 替换环境预检；``ledger_builder`` 替换
    账本。网格调试图是否落盘读进程级 ``paths.DEBUG_MODE``（仅桌面入口
    ``--debug`` 时置 True）。生产路径全部使用默认值。OCR 解释器在工厂内
    惰性共享（同一时间仅一个工作线程），避免每局重新加载 RapidOCR 模型。
    """

    _paths: ApplicationPaths
    _store: GameStorePort
    _clock_factory: Callable[[], ClockPort]
    _observer_builder: Callable[[], ScreenObserver] | None
    _hand_builder: Callable[[RunConfig], GameHand | InspectionHand] | None
    _environment_builder: Callable[[ScreenObserver], EnvironmentPort] | None
    _ledger_builder: Callable[[Path], ActionLedgerPort]
    _write_journal: bool
    _interpreter: ReadOnlyInterpreter | None

    def __init__(
        self,
        *,
        paths: ApplicationPaths,
        store: GameStorePort,
        clock_factory: Callable[[], ClockPort] = SystemClock,
        observer_builder: Callable[[], ScreenObserver] | None = None,
        hand_builder: Callable[[RunConfig], GameHand | InspectionHand] | None = None,
        environment_builder: Callable[[ScreenObserver], EnvironmentPort] | None = None,
        ledger_builder: Callable[[Path], ActionLedgerPort] = JsonActionLedger,
        write_journal: bool = True,
    ) -> None:
        if not isinstance(paths, ApplicationPaths):
            raise TypeError("paths 必须是 ApplicationPaths")
        if not callable(clock_factory) or not callable(ledger_builder):
            raise TypeError("clock_factory/ledger_builder 必须可调用")
        if observer_builder is not None and not callable(observer_builder):
            raise TypeError("observer_builder 必须可调用或 None")
        if hand_builder is not None and not callable(hand_builder):
            raise TypeError("hand_builder 必须可调用或 None")
        if environment_builder is not None and not callable(environment_builder):
            raise TypeError("environment_builder 必须可调用或 None")
        self._paths = paths
        self._store = store
        self._clock_factory = clock_factory
        self._observer_builder = observer_builder
        self._hand_builder = hand_builder
        self._environment_builder = environment_builder
        self._ledger_builder = ledger_builder
        self._write_journal = write_journal
        self._interpreter = None

    def _shared_interpreter(self) -> ReadOnlyInterpreter:
        if self._interpreter is None:
            self._interpreter = ReadOnlyInterpreter()
        return self._interpreter

    def _build_observer(self) -> ScreenObserver:
        if self._observer_builder is not None:
            return self._observer_builder()
        return LiveScreenObserver(self._shared_interpreter())

    def _build_hand(self, config: RunConfig) -> GameHand | InspectionHand:
        if self._hand_builder is not None:
            return self._hand_builder(config)
        return GameHand(instrument_group=config.instrument_group)

    def _build_environment(self, observer: ScreenObserver) -> EnvironmentPort:
        if self._environment_builder is not None:
            return self._environment_builder(observer)
        probes: tuple[Callable[[], str | None], ...] = ()
        if isinstance(observer, LiveScreenObserver):
            probes = (observer.warmup,)
        return LiveEnvironment(readiness_probes=probes)

    def __call__(
        self,
        request: RunRequest,
        assembly: ModelAssembly | None = None,
    ) -> RealRunSession:
        if not isinstance(request, RunRequest):
            raise TypeError("request 必须是 RunRequest")
        if assembly is None:
            raise ValueError(
                "真实会话必须由 UI/调用方传入 BuiltRun.assembly；"
                "拒绝凭配置重建不同参数的模型"
            )
        _validate_assembly(request, assembly)
        config: RunConfig = request.config
        try:
            self._paths.ensure_directories()
        except OSError as exc:
            raise RuntimeError(f"运行目录不可写/无法创建：{exc}") from exc
        clock: ClockPort = self._clock_factory()
        hand_obj: GameHand | InspectionHand = self._build_hand(config)
        context: LiveRoundContext = LiveRoundContext()
        observer: ScreenObserver = self._build_observer()
        environment: EnvironmentPort = self._build_environment(observer)
        grid_debug_dir: Path | None = (
            self._paths.grid_debug_dir if app_paths.DEBUG_MODE else None
        )
        eye: GameEye = GameEye(
            hand=hand_obj,
            clock=clock,
            expected_group=config.instrument_group,
            context=context,
            observer=observer,
            run_id=request.run_id,
            failure_capture_dir=self._paths.data_dir / "logs" / "failures",
            grid_debug_dir=grid_debug_dir,
        )
        if not isinstance(hand_obj, GameHand):
            raise RuntimeError("真实会话准备阶段需要 GameHand 以构造 LiveSetupController")
        if not (
            callable(getattr(observer, "observe", None))
            and callable(getattr(observer, "capture_stable", None))
        ):
            raise RuntimeError(
                "真实会话的屏幕观察器必须提供 observe/capture_stable 以构造 "
                "LiveSetupController"
            )
        setup_preparer: SetupPreparationPort = LiveSetupController(
            hand=hand_obj,
            observer=observer,
            interpreter=self._shared_interpreter(),
            clock=clock,
            run_id=request.run_id,
        )
        # 真实手与检查手是同一个 GameHand；ContextHand 只实现 HandPort 转发，
        # 不暴露检查动作，眼睛持有原始 GameHand/InspectionHand。
        context_hand: ContextHand = ContextHand(hand_obj, context)
        ledger: ActionLedgerPort = self._ledger_builder(self._paths.ledger_path)
        engine: AutomationEngine = compose_engine(
            request,
            assembly,
            eye=eye,
            hand=context_hand,
            environment=environment,
            store=self._store,
            ledger=ledger,
            clock=clock,
            setup_preparer=setup_preparer,
        )
        journal: Path = (
            self._paths.data_dir / "logs" / "runs" / f"{_safe_run_id(request.run_id)}.log"
        )
        return RealRunSession(
            engine=engine,
            eye=eye,
            journal_path=journal,
            write_journal=self._write_journal,
        )


__all__: list[str] = [
    "RealRunSession",
    "RealRunSessionFactory",
    "compose_engine",
]
