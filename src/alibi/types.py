"""Analysis types: each carries its mandatory decisions and its caveat thresholds."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AnalysisType:
    id: str
    label: str
    mandatory_decisions: tuple[str, ...]
    holdout_possible: bool = True
    max_cuts: int = 10  # more exploration cuts than this for a finding -> multiple-comparisons caveat
    min_sample: int = 30  # a displayed cell under this -> small-sample caveat
    causal_allowed: bool = False  # True when the plan includes a control group
    # Holdout agreement: a contrast between rows may shrink by at most this share, and a single
    # value may move by at most `level_tolerance`, before the holdout is said to disagree.
    contrast_tolerance: float = 0.5
    level_tolerance: float = 0.1
    traps: tuple[str, ...] = field(default_factory=tuple)


TYPES: dict[str, AnalysisType] = {
    t.id: t
    for t in (
        AnalysisType(
            "campaign_impact",
            "Campaign or operation impact",
            ("populations", "attribution_window", "exclusions"),
            causal_allowed=True,
            traps=("no control group", "seasonality", "overlapping operations"),
        ),
        AnalysisType(
            "cohort_retention",
            "Customer cohorts and retention",
            ("active_definition", "cohort_entry", "deduplication"),
            traps=("incomplete cohorts", "definition change during the period"),
        ),
        AnalysisType(
            "comparison",
            "Before / after or segment comparison",
            ("periods", "segments", "denominator"),
            traps=("mix effect", "multiple comparisons", "small samples"),
        ),
        AnalysisType(
            "kpi_diagnosis",
            "Diagnosis of a KPI (key performance indicator) gap",
            ("kpi_version", "decomposition"),
            holdout_possible=False,
            traps=("recomputation outside the metric contract", "stale data"),
        ),
        AnalysisType(
            "sizing",
            "Sizing (market size, potential)",
            ("assumptions",),
            holdout_possible=False,
            traps=("unsourced assumptions", "double counting"),
        ),
    )
}

CARD_FIELDS_GUIDED = ("question", "decision", "decision_owner", "population", "period", "metric")
CARD_FIELDS_EXPRESS = ("question", "population", "metric")
MODES = ("guided", "express")


def get_type(type_id: str) -> AnalysisType:
    from .errors import AlibiError

    if type_id not in TYPES:
        raise AlibiError("unknown_type", f"Unknown analysis type {type_id}", known=sorted(TYPES))
    return TYPES[type_id]
