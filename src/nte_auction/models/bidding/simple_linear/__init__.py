"""simple_linear 出价模型：第一版有明确目的的出价决策实现。"""

from .candidates import (
    BidCandidate,
    CandidateSet,
    CandidateSource,
    StickOpportunity,
    build_candidates,
    find_stick_opportunity,
)
from .context import BiddingContext, build_context
from .exit_policy import ExitAssessment, evaluate_exit
from .model import (
    MODEL_NAME,
    SimpleLinearBiddingModel,
    compute_dark_bid,
    fallback_bid,
)
from .opponent import (
    BidScenario,
    OpponentForecast,
    OpponentForecaster,
)
from .selection import (
    CandidateEvaluation,
    SelectionResult,
    compute_win_probability,
    evaluate_candidates,
    select_bid,
)
from .settings import SimpleLinearSettings

__all__: list[str] = [
    "BidCandidate",
    "BidScenario",
    "BiddingContext",
    "CandidateEvaluation",
    "CandidateSet",
    "CandidateSource",
    "ExitAssessment",
    "MODEL_NAME",
    "OpponentForecast",
    "OpponentForecaster",
    "SelectionResult",
    "SimpleLinearBiddingModel",
    "SimpleLinearSettings",
    "StickOpportunity",
    "build_candidates",
    "build_context",
    "compute_dark_bid",
    "compute_win_probability",
    "evaluate_candidates",
    "evaluate_exit",
    "fallback_bid",
    "find_stick_opportunity",
    "select_bid",
]
