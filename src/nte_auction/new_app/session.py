"""新中枢会话包装与会话工厂（兼容现有 UI 的 RunSession/RunSessionFactory 契约）。

本模块不导入旧 ``app``/``automation``；输入 ``assembly`` 按鸭子协议读取实际模型
对象与溯源，输入 ``store`` 只要提供 ``save_game(GameRecord) -> SaveResult``。入口
切换时只需把会话工厂替换为 ``NewAppSessionFactory``。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from nte_auction.domain.config import RunConfig, RunRequest
from nte_auction.domain.provenance import RunProvenance
from nte_auction.domain.records import (
    GameRecord,
    RunEvent,
    RunOutcome,
    RunSnapshot,
)
from nte_auction.models.snapshot import ModelSnapshot
from nte_auction.navigation import (
    PAGE_GRAPH,
    PageNavigationInterpreter,
    PageNavigationService,
    PageNetworkObserver,
    PrimitiveActionExecutor,
)
from nte_auction.perception.ocr import OcrReader, RapidOcrReader

from .clock import SystemClock
from .engine import NewAppEngine
from .environment import NewAppEnvironment
from .grid_diagnostics import GridDiagnostics
from .hand import BusinessHand
from .ledger import NewAppActionLedger
from .observer import BusinessObserver
from .paths import NewAppPaths
from .ports import (
    BiddingPort,
    EnvironmentPort,
    GameStorePort,
    RuntimeClockPort,
    ValuationPort,
)
from .stop import StopFlag
from .vision import LiveNavigationVision

_LOGGER: logging.Logger = logging.getLogger("nte_auction.new_app.session")
_SAFE_NAME_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9._-]+")


@runtime_checkable
class ModelAssemblyPort(Protocol):
    """旧 UI 的 ``ModelAssembly`` 对象需要满足的最小只读属性契约。"""

    @property
    def valuation_model(self) -> ValuationPort: ...

    @property
    def bidding_model(self) -> BiddingPort: ...

    @property
    def valuation_snapshot(self) -> ModelSnapshot: ...

    @property
    def bidding_snapshot(self) -> ModelSnapshot: ...

    @property
    def provenance(self) -> RunProvenance: ...


class NewAppRunSession:
    """新中枢运行会话：委托 ``NewAppEngine``，并在结束后写可读运行日志。"""

    _engine: NewAppEngine
    _journal_path: Path | None
    _write_journal: bool

    def __init__(
        self,
        *,
        engine: NewAppEngine,
        journal_path: Path | None,
        write_journal: bool = True,
    ) -> None:
        if not isinstance(engine, NewAppEngine):
            raise TypeError("engine 必须是 NewAppEngine")
        if journal_path is not None and not isinstance(journal_path, Path):
            raise TypeError("journal_path 必须是 Path 或 None")
        self._engine = engine
        self._journal_path = journal_path
        self._write_journal = write_journal

    @property
    def journal_path(self) -> Path | None:
        return self._journal_path

    @property
    def eye_last_error(self) -> str | None:
        return self._engine.eye_last_error

    def run(self) -> RunOutcome:
        try:
            outcome: RunOutcome = self._engine.run()
        finally:
            self._safe_write_journal()
        _LOGGER.info(
            "新中枢实机会话结束：run_id=%s status=%s reason=%s saved=%s",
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

    def game_records(self) -> tuple[GameRecord, ...]:
        return self._engine.game_records()

    def _safe_write_journal(self) -> None:
        if not self._write_journal or self._journal_path is None:
            return
        try:
            self._journal_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot: RunSnapshot = self._engine.snapshot()
            lines: list[str] = [
                f"run_id={snapshot.run_id}",
                f"status={snapshot.status.value}",
                f"message={snapshot.message}",
                "--- events ---",
            ]
            for event in self._engine.events():
                lines.append(
                    f"#{event.seq:04d} [{event.kind.value}] "
                    f"session={event.session_state.value} "
                    f"round={event.round_state.value if event.round_state is not None else '-'} "
                    f"R{event.round_no} at={event.at:.3f} {event.message}"
                )
            temp: Path = self._journal_path.with_suffix(
                self._journal_path.suffix + ".tmp"
            )
            temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            temp.replace(self._journal_path)
        except Exception:
            _LOGGER.exception(
                "写新中枢运行诊断日志失败（不影响运行结果）：%s",
                self._journal_path,
            )


def _validate_assembly(
    request: RunRequest, assembly: ModelAssemblyPort | None
) -> ModelAssemblyPort:
    if assembly is None:
        raise ValueError(
            "新中枢会话必须由 UI/调用方传入模型装配（BuiltRun.assembly）；"
            "拒绝凭配置重建不同参数的模型"
        )
    if not isinstance(assembly, ModelAssemblyPort):
        raise TypeError("assembly 必须提供 valuation_model/bidding_model/快照/provenance")
    config: RunConfig = request.config
    if config.provenance is None:
        raise ValueError("真实运行请求缺少 RunConfig.provenance")
    if assembly.provenance != config.provenance:
        raise ValueError(
            "assembly 的模型快照/溯源与 RunConfig.provenance 不一致；"
            "拒绝用不同参数模型运行"
        )
    if not isinstance(assembly.valuation_model, ValuationPort):
        raise TypeError("assembly.valuation_model 未提供 forward(model_input)")
    if not isinstance(assembly.bidding_model, BiddingPort):
        raise TypeError("assembly.bidding_model 未提供 forward(model_input)")
    if not isinstance(assembly.valuation_snapshot, ModelSnapshot):
        raise TypeError("assembly.valuation_snapshot 必须是 ModelSnapshot")
    if not isinstance(assembly.bidding_snapshot, ModelSnapshot):
        raise TypeError("assembly.bidding_snapshot 必须是 ModelSnapshot")
    if assembly.valuation_snapshot != assembly.provenance.valuation_model:
        raise ValueError("装配的估价模型快照与溯源不一致")
    if assembly.bidding_snapshot != assembly.provenance.bidding_model:
        raise ValueError("装配的出价模型快照与溯源不一致")
    return assembly


def _safe_run_id(run_id: str) -> str:
    cleaned: str = _SAFE_NAME_RE.sub("_", run_id).strip("._")
    return cleaned[:120] if cleaned else "run"


class NewAppSessionFactory:
    """新中枢 ``RunSessionFactory``；可替换旧 ``RealRunSessionFactory`` 供 UI 宿主调用。"""

    _paths: NewAppPaths
    _store: GameStorePort
    _clock_factory: Callable[[], RuntimeClockPort]
    _observer_builder: Callable[[], BusinessObserver] | None
    _hand_builder: Callable[[RunConfig, RuntimeClockPort, StopFlag], BusinessHand] | None
    _environment_builder: Callable[[], EnvironmentPort] | None
    _ledger_builder: Callable[[Path], NewAppActionLedger]
    _ocr_factory: Callable[[], OcrReader]
    _write_journal: bool
    _debug: bool

    def __init__(
        self,
        *,
        paths: NewAppPaths,
        store: GameStorePort,
        clock_factory: Callable[[], RuntimeClockPort] = SystemClock,
        observer_builder: Callable[[], BusinessObserver] | None = None,
        hand_builder: Callable[
            [RunConfig, RuntimeClockPort, StopFlag], BusinessHand
        ]
        | None = None,
        environment_builder: Callable[[], EnvironmentPort] | None = None,
        ledger_builder: Callable[[Path], NewAppActionLedger] = NewAppActionLedger,
        ocr_factory: Callable[[], OcrReader] = RapidOcrReader,
        write_journal: bool = True,
        debug: bool = False,
    ) -> None:
        if not isinstance(paths, NewAppPaths):
            raise TypeError("paths 必须是 NewAppPaths")
        if not isinstance(store, GameStorePort):
            raise TypeError("store 必须提供 save_game(GameRecord) -> SaveResult")
        if not callable(clock_factory):
            raise TypeError("clock_factory 必须可调用")
        for name, builder in (
            ("observer_builder", observer_builder),
            ("hand_builder", hand_builder),
            ("environment_builder", environment_builder),
        ):
            if builder is not None and not callable(builder):
                raise TypeError(f"{name} 必须可调用或 None")
        if not callable(ledger_builder) or not callable(ocr_factory):
            raise TypeError("ledger_builder/ocr_factory 必须可调用")
        if not isinstance(debug, bool):
            raise TypeError("debug 必须是 bool")
        self._paths = paths
        self._store = store
        self._clock_factory = clock_factory
        self._observer_builder = observer_builder
        self._hand_builder = hand_builder
        self._environment_builder = environment_builder
        self._ledger_builder = ledger_builder
        self._ocr_factory = ocr_factory
        self._write_journal = write_journal
        self._debug = debug

    def __call__(
        self,
        request: RunRequest,
        assembly: ModelAssemblyPort | None = None,
    ) -> NewAppRunSession:
        if not isinstance(request, RunRequest):
            raise TypeError("request 必须是 RunRequest")
        validated_assembly: ModelAssemblyPort = _validate_assembly(request, assembly)
        config: RunConfig = request.config
        try:
            self._paths.ensure_directories()
        except OSError as exc:
            raise RuntimeError(f"新中枢运行目录不可写/无法创建：{exc}") from exc

        clock: RuntimeClockPort = self._clock_factory()
        if not isinstance(clock, RuntimeClockPort):
            raise TypeError("clock_factory 返回对象必须是 RuntimeClockPort")
        stop: StopFlag = StopFlag()
        ocr: OcrReader = self._ocr_factory()
        observer: BusinessObserver
        if self._observer_builder is not None:
            observer = self._observer_builder()
        else:
            diagnostics: GridDiagnostics = GridDiagnostics(
                run_id=request.run_id,
                grid_debug_dir=(
                    self._paths.grid_debug_dir if self._debug else None
                ),
                failure_dir=self._paths.failure_dir,
                clock=clock,
            )
            observer = BusinessObserver(ocr=ocr, diagnostics=diagnostics)
        hand: BusinessHand = (
            self._hand_builder(config, clock, stop)
            if self._hand_builder is not None
            else BusinessHand(
                clock=clock,
                stop=stop,
                instrument_group=config.instrument_group,
            )
        )
        vision: LiveNavigationVision = LiveNavigationVision(ocr=ocr)
        page_observer: PageNetworkObserver = PageNetworkObserver(PAGE_GRAPH)
        interpreter: PageNavigationInterpreter = PageNavigationInterpreter(
            vision=vision,
            # LiveNavigationVision 同时实现局部视觉与全屏兜底能力；只有解释器
            # 超时路径会拿到 fallback_vision，业务观察层不接触全屏端口。
            fallback_vision=vision,
            clock=clock,
            stop=stop,
            observer=page_observer,
        )
        executor: PrimitiveActionExecutor = PrimitiveActionExecutor(
            guarded=hand.guarded_input,
            clock=clock,
            stop=stop,
        )
        navigation: PageNavigationService = PageNavigationService(
            interpreter=interpreter,
            executor=executor,
        )
        environment: EnvironmentPort = (
            self._environment_builder()
            if self._environment_builder is not None
            else NewAppEnvironment()
        )
        ledger: NewAppActionLedger = self._ledger_builder(self._paths.ledger_path)
        engine: NewAppEngine = NewAppEngine(
            request,
            observer=observer,
            hand=hand,
            navigation=navigation,
            interpreter=interpreter,
            environment=environment,
            valuation=validated_assembly.valuation_model,
            bidding=validated_assembly.bidding_model,
            store=self._store,
            ledger=ledger,
            clock=clock,
            stop=stop,
        )
        journal_path: Path | None = (
            self._paths.journal_dir / f"{_safe_run_id(request.run_id)}.log"
            if self._write_journal
            else None
        )
        return NewAppRunSession(
            engine=engine,
            journal_path=journal_path,
            write_journal=self._write_journal,
        )


__all__: list[str] = [
    "ModelAssemblyPort",
    "NewAppRunSession",
    "NewAppSessionFactory",
]
