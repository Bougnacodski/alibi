"""The HTML report. Every number it shows is read from the registry (I5)."""

from __future__ import annotations

import html
from collections import Counter

from . import caveats as caveats_mod
from .store import Analysis, now, write_atomic

CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,sans-serif;max-width:920px;margin:2rem auto;padding:0 1rem;color:#1d1d1f;line-height:1.5}
h1{font-size:1.6rem;margin-bottom:.2rem}h2{font-size:1.2rem;margin-top:2rem;border-bottom:1px solid #ddd;padding-bottom:.3rem}
.tag{color:#666;font-size:.9rem}.badge{display:inline-block;padding:.3rem .8rem;border-radius:999px;font-weight:600;margin:.6rem 0}
.not_defensible{background:#fde8e8;color:#9b1c1c}.with_caveats{background:#fdf3d8;color:#7a4b00}.defensible{background:#e3f6e8;color:#14532d}
table{border-collapse:collapse;margin:.5rem 0;font-size:.92rem}td,th{border:1px solid #ddd;padding:.25rem .6rem;text-align:left}
th{background:#f5f5f7}.num{text-align:right;font-variant-numeric:tabular-nums}
.finding{border:1px solid #e3e3e3;border-radius:8px;padding:.8rem 1rem;margin:1rem 0}
.blocking{color:#9b1c1c}.caveat{color:#7a4b00}.context{color:#555}code,pre{font-size:.85rem;background:#f5f5f7;border-radius:4px}
pre{padding:.6rem;overflow-x:auto}.words{font-style:italic}
"""


def _e(value) -> str:
    return html.escape("" if value is None else str(value))


def _table(values: dict) -> str:
    head = "".join(f"<th>{_e(c)}</th>" for c in values["columns"])
    body = []
    for row in values["rows"]:
        cells = []
        for v in row:
            cls = ' class="num"' if isinstance(v, (int, float)) and not isinstance(v, bool) else ""
            cells.append(f"<td{cls}>{_e(round(v, 4) if isinstance(v, float) else v)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f"<table><tr>{head}</tr>{''.join(body)}</table>"


def _result_block(analysis: Analysis, result_id: str, title: str) -> str:
    rec = analysis.get_result(result_id)
    metric = rec["metric"]
    metric_line = (
        f"metric <code>{_e(metric['name'])}</code> from contract <code>{_e(metric['contract'])}</code> "
        f"v{_e(metric['version'])}"
        if metric
        else "<span class='blocking'>no metric contract</span>"
    )
    return (
        f"<p><strong>{_e(title)}</strong> · <code id='{_e(result_id)}'>{_e(result_id)}</code> · "
        f"{_e(rec['partition'])} partition, {rec['partition_rows']} rows · {metric_line}</p>"
        f"{_table(rec['values'])}"
        f"<details><summary>Query</summary><pre>{_e(rec['query'])}</pre></details>"
    )


def render(analysis: Analysis) -> dict:
    state = analysis.load()
    cav = caveats_mod.compute(analysis, state)
    card = state["card"]
    parts = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        f"<title>{_e(state['name'])} · Alibi report</title><style>{CSS}</style></head><body>",
        f"<h1>{_e(card['fields'].get('question') or state['name'])}</h1>",
        "<div class='tag'>Alibi report · every number has one</div>",
        f"<div class='badge {cav['badge']['kind']}'>{_e(cav['badge']['label'])}</div>",
    ]

    parts.append("<h2>Question card</h2><table>")
    for k, v in card["fields"].items():
        if isinstance(v, dict):
            v = ", ".join(f"{a}: {b}" for a, b in v.items())
        parts.append(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>")
    parts.append(f"<tr><th>status</th><td>{_e(card['status'])}</td></tr></table>")
    if card.get("user_words"):
        parts.append(f"<p>Confirmed by the analyst: <span class='words'>“{_e(card['user_words'])}”</span></p>")

    parts.append("<h2>Findings</h2>")
    if not state["findings"]:
        parts.append("<p>No finding recorded.</p>")
    for fid, f in state["findings"].items():
        parts.append(f"<div class='finding'><p><strong>{_e(fid)}</strong> · {_e(f['statement'])}</p>")
        parts.append(_result_block(analysis, f["result_id"], "Exploration"))
        if f["holdout_result_id"]:
            parts.append(_result_block(analysis, f["holdout_result_id"], "Holdout confirmation"))
        parts.append("</div>")

    parts.append("<h2>What is not yet defensible</h2><ul>")
    shown = [i for i in cav["items"] if i["level"] != "context"] or []
    if not shown:
        parts.append("<li>Nothing: every finding is confirmed and no caveat applies.</li>")
    for i in sorted(shown, key=lambda i: (i["level"] != "blocking", i["id"])):
        parts.append(f"<li class='{i['level']}'><strong>{_e(i['level'])}</strong> · {_e(i['message'])}</li>")
    for i in cav["items"]:
        if i["level"] == "context":
            parts.append(f"<li class='context'>{_e(i['message'])}</li>")
    parts.append("</ul>")

    parts.append("<h2>Analytical decisions</h2>")
    if state["decisions"]:
        parts.append("<table><tr><th>Decision</th><th>Value</th><th>Rationale</th><th>Rejected alternative</th><th>Analyst's words</th></tr>")
        for d, entry in sorted(state["decisions"].items()):
            c = entry["confirmed"]
            if c:
                parts.append(
                    f"<tr><td>{_e(d)}</td><td>{_e(c['value'])}</td><td>{_e(c['rationale'])}</td>"
                    f"<td>{_e(c['alternative'])}</td><td class='words'>{_e(c['user_words'])}</td></tr>"
                )
            if entry["proposal"]:
                p = entry["proposal"]
                parts.append(
                    f"<tr class='blocking'><td>{_e(d)}</td><td>{_e(p['value'])} (proposed)</td>"
                    f"<td>{_e(p['rationale'])}</td><td>{_e(p['alternative'])}</td><td>not confirmed</td></tr>"
                )
        parts.append("</table>")
    else:
        parts.append("<p>No decision recorded.</p>")

    exposure = analysis.read_jsonl(analysis.exposure_path)
    counts = Counter(r.get("purpose") for r in exposure)
    parts.append("<h2>Data looked at</h2>")
    parts.append(
        f"<p>{counts.get('exploration_query', 0)} exploration queries, "
        f"{counts.get('holdout_confirmation', 0)} holdout recomputation(s). "
        f"Holdout: {_e(state['holdout']['status'])}"
        + (f" (<code>{_e(state['holdout'].get('predicate'))}</code>)" if state["holdout"].get("predicate") else "")
        + ".</p>"
    )
    cuts = [r for r in exposure if r.get("purpose") == "exploration_query"]
    if cuts:
        parts.append("<table><tr><th>Revision</th><th>Label</th><th>Cut</th><th>Result</th></tr>")
        for r in cuts:
            parts.append(
                f"<tr><td>{r['revision']}</td><td>{_e(r.get('label'))}</td><td>{_e(r.get('cut'))}</td>"
                f"<td><code>{_e(r.get('result_id'))}</code></td></tr>"
            )
        parts.append("</table>")

    snap = state["snapshot"] or {}
    parts.append(
        f"<h2>Provenance</h2><p>Source <code>{_e(state['source']['table'])}</code>, snapshot "
        f"<code>{_e(snap.get('sha256', 'not sealed')[:16])}</code> ({_e(snap.get('rows'))} rows, sealed "
        f"{_e(snap.get('created'))}). Analysis revision {state['revision']}, report generated {now()}.</p>"
    )
    parts.append("</body></html>")

    out = analysis.root / "report" / "analysis.html"
    write_atomic(out, "".join(parts).encode("utf-8"))
    return {"schema": "alibi.rendered/1", "ok": True, "report": str(out), "badge": cav["badge"]}


def status(analysis: Analysis) -> dict:
    state = analysis.load()
    cav = caveats_mod.compute(analysis, state)
    nxt = _next_step(state)
    return {
        "schema": "alibi.status/1",
        "ok": True,
        "name": state["name"],
        "type": state["type"],
        "mode": state["mode"],
        "revision": state["revision"],
        "card": state["card"],
        "holdout": state["holdout"],
        "snapshot": state["snapshot"],
        "decisions": state["decisions"],
        "results": state["results"],
        "findings": state["findings"],
        "defensibility": cav,
        "next_step": nxt,
    }


def _next_step(state: dict) -> str:
    if state["card"]["status"] == "empty":
        return "Propose the question card (alibi card propose)."
    if state["card"]["status"] == "proposed":
        return "Ask the analyst to confirm the card in their own words (alibi card confirm)."
    if state["snapshot"] is None:
        return "Agree the holdout with the analyst, then seal (alibi seal)."
    if any(e["proposal"] for e in state["decisions"].values()):
        return "Ask the analyst to confirm or change the proposed decisions (alibi decide confirm)."
    if not state["findings"]:
        return "Explore (alibi run), then record findings (alibi finding add)."
    if state["holdout"]["status"] == "sealed":
        return "When the findings are final, confirm them on the holdout (alibi confirm)."
    return "Render the report (alibi render)."
