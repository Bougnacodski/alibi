"""Engine commands. The CLI is a thin layer over these functions.

Invariants enforced here (see docs/SPEC.md):
  I1 a question card is confirmed before any query on business data;
  I2 a holdout is set aside at sealing and opened once, to confirm findings;
  I3 every query run is logged in the append-only exposure log;
  I4 analytical choices are confirmed in the analyst's own words;
  I5 every number in a finding comes from the registry;
  I6 caveats are computed by the engine (see caveats.py), never written by the agent.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import yaml

from . import agent_files
from .errors import AlibiError, AlibiFailure
from .store import STATE_SCHEMA, Analysis, canonical, now, sha256, sha256_file, write_atomic
from .types import CARD_FIELDS_EXPRESS, CARD_FIELDS_GUIDED, MODES, get_type

METRIC_PLACEHOLDER = "{{metric}}"
MAX_STORED_ROWS = 500
MIN_USER_WORDS = 3  # characters; a bare "ok" is not a restatement


# Helpers ---------------------------------------------------------------------------------


def _require_words(user_words: str | None) -> str:
    words = (user_words or "").strip()
    if len(words) < MIN_USER_WORDS:
        raise AlibiError(
            "user_words_required",
            "This step needs the analyst's own words (--user-words), not the agent's.",
        )
    return words


def _next_id(state: dict, prefix: str) -> str:
    state["counters"][prefix] = state["counters"].get(prefix, 0) + 1
    return f"{prefix}{state['counters'][prefix]}"


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (dt.date, dt.datetime, dt.time)):
        return value.isoformat()
    return str(value)


def _sql_literal_path(path: Path) -> str:
    return str(path).replace("'", "''")


def _write_card_mirror(analysis: Analysis, state: dict) -> None:
    card = state["card"]
    body = {"status": card["status"], **card["fields"]}
    if card.get("user_words"):
        body["confirmed_in_analyst_words"] = card["user_words"]
    write_atomic(
        analysis.root / "question.yaml",
        yaml.safe_dump(body, sort_keys=False, allow_unicode=True).encode("utf-8"),
    )


def _mark_stale(state: dict, result_ids: list[str], reason: str) -> list[str]:
    marked = []
    for rid in result_ids:
        entry = state["results"].get(rid)
        if entry and not entry["stale"]:
            entry["stale"] = True
            entry["stale_reason"] = reason
            marked.append(rid)
    return marked


# Metric contracts ------------------------------------------------------------------------


def load_metric(analysis: Analysis, metric: dict) -> dict:
    """Resolve the card's metric against its contract file.

    The contract wraps an Apache Ossie semantic model (flat core format) with Alibi's own
    contract metadata. Returns {name, version, expression}. Raises metric_contract_invalid.
    """
    if not isinstance(metric, dict) or not {"name", "contract", "version"} <= metric.keys():
        raise AlibiError(
            "metric_contract_invalid",
            "The card's metric needs name, contract (a file path) and version",
        )
    path = Path(metric["contract"])
    if not path.is_absolute():
        path = analysis.root / path
    if not path.exists():
        raise AlibiError("metric_contract_invalid", f"Metric contract not found: {metric['contract']}")
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    contract = doc.get("contract") or {}
    if str(contract.get("version")) != str(metric["version"]):
        raise AlibiError(
            "metric_contract_invalid",
            f"Contract version is {contract.get('version')}, the card pins {metric['version']}",
        )
    model = doc.get("model") or {}
    for m in model.get("metrics") or []:
        if m.get("name") == metric["name"]:
            return {
                "name": metric["name"],
                "version": str(metric["version"]),
                "contract": str(metric["contract"]),
                "contract_sha256": sha256_file(path),
                "expression": _metric_expression(m),
            }
    raise AlibiError("metric_contract_invalid", f"Metric {metric['name']} is not in the contract's model")


def _metric_expression(metric: dict) -> str:
    expr = metric.get("expression")
    if isinstance(expr, str):
        return expr
    if isinstance(expr, dict):
        dialects = expr.get("dialects") or expr.get("nonportable_dialects") or []
        for preferred in ("ANSI_SQL", "DUCKDB", None):
            for d in dialects:
                if preferred is None or d.get("dialect") == preferred:
                    if d.get("expression"):
                        return d["expression"]
    raise AlibiError("metric_contract_invalid", f"Metric {metric.get('name')} has no SQL expression")


# Commands --------------------------------------------------------------------------------


def new(
    root: Path | str, *, db: str, source: str, key: str, type_id: str, mode: str = "guided", agent: bool = True,
) -> dict:
    analysis = Analysis(root)
    if analysis.exists():
        raise AlibiError("already_exists", f"An analysis already exists at {analysis.root}")
    get_type(type_id)
    if mode not in MODES:
        raise AlibiError("invalid_arguments", f"Mode must be one of {MODES}")
    db_path = Path(db).resolve()
    if not db_path.exists():
        raise AlibiError("invalid_arguments", f"Database not found: {db}")
    with duckdb.connect(str(db_path), read_only=True) as con:
        try:
            columns = con.execute(f'DESCRIBE "{source}"').fetchall()
        except duckdb.Error as exc:
            raise AlibiError("invalid_arguments", f"Source table {source} not readable: {exc}") from exc
    names = [c[0] for c in columns]
    if key not in names:
        raise AlibiError("invalid_arguments", f"Key column {key} not in {source}", columns=names)
    state = {
        "schema": STATE_SCHEMA,
        "revision": 0,
        "created": now(),
        "name": analysis.root.name,
        "type": type_id,
        "mode": mode,
        "source": {"db": str(db_path), "table": source, "key": key},
        "structure": [{"name": c[0], "type": c[1]} for c in columns],
        "card": {"status": "empty", "fields": {}, "user_words": None},
        "snapshot": None,
        "holdout": {"status": "not_sealed"},
        "decisions": {},
        "results": {},
        "findings": {},
        "counters": {},
        "requests": {},
    }
    analysis.create(state)
    analysis.append(
        analysis.exposure_path,
        {"time": now(), "revision": 0, "purpose": "structural_inspection", "columns": names},
    )
    installed = agent_files.install(analysis.root) if agent else []
    return {
        "schema": "alibi.created/1", "ok": True, "path": str(analysis.root),
        "structure": state["structure"], "agent_files": installed,
    }


def card_propose(analysis: Analysis, fields: dict, **req) -> dict:
    if not isinstance(fields, dict) or not fields:
        raise AlibiError("invalid_arguments", "Card fields must be a non-empty JSON object")

    def apply(state: dict) -> dict:
        was_confirmed = state["card"]["status"] == "confirmed"
        state["card"] = {"status": "proposed", "fields": fields, "user_words": None}
        stale = []
        if was_confirmed:
            stale = _mark_stale(state, list(state["results"]), "question card changed")
        _write_card_mirror(analysis, state)
        return {"card": "proposed", "stale_results": stale}

    return analysis.mutate(action="card.propose", params={"fields": fields}, apply=apply, **req)


def card_confirm(analysis: Analysis, user_words: str, **req) -> dict:
    words = _require_words(user_words)

    def apply(state: dict) -> dict:
        card = state["card"]
        if card["status"] != "proposed":
            raise AlibiError("nothing_to_confirm", "There is no proposed question card to confirm")
        required = CARD_FIELDS_GUIDED if state["mode"] == "guided" else CARD_FIELDS_EXPRESS
        missing = [f for f in required if not card["fields"].get(f)]
        if missing:
            raise AlibiError("card_incomplete", f"Card fields missing for {state['mode']} mode", missing=missing)
        card["status"] = "confirmed"
        card["user_words"] = words
        card["confirmed_at"] = now()
        _write_card_mirror(analysis, state)
        return {"card": "confirmed"}

    return analysis.mutate(action="card.confirm", params={"user_words": words}, apply=apply, **req)


def seal(analysis: Analysis, *, holdout: str | None, user_words: str, **req) -> dict:
    """Freeze the snapshot and set the holdout aside (I2). `holdout` is a SQL predicate."""
    words = _require_words(user_words)

    def apply(state: dict) -> dict:
        if state["card"]["status"] != "confirmed":
            raise AlibiError("card_not_confirmed", "Confirm the question card before sealing")
        if state["snapshot"] is not None:
            raise AlibiError("already_sealed", "The snapshot is sealed; open a new analysis to change it")
        atype = get_type(state["type"])
        if holdout is None and atype.holdout_possible and state["mode"] == "guided":
            raise AlibiError(
                "holdout_required",
                "Guided mode needs a holdout (--holdout PREDICATE) for this analysis type",
            )
        src = state["source"]
        out = analysis.snapshot_path
        out.parent.mkdir(parents=True, exist_ok=True)
        with duckdb.connect(src["db"], read_only=True) as con:
            dupes = con.execute(
                f'SELECT count(*) - count(DISTINCT "{src["key"]}") FROM "{src["table"]}"'
            ).fetchone()[0]
            if dupes:
                raise AlibiError(
                    "key_not_unique", f"Key {src['key']} has {dupes} duplicate value(s)", duplicates=dupes
                )
            con.execute(
                f'COPY (SELECT * FROM "{src["table"]}" ORDER BY "{src["key"]}") '
                f"TO '{_sql_literal_path(out)}' (FORMAT PARQUET)"
            )
        with duckdb.connect() as con:
            rel = f"read_parquet('{_sql_literal_path(out)}')"
            total = con.execute(f"SELECT count(*) FROM {rel}").fetchone()[0]
            keys = [str(r[0]) for r in con.execute(f'SELECT "{src["key"]}" FROM {rel} ORDER BY 1').fetchall()]
            held = None
            if holdout is not None:
                try:
                    held = con.execute(f"SELECT count(*) FROM {rel} WHERE ({holdout})").fetchone()[0]
                except duckdb.Error as exc:
                    out.unlink(missing_ok=True)
                    raise AlibiError("invalid_holdout", f"Holdout predicate failed: {exc}") from exc
                if held == 0 or held == total:
                    out.unlink(missing_ok=True)
                    raise AlibiError(
                        "invalid_holdout", "The holdout must keep some rows aside and leave some to explore",
                        holdout_rows=held, total_rows=total,
                    )
        state["snapshot"] = {
            "path": str(out.relative_to(analysis.root)),
            "sha256": sha256_file(out),
            "keys_sha256": sha256("\n".join(keys).encode("utf-8")),
            "rows": total,
            "created": now(),
        }
        state["holdout"] = (
            {"status": "sealed", "predicate": holdout, "rows": held, "sealed_in_analyst_words": words}
            if holdout is not None
            else {"status": "absent", "absent_in_analyst_words": words}
        )
        return {"snapshot": state["snapshot"], "holdout": state["holdout"]}

    return analysis.mutate(
        action="seal", params={"holdout": holdout, "user_words": words}, apply=apply, **req
    )


def _connect_partition(analysis: Analysis, state: dict, partition: str) -> duckdb.DuckDBPyConnection:
    """An in-memory connection with one table, `data`, holding only the partition's rows.

    External access is then switched off, so a query cannot read the snapshot file directly.
    """
    snap = state["snapshot"]
    path = analysis.root / snap["path"]
    if sha256_file(path) != snap["sha256"]:
        raise AlibiError("snapshot_corrupted", "The snapshot file does not match its sealed digest")
    predicate = state["holdout"].get("predicate")
    if partition == "exploration":
        where = f"WHERE NOT ({predicate})" if predicate else ""
    elif partition == "holdout":
        where = f"WHERE ({predicate})"
    else:  # pragma: no cover - internal
        raise ValueError(partition)
    con = duckdb.connect()
    con.execute(f"CREATE TABLE data AS SELECT * FROM read_parquet('{_sql_literal_path(path)}') {where}")
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


def _execute(analysis: Analysis, state: dict, final_sql: str, partition: str) -> tuple[list[str], list[list], int]:
    with _connect_partition(analysis, state, partition) as con:
        n_rows = con.execute("SELECT count(*) FROM data").fetchone()[0]
        try:
            cur = con.execute(final_sql)
        except duckdb.Error as exc:
            raise AlibiError("query_failed", f"Query failed: {exc}") from exc
        if cur.description is None:
            raise AlibiError("query_failed", "The query returned no result set")
        columns = [d[0] for d in cur.description]
        rows = cur.fetchmany(MAX_STORED_ROWS + 1)
    if len(rows) > MAX_STORED_ROWS:
        raise AlibiError(
            "result_too_large", f"More than {MAX_STORED_ROWS} rows; aggregate before registering a result"
        )
    return columns, [[_json_safe(v) for v in r] for r in rows], n_rows


def _identity(state: dict, final_sql: str, partition: str) -> dict:
    return {
        "query_sha256": sha256(final_sql.encode("utf-8")),
        "snapshot_sha256": state["snapshot"]["sha256"],
        "partition": partition,
        "holdout_predicate": state["holdout"].get("predicate"),
    }


def _result_id(identity: dict) -> str:
    return "R" + sha256(canonical(identity))[:12]


def _register(
    analysis: Analysis, state: dict, *, final_sql: str, template: str, metric: dict | None,
    partition: str, columns: list[str], values: list[list], n_rows: int,
) -> dict:
    identity = _identity(state, final_sql, partition)
    result_id = _result_id(identity)
    payload = {"columns": columns, "rows": values}
    record = {
        "schema": "alibi.result/1",
        "result_id": result_id,
        "identity": identity,
        "query": final_sql,
        "query_template": template,
        "metric": metric,
        "partition": partition,
        "partition_rows": n_rows,
        "values": payload,
        "output_sha256": sha256(canonical(payload)),
        "created": now(),
        "created_revision": state["revision"] + 1,
    }
    analysis.put_result(record)
    write_atomic(analysis.queries_dir / f"{identity['query_sha256'][:12]}.sql", (final_sql.strip() + "\n").encode("utf-8"))
    return record


def run(
    analysis: Analysis, *, sql: str, label: str, cut: str | None = None,
    depends_on: list[str] | None = None, n_column: str | None = None, **req,
) -> dict:
    """Run a query on the exploration partition and register its result (I3, I5)."""
    depends_on = depends_on or []
    params = {"sql": sql, "label": label, "cut": cut, "depends_on": depends_on, "n_column": n_column}

    def apply(state: dict) -> dict:
        if state["card"]["status"] != "confirmed":
            raise AlibiError("card_not_confirmed", "Confirm the question card before querying business data")
        if state["snapshot"] is None:
            raise AlibiError("not_sealed", "Seal the snapshot before querying (alibi seal)")
        for d in depends_on:
            if d not in state["decisions"]:
                raise AlibiError("unknown_decision", f"No decision {d}", decision=d)
        metric = None
        final_sql = sql
        if METRIC_PLACEHOLDER in sql:
            metric = load_metric(analysis, state["card"]["fields"].get("metric"))
            final_sql = sql.replace(METRIC_PLACEHOLDER, f"({metric['expression']})")
        columns, values, n_rows = _execute(analysis, state, final_sql, "exploration")
        n_min = None
        if n_column:
            if n_column not in columns:
                raise AlibiError("invalid_arguments", f"--n-column {n_column} is not a result column")
            idx = columns.index(n_column)
            counts = [r[idx] for r in values if isinstance(r[idx], (int, float))]
            n_min = min(counts) if counts else None
        record = _register(
            analysis, state, final_sql=final_sql, template=sql, metric=metric,
            partition="exploration", columns=columns, values=values, n_rows=n_rows,
        )
        rid = record["result_id"]
        state["results"][rid] = {
            "label": label,
            "partition": "exploration",
            "cut": cut,
            "depends_on": {d: state["decisions"][d].get("confirmed", {}).get("value") for d in depends_on},
            "uses_metric_contract": metric is not None,
            "n_min": n_min,
            "stale": False,
        }
        analysis.append(
            analysis.exposure_path,
            {
                "time": now(), "revision": state["revision"] + 1, "purpose": "exploration_query",
                "partition": "exploration", "result_id": rid, "label": label, "cut": cut, "rows": n_rows,
            },
        )
        return {"result_id": rid, "columns": columns, "rows": values[:20], "row_count": len(values)}

    return analysis.mutate(action="run", params=params, apply=apply, **req)


def decide_propose(
    analysis: Analysis, decision_id: str, *, value: str, rationale: str,
    alternative: str | None = None, **req,
) -> dict:
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", decision_id or ""):
        raise AlibiError("invalid_arguments", "Decision ids are snake_case, for example attribution_window")
    params = {"decision": decision_id, "value": value, "rationale": rationale, "alternative": alternative}

    def apply(state: dict) -> dict:
        proposal_id = _next_id(state, "P")
        entry = state["decisions"].setdefault(decision_id, {"confirmed": None, "proposal": None})
        entry["proposal"] = {
            "proposal_id": proposal_id, "value": value, "rationale": rationale,
            "alternative": alternative, "proposed_at": now(),
        }
        analysis.append(analysis.decisions_log_path, {"event": "proposed", "decision": decision_id, **entry["proposal"]})
        return {"decision": decision_id, "proposal_id": proposal_id}

    return analysis.mutate(action="decide.propose", params=params, apply=apply, **req)


def decide_confirm(
    analysis: Analysis, decision_ids: list[str] | None, *, user_words: str,
    basis: str = "explicit", all_pending: bool = False, **req,
) -> dict:
    words = _require_words(user_words)
    if basis not in ("explicit", "delegated"):
        raise AlibiError("invalid_arguments", "Basis is explicit or delegated")
    params = {"decisions": decision_ids, "all": all_pending, "user_words": words, "basis": basis}

    def apply(state: dict) -> dict:
        pending = [d for d, e in state["decisions"].items() if e["proposal"]]
        if all_pending:
            if state["mode"] == "guided":
                raise AlibiError("batch_confirm_guided", "Guided mode confirms decisions one by one")
            targets = pending
        else:
            targets = decision_ids or []
        if not targets:
            raise AlibiError("nothing_to_confirm", "No proposed decision to confirm")
        if state["mode"] == "guided" and len(targets) > 1:
            raise AlibiError("batch_confirm_guided", "Guided mode confirms decisions one by one")
        stale: list[str] = []
        for d in targets:
            entry = state["decisions"].get(d)
            if not entry or not entry["proposal"]:
                raise AlibiError("nothing_to_confirm", f"Decision {d} has no proposal", decision=d)
            previous = entry["confirmed"]
            prop = entry["proposal"]
            entry["confirmed"] = {
                "value": prop["value"], "rationale": prop["rationale"], "alternative": prop["alternative"],
                "proposal_id": prop["proposal_id"], "user_words": words, "basis": basis,
                "confirmed_at": now(), "revision": state["revision"] + 1,
            }
            entry["proposal"] = None
            if previous is not None and previous["value"] != prop["value"]:
                dependents = [r for r, e in state["results"].items() if d in e["depends_on"]]
                stale += _mark_stale(state, dependents, f"decision {d} changed")
            analysis.append(
                analysis.decisions_log_path,
                {"event": "confirmed", "decision": d, **entry["confirmed"]},
            )
        return {"confirmed": targets, "stale_results": stale}

    return analysis.mutate(action="decide.confirm", params=params, apply=apply, **req)


def decide_withdraw(analysis: Analysis, decision_id: str, **req) -> dict:
    def apply(state: dict) -> dict:
        entry = state["decisions"].get(decision_id)
        if not entry or not entry["proposal"]:
            raise AlibiError("nothing_to_withdraw", f"Decision {decision_id} has no proposal")
        analysis.append(
            analysis.decisions_log_path,
            {"event": "withdrawn", "decision": decision_id, "proposal_id": entry["proposal"]["proposal_id"]},
        )
        entry["proposal"] = None
        if entry["confirmed"] is None:
            del state["decisions"][decision_id]
        return {"withdrawn": decision_id}

    return analysis.mutate(action="decide.withdraw", params={"decision": decision_id}, apply=apply, **req)


# Numbers in a finding statement must come from its result (I5) ---------------------------

_NUMBER = re.compile(r"(?<![\w.])[-+]?\d[\d,]*(?:\.\d+)?%?")


def _numbers_in(text: str) -> list[tuple[str, float, int, bool]]:
    found = []
    for m in _NUMBER.finditer(text):
        raw = m.group(0)
        pct = raw.endswith("%")
        core = raw.rstrip("%").replace(",", "")
        try:
            val = float(core)
        except ValueError:
            continue
        decimals = len(core.split(".")[1]) if "." in core else 0
        found.append((raw, val, decimals, pct))
    return found


def _matches(value: float, decimals: int, pct: bool, candidates: list[float]) -> bool:
    tol = 0.5 * 10 ** (-decimals) + 1e-9
    for c in candidates:
        options = [c, c * 100] if pct else [c]
        if any(abs(o - value) <= tol for o in options):
            return True
    return False


def _numeric(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def unregistered_numbers(statement: str, values: dict) -> list[str]:
    candidates = [float(v) for row in values["rows"] for v in row if _numeric(v)]
    return [raw for raw, val, dec, pct in _numbers_in(statement) if not _matches(val, dec, pct, candidates)]


def quoted_columns(statement: str, values: dict) -> list[str]:
    """The result columns whose cells the statement quotes: what the finding claims about."""
    cols = []
    for _, val, dec, pct in _numbers_in(statement):
        for row in values["rows"]:
            for col, v in zip(values["columns"], row):
                if _numeric(v) and _matches(val, dec, pct, [float(v)]) and col not in cols:
                    cols.append(col)
    return cols


def finding_add(analysis: Analysis, *, result_id: str, statement: str, **req) -> dict:
    params = {"result_id": result_id, "statement": statement}

    def apply(state: dict) -> dict:
        entry = state["results"].get(result_id)
        if entry is None:
            raise AlibiError("unknown_result", f"No result {result_id}", result_id=result_id)
        if entry["stale"]:
            raise AlibiError("stale_result", f"Result {result_id} is stale: {entry.get('stale_reason')}")
        if entry["partition"] != "exploration":
            raise AlibiError("invalid_arguments", "Findings are stated on exploration results")
        record = analysis.get_result(result_id)
        missing = unregistered_numbers(statement, record["values"])
        if missing:
            raise AlibiError(
                "number_not_in_registry",
                "The statement quotes numbers that are not in its result",
                numbers=missing, result_id=result_id,
            )
        fid = _next_id(state, "F")
        state["findings"][fid] = {
            "statement": statement, "result_id": result_id, "holdout_result_id": None,
            "quoted_columns": quoted_columns(statement, record["values"]), "created_at": now(),
        }
        return {"finding": fid}

    return analysis.mutate(action="finding.add", params=params, apply=apply, **req)


def finding_withdraw(analysis: Analysis, finding_id: str, **req) -> dict:
    def apply(state: dict) -> dict:
        if finding_id not in state["findings"]:
            raise AlibiError("unknown_finding", f"No finding {finding_id}")
        del state["findings"][finding_id]
        return {"withdrawn": finding_id}

    return analysis.mutate(action="finding.withdraw", params={"finding": finding_id}, apply=apply, **req)


def confirm_on_holdout(analysis: Analysis, *, user_words: str, **req) -> dict:
    """Open the holdout once and recompute every current finding on it (I2).

    The opening is saved before the first holdout read. A recomputation that fails afterwards is
    a failure, not a refusal: the holdout stays opened and the findings left are never recomputed.
    """
    words = _require_words(user_words)

    def apply(state: dict, checkpoint) -> dict:
        status = state["holdout"]["status"]
        if status == "opened":
            raise AlibiError("holdout_already_opened", "The holdout has already been opened once")
        if status != "sealed":
            raise AlibiError("no_holdout", "This analysis has no sealed holdout")
        if not state["findings"]:
            raise AlibiError("no_findings", "Record at least one finding before opening the holdout")
        stale = [f for f, e in state["findings"].items() if state["results"][e["result_id"]]["stale"]]
        if stale:
            raise AlibiError("stale_result", "Some findings rest on stale results", findings=stale)
        sources = {fid: analysis.get_result(f["result_id"]) for fid, f in state["findings"].items()}
        recomputation = {"status": "started", "findings": list(sources)}
        state["holdout"].update({
            "status": "opened", "opened_at": now(), "opened_in_analyst_words": words,
            "recomputation": recomputation,
        })
        checkpoint(AlibiFailure(
            "holdout_recomputation_failed",
            "The recomputation on the holdout was interrupted. The holdout is opened and cannot be opened again",
            status="interrupted",
        ))
        confirmed = {}
        for fid, source in sources.items():
            finding = state["findings"][fid]
            try:
                columns, values, n_rows = _execute(analysis, state, source["query"], "holdout")
            except Exception as exc:
                cause = exc.code if isinstance(exc, AlibiError) else "internal_error"
                recomputation.update({"status": "failed", "finding": fid, "code": cause})
                raise AlibiFailure(
                    "holdout_recomputation_failed",
                    f"{fid} could not be recomputed on the holdout ({cause}). "
                    "The holdout is opened and cannot be opened again",
                    status="failed", finding=fid, cause=cause, confirmed=confirmed,
                ) from exc
            analysis.append(
                analysis.exposure_path,
                {
                    "time": now(), "revision": state["revision"] + 1, "purpose": "holdout_confirmation",
                    "partition": "holdout", "result_id": _result_id(_identity(state, source["query"], "holdout")),
                    "finding": fid, "rows": n_rows,
                },
            )
            rid = _register(
                analysis, state, final_sql=source["query"], template=source["query_template"],
                metric=source["metric"], partition="holdout", columns=columns, values=values, n_rows=n_rows,
            )["result_id"]
            src_entry = state["results"][finding["result_id"]]
            state["results"][rid] = {
                **src_entry, "label": f"{src_entry['label']} (holdout)", "partition": "holdout",
            }
            finding["holdout_result_id"] = rid
            confirmed[fid] = rid
        recomputation["status"] = "complete"
        return {"confirmed": confirmed}

    return analysis.mutate(
        action="confirm", params={"user_words": words}, apply=apply, checkpoint=True, **req
    )
