"""调试与"思路输出"：把模型各层的思考过程打印/记录出来。

回答的问题："这一局的仓价（估值）和建议价是怎么一步步来的？"

三种打开方式（任选其一，互不冲突）：
    1. 全局开关（写代码）：  from nte_auction.auction import debug;  debug.enable()
    2. 环境变量（不改代码）：NTE_AUCTION_DEBUG=1 python3 tools/demo_session.py
    3. 单场覆盖：            SessionConfig(debug=True)

开启后两类输出：
- **思路行**（各层调用 trace.say("信念"/"读心"/"决策"/"输出"/…））：人话版的
  推理叙述，实时打印（echo=True，可关）；读一遍就能跟上模型是怎么想的；
- **结构化事件**（trace.emit(...)）：粒子数/接受率/候选价等原始字段，
  不实时打印，排查"哪个节点出问题"用 trace.dump() 查看。

关闭时（默认）say/emit 都是空操作，零开销。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

_GLOBAL: bool | None = None


def enable(value: bool | None = True) -> None:
    """全局开关：debug.enable() 开启；debug.enable(False) 强制关闭；
    debug.enable(None) 恢复"跟随环境变量 NTE_AUCTION_DEBUG"。"""
    global _GLOBAL
    _GLOBAL = value


def global_enabled() -> bool:
    if _GLOBAL is not None:
        return _GLOBAL
    return os.environ.get("NTE_AUCTION_DEBUG", "") not in ("", "0")


@dataclass
class TraceEvent:
    stage: str
    data: dict


@dataclass
class Trace:
    enabled: bool | None = None   # None = 跟随全局/环境变量
    echo: bool = True             # 开启时实时打印"思路行"（say）
    events: list[TraceEvent] = field(default_factory=list)
    limit: int = 5000             # 防爆：超过后丢弃最旧的一批

    def __post_init__(self) -> None:
        if self.enabled is None:
            self.enabled = global_enabled()

    def say(self, stage: str, text: str) -> None:
        """输出一条"人话版思路"：实时打印 + 留档。"""
        if not self.enabled:
            return
        self.events.append(TraceEvent(stage, {"say": text}))
        self._trim()
        if self.echo:
            print(f"  [{stage}] {text}")

    def emit(self, stage: str, **fields) -> None:
        """记录结构化事件（排查用；不实时打印，dump() 查看）。"""
        if not self.enabled:
            return
        self.events.append(TraceEvent(stage, dict(fields)))
        self._trim()

    def _trim(self) -> None:
        if len(self.events) > self.limit:
            del self.events[: len(self.events) - self.limit]

    def tail(self, n: int = 20) -> list[TraceEvent]:
        return self.events[-n:]

    def dump(self, n: int | None = None) -> None:
        """打印全部轨迹：思路行按叙述格式；结构化事件带序号与字段。"""
        if not self.enabled:
            print("[trace] 未启用（debug.enable() / NTE_AUCTION_DEBUG=1 / SessionConfig(debug=True)）")
            return
        events = self.events if n is None else self.tail(n)
        for i, ev in enumerate(events):
            if "say" in ev.data:
                print(f"  [{ev.stage}] {ev.data['say']}")
            else:
                fields = "  ".join(f"{k}={v}" for k, v in ev.data.items())
                print(f"[trace:{i:04d}] {ev.stage:<18} {fields}")
