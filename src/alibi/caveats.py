"""Defensibility: the caveat list is computed from the state, never written by the agent (I6)."""

from __future__ import annotations

import datetime as dt
import re

from .store import Analysis
from .types import get_type

BLOCKING, CAVEAT, CONTEXT = "blocking", "caveat", "context"

# Verbs that claim a cause. Deliberately short: the caveat asks for a human look, not a verdict.
_CAUSAL = re.compile(
    r"\b(caus(e|es|ed|ing)|drove|drives|driven|led to|leads to|because of|due to|result(s|ed)? in|"
    r"boost(s|ed)?|lift(s|ed)?|impact(s|ed)?)\b",
    re.IGNORECASE,
)


def _item(cid: str, level: str, message: str, about: str | None = None) -> dict:
    return {"id": cid, "level": level, "message": message, "about": about}


def _column(values: dict, col: str) -> list:
    i = values["columns"].index(col)
    return [row[i] for row in values["rows"]]


def holdout_disagreement(analysis: Analysis, finding: dict, atype) -> str | None:
    """Compare the quoted columns between exploration and holdout. None when they agree.

    One row: the value may move by at most `level_tolerance` (relative).
    Several rows: each contrast between consecutive rows must keep its sign and keep at least
    (1 - contrast_tolerance) of its size. Counts scale with partition size, so only the columns
    the statement quotes are compared.
    """
    explo = analysis.get_result(finding["result_id"])["values"]
    hold = analysis.get_result(finding["holdout_result_id"])["values"]
    if explo["columns"] != hold["columns"] or len(explo["rows"]) != len(hold["rows"]):
        return "the holdout result does not have the same shape"
    for col in finding.get("quoted_columns") or []:
        e, h = _column(explo, col), _column(hold, col)
        if not all(isinstance(v, (int, float)) for v in e + h):
            return f"column {col} has missing values on the holdout"
        if len(e) == 1:
            if e[0] and abs(h[0] - e[0]) / abs(e[0]) > atype.level_tolerance:
                return f"{col} is {h[0]} on the holdout against {e[0]} in exploration"
            continue
        for k in range(1, len(e)):
            de, dh = e[k] - e[k - 1], h[k] - h[k - 1]
            if de == 0:
                continue
            if de * dh < 0:
                return f"the contrast in {col} changes sign ({round(de, 4)} in exploration, {round(dh, 4)} on the holdout)"
            if abs(dh) < (1 - atype.contrast_tolerance) * abs(de):
                return f"the contrast in {col} shrinks from {round(de, 4)} to {round(dh, 4)}"
    return None


def _recomputation_message(fid: str, recomputation: dict) -> str:
    if recomputation["status"] == "started":
        why = "the recomputation was interrupted"
    elif recomputation["finding"] == fid:
        why = f"its recomputation failed ({recomputation['code']})"
    else:
        why = f"the recomputation stopped at {recomputation['finding']}"
    return f"The holdout was opened for {fid}, but {why}: it can no longer be confirmed."


def compute(analysis: Analysis, state: dict) -> dict:
    atype = get_type(state["type"])
    guided = state["mode"] == "guided"
    items: list[dict] = []

    if state["card"]["status"] != "confirmed":
        items.append(_item("card_not_confirmed", BLOCKING, "The question card is not confirmed."))
    if state["snapshot"] is None:
        items.append(_item("not_sealed", BLOCKING, "The data snapshot is not sealed."))

    for d, entry in sorted(state["decisions"].items()):
        if entry["proposal"] is not None:
            items.append(
                _item("decision_unconfirmed", BLOCKING, f"Decision '{d}' is proposed but not confirmed by the analyst.", d)
            )
    for d in atype.mandatory_decisions:
        entry = state["decisions"].get(d)
        if not entry or entry["confirmed"] is None:
            items.append(
                _item("mandatory_decision_missing", BLOCKING, f"Mandatory decision '{d}' for {atype.label} is not confirmed.", d)
            )

    exploration_looks = sum(
        1 for r in analysis.read_jsonl(analysis.exposure_path) if r.get("purpose") == "exploration_query"
    )
    holdout = state["holdout"]["status"]
    recomputation = state["holdout"].get("recomputation") or {}

    if not state["findings"]:
        items.append(_item("no_findings", CONTEXT, "No finding has been recorded yet."))

    for fid, f in sorted(state["findings"].items()):
        res = state["results"][f["result_id"]]
        if res["stale"]:
            items.append(_item("stale_result", BLOCKING, f"{fid} rests on a stale result ({res.get('stale_reason')}).", fid))
        if not res["uses_metric_contract"]:
            items.append(
                _item("metric_outside_contract", BLOCKING, f"{fid} is computed without the card's metric contract.", fid)
            )
        if not atype.holdout_possible:
            items.append(_item("descriptive_analysis", CONTEXT, f"{fid} is descriptive: no holdout is possible for this type.", fid))
        elif holdout == "absent":
            items.append(_item("no_holdout", CAVEAT, f"{fid} cannot be confirmed: the analysis was sealed without a holdout.", fid))
        elif f["holdout_result_id"] is None and fid in recomputation.get("findings", []):
            items.append(_item("holdout_recomputation_failed", BLOCKING, _recomputation_message(fid, recomputation), fid))
        elif f["holdout_result_id"] is None:
            items.append(
                _item(
                    "finding_not_confirmed", BLOCKING if guided else CAVEAT,
                    f"{fid} has not been confirmed on the holdout.", fid,
                )
            )
        else:
            problem = holdout_disagreement(analysis, f, atype)
            if problem:
                items.append(_item("holdout_disagrees", BLOCKING, f"{fid} does not hold on the holdout: {problem}", fid))
        if exploration_looks > atype.max_cuts:
            items.append(
                _item(
                    "multiple_comparisons", CAVEAT,
                    f"{fid} was retained after {exploration_looks} exploration queries (threshold {atype.max_cuts}).", fid,
                )
            )
        if res["n_min"] is not None and res["n_min"] < atype.min_sample:
            items.append(
                _item("small_sample", CAVEAT, f"{fid} shows a cell of {res['n_min']} (minimum {atype.min_sample}).", fid)
            )
        if _CAUSAL.search(f["statement"]) and not atype.causal_allowed:
            items.append(
                _item("causal_reading", CAVEAT, f"{fid} uses causal wording, but this analysis type has no control group.", fid)
            )

    max_age = state["card"]["fields"].get("max_age_days")
    if max_age and state["snapshot"]:
        created = dt.datetime.fromisoformat(state["snapshot"]["created"])
        age = (dt.datetime.now(dt.timezone.utc) - created).days
        if age > int(max_age):
            items.append(_item("stale_source", CAVEAT, f"The snapshot is {age} days old (limit {max_age})."))

    blocking = sum(1 for i in items if i["level"] == BLOCKING)
    caveats = sum(1 for i in items if i["level"] == CAVEAT)
    if blocking:
        badge = {"kind": "not_defensible", "label": f"Not defensible ({blocking})"}
    elif caveats:
        badge = {"kind": "with_caveats", "label": f"Defensible with caveats ({caveats})"}
    else:
        badge = {"kind": "defensible", "label": "Defensible"}
    return {"badge": badge, "items": items, "exploration_queries": exploration_looks}
