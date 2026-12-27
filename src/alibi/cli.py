"""`alibi` command line. One JSON document on stdout per command.

Exit codes: 0 success (or replay), 1 internal error, 2 refusal without effect.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import engine, render
from .errors import AlibiError, AlibiFailure
from .store import Analysis


def _words(args) -> str | None:
    if getattr(args, "user_words_file", None):
        return Path(args.user_words_file).read_text(encoding="utf-8")
    return getattr(args, "user_words", None)


def _sql(args) -> str:
    if args.sql_file:
        return Path(args.sql_file).read_text(encoding="utf-8")
    if args.sql:
        return args.sql
    raise AlibiError("invalid_arguments", "Give --sql or --sql-file")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="alibi", description="Traceable ad hoc analysis: every number has an alibi.")
    sub = p.add_subparsers(dest="command", required=True)

    def analysis_arg(sp):
        sp.add_argument("--analysis", "-a", default=".", help="Analysis folder (default: current folder)")

    def mutation_args(sp):
        analysis_arg(sp)
        sp.add_argument("--request-id", required=True, help="Unique id; a replay with the same id is not applied twice")
        sp.add_argument("--expected-revision", type=int, required=True, help="Revision read from alibi status")

    def words_args(sp):
        g = sp.add_mutually_exclusive_group(required=True)
        g.add_argument("--user-words", help="The analyst's own words")
        g.add_argument("--user-words-file", help="UTF-8 file holding the analyst's own words")

    sp = sub.add_parser("new", help="Open an analysis on a source table")
    sp.add_argument("path")
    sp.add_argument("--db", required=True, help="DuckDB database file")
    sp.add_argument("--source", required=True, help="Source table")
    sp.add_argument("--key", required=True, help="Column identifying one row")
    sp.add_argument("--type", required=True, dest="type_id")
    sp.add_argument("--mode", default="guided", choices=["guided", "express"])
    sp.add_argument("--no-agent-files", action="store_true", help="Do not install CLAUDE.md and the Claude Code skill")

    sp = sub.add_parser("status", help="Show the state, the caveats and the next step")
    analysis_arg(sp)

    card = sub.add_parser("card", help="Question card").add_subparsers(dest="card_cmd", required=True)
    sp = card.add_parser("propose")
    mutation_args(sp)
    sp.add_argument("--json", required=True, dest="fields_json")
    sp = card.add_parser("confirm")
    mutation_args(sp)
    words_args(sp)

    sp = sub.add_parser("seal", help="Freeze the snapshot and set the holdout aside")
    mutation_args(sp)
    sp.add_argument("--holdout", help="SQL predicate selecting the holdout rows")
    sp.add_argument("--no-holdout", action="store_true", help="Seal without holdout (express or descriptive types)")
    words_args(sp)

    sp = sub.add_parser("run", help="Run a query on the exploration partition")
    mutation_args(sp)
    sp.add_argument("--sql")
    sp.add_argument("--sql-file")
    sp.add_argument("--label", required=True)
    sp.add_argument("--cut", help="Plain description of the filter or segment")
    sp.add_argument("--depends-on", default="", help="Comma-separated decision ids")
    sp.add_argument("--n-column", help="Result column holding the sample size per row")

    dec = sub.add_parser("decide", help="Analytical decisions").add_subparsers(dest="decide_cmd", required=True)
    sp = dec.add_parser("propose")
    mutation_args(sp)
    sp.add_argument("decision")
    sp.add_argument("--value", required=True)
    sp.add_argument("--rationale", required=True)
    sp.add_argument("--alternative")
    sp = dec.add_parser("confirm")
    mutation_args(sp)
    sp.add_argument("decisions", nargs="*")
    sp.add_argument("--all", action="store_true", help="Confirm every proposal at once (express mode)")
    sp.add_argument("--basis", default="explicit", choices=["explicit", "delegated"])
    words_args(sp)
    sp = dec.add_parser("withdraw")
    mutation_args(sp)
    sp.add_argument("decision")

    fin = sub.add_parser("finding", help="Findings").add_subparsers(dest="finding_cmd", required=True)
    sp = fin.add_parser("add")
    mutation_args(sp)
    sp.add_argument("--result", required=True)
    sp.add_argument("--statement", required=True)
    sp = fin.add_parser("withdraw")
    mutation_args(sp)
    sp.add_argument("finding")

    sp = sub.add_parser("confirm", help="Open the holdout once and recompute every finding on it")
    mutation_args(sp)
    words_args(sp)

    sp = sub.add_parser("render", help="Write report/analysis.html")
    analysis_arg(sp)
    return p


def dispatch(args) -> dict:
    if args.command == "new":
        return engine.new(
            args.path, db=args.db, source=args.source, key=args.key, type_id=args.type_id, mode=args.mode,
            agent=not args.no_agent_files,
        )

    a = Analysis(args.analysis)
    if args.command == "status":
        return render.status(a)
    if args.command == "render":
        return render.render(a)

    req = {"request_id": args.request_id, "expected_revision": args.expected_revision}
    if args.command == "card":
        if args.card_cmd == "propose":
            try:
                fields = json.loads(args.fields_json)
            except json.JSONDecodeError as exc:
                raise AlibiError("invalid_arguments", f"--json is not valid JSON: {exc}") from exc
            return _ok(engine.card_propose(a, fields, **req))
        return _ok(engine.card_confirm(a, _words(args), **req))
    if args.command == "seal":
        if bool(args.holdout) == bool(args.no_holdout):
            raise AlibiError("invalid_arguments", "Give exactly one of --holdout or --no-holdout")
        return _ok(engine.seal(a, holdout=args.holdout, user_words=_words(args), **req))
    if args.command == "run":
        deps = [d for d in args.depends_on.split(",") if d]
        return _ok(engine.run(a, sql=_sql(args), label=args.label, cut=args.cut, depends_on=deps, n_column=args.n_column, **req))
    if args.command == "decide":
        if args.decide_cmd == "propose":
            return _ok(engine.decide_propose(a, args.decision, value=args.value, rationale=args.rationale, alternative=args.alternative, **req))
        if args.decide_cmd == "confirm":
            return _ok(engine.decide_confirm(a, args.decisions, user_words=_words(args), basis=args.basis, all_pending=args.all, **req))
        return _ok(engine.decide_withdraw(a, args.decision, **req))
    if args.command == "finding":
        if args.finding_cmd == "add":
            return _ok(engine.finding_add(a, result_id=args.result, statement=args.statement, **req))
        return _ok(engine.finding_withdraw(a, args.finding, **req))
    if args.command == "confirm":
        return _ok(engine.confirm_on_holdout(a, user_words=_words(args), **req))
    raise AlibiError("invalid_arguments", f"Unknown command {args.command}")  # pragma: no cover


def _ok(receipt: dict) -> dict:
    return {"schema": "alibi.receipt/1", "ok": True, **receipt}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        out, code = dispatch(args), 0
    except AlibiError as err:
        out, code = err.payload(), 2
    except AlibiFailure as err:
        out, code = err.payload(), 3
    except Exception as exc:  # noqa: BLE001 - the contract is one JSON document, always
        out, code = {"schema": "alibi.error/1", "ok": False, "code": "internal_error", "message": repr(exc), "details": {}}, 1
    sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2) + "\n")
    return code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
