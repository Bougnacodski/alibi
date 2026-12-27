"""One test per invariant and refusal of docs/SPEC.md."""

from __future__ import annotations

import json

import duckdb
import pytest
import yaml

from alibi import caveats, engine, render
from alibi.cli import main
from alibi.errors import AlibiError, AlibiFailure

from .conftest import GROUP_SQL, Driver


def code_of(fn, *args, **kw) -> str:
    with pytest.raises(AlibiError) as exc:
        fn(*args, **kw)
    return exc.value.code


def confirm_mandatory(d: Driver, decisions=("periods", "segments", "denominator")):
    for dec in decisions:
        d.decide_propose(dec, value=f"{dec} value", rationale="because")
        d.decide_confirm([dec], user_words=f"Agreed on {dec}.")


def ids(d: Driver) -> list[str]:
    return list(d.a.load()["findings"])


# I1: question card first ------------------------------------------------------------------


def test_no_query_before_card(make):
    d = make(card=False)
    assert code_of(d.run, sql="SELECT 1 AS x", label="peek") == "card_not_confirmed"


def test_no_query_before_seal(make):
    d = make(holdout=False)
    assert code_of(d.run, sql="SELECT 1 AS x", label="peek") == "not_sealed"


def test_card_needs_required_fields(make):
    d = make(card=False)
    d.card_propose({"question": "q"})
    assert code_of(d.card_confirm, "Yes, go.") == "card_incomplete"


# I2: holdout set aside and opened once -----------------------------------------------------


def test_guided_needs_a_holdout(make):
    d = make(holdout=False)
    assert code_of(d.seal, holdout=None, user_words="No holdout please.") == "holdout_required"


def test_holdout_opened_once(make):
    d = make()
    res = d.run(sql=GROUP_SQL, label="by group")
    d.finding_add(result_id=res["result_id"], statement="B averages 113.0 against 103.0 for A.")
    d.confirm_on_holdout(user_words="Final, open it.")
    assert code_of(d.confirm_on_holdout, user_words="Again please.") == "holdout_already_opened"


FAILS_ON_HOLDOUT_SQL = "SELECT CASE WHEN count(*) = 80 THEN error('holdout only') ELSE count(*) END AS n FROM data"


def add_finding_failing_on_holdout(d: Driver) -> None:
    res = d.run(sql=GROUP_SQL, label="by group")
    d.finding_add(result_id=res["result_id"], statement="B averages 113.0 against 103.0 for A.")
    res = d.run(sql=FAILS_ON_HOLDOUT_SQL, label="count")
    d.finding_add(result_id=res["result_id"], statement="There are 320 sales.")


def test_a_failed_opening_still_opens_the_holdout(make):
    d = make()
    add_finding_failing_on_holdout(d)
    with pytest.raises(AlibiFailure) as exc:
        d.confirm_on_holdout(user_words="Final, open it.")
    assert exc.value.code == "holdout_recomputation_failed"
    assert exc.value.details["finding"] == "F2" and exc.value.details["cause"] == "query_failed"
    assert code_of(d.confirm_on_holdout, user_words="Again please.") == "holdout_already_opened"


def test_a_failed_opening_keeps_what_succeeded(make):
    d = make()
    add_finding_failing_on_holdout(d)
    rev = d.a.load()["revision"]
    with pytest.raises(AlibiFailure):
        engine.confirm_on_holdout(d.a, user_words="Final, open it.", request_id="c1", expected_revision=rev)
    state = d.a.load()
    assert state["revision"] == rev + 2
    assert state["holdout"]["recomputation"] == {"status": "failed", "findings": ["F1", "F2"], "finding": "F2", "code": "query_failed"}
    assert state["findings"]["F1"]["holdout_result_id"] and state["findings"]["F2"]["holdout_result_id"] is None
    looks = [r["finding"] for r in d.a.exposure("holdout_confirmation")]
    assert looks == ["F1"]
    with pytest.raises(AlibiFailure) as replay:
        engine.confirm_on_holdout(d.a, user_words="Final, open it.", request_id="c1", expected_revision=rev)
    assert replay.value.details["replayed"] and replay.value.details["finding"] == "F2"
    assert d.a.load()["revision"] == rev + 2


class Crash(BaseException):
    """The process dies: nothing after it runs."""


def test_an_interrupted_opening_is_never_run_again(make, monkeypatch):
    d = make()
    add_finding_failing_on_holdout(d)
    rev = d.a.load()["revision"]

    def crash(*args, **kw):
        raise Crash

    with monkeypatch.context() as m:
        m.setattr(engine, "_execute", crash)
        with pytest.raises(Crash):
            engine.confirm_on_holdout(d.a, user_words="Final, open it.", request_id="c1", expected_revision=rev)
    state = d.a.load()
    assert state["revision"] == rev + 1
    assert state["holdout"]["status"] == "opened" and state["holdout"]["recomputation"]["status"] == "started"
    with pytest.raises(AlibiFailure) as replay:
        engine.confirm_on_holdout(d.a, user_words="Final, open it.", request_id="c1", expected_revision=rev)
    assert replay.value.details["status"] == "interrupted"
    assert code_of(d.confirm_on_holdout, user_words="Again please.") == "holdout_already_opened"
    assert {i["id"] for i in caveats.compute(d.a, d.a.load())["items"]} >= {"holdout_recomputation_failed"}


def test_a_failed_recomputation_blocks_in_express(make):
    d = make(mode="express")
    add_finding_failing_on_holdout(d)
    with pytest.raises(AlibiFailure):
        d.confirm_on_holdout(user_words="Final, open it.")
    found = {(i["id"], i["about"]): i["level"] for i in caveats.compute(d.a, d.a.load())["items"]}
    assert found[("holdout_recomputation_failed", "F2")] == "blocking"
    assert ("finding_not_confirmed", "F2") not in found


def test_a_successful_opening_takes_two_revisions(make):
    d = make()
    res = d.run(sql=GROUP_SQL, label="by group")
    d.finding_add(result_id=res["result_id"], statement="B averages 113.0 against 103.0 for A.")
    rev = d.a.load()["revision"]
    out = d.confirm_on_holdout(user_words="Final, open it.")
    assert out["revision"] == rev + 2 == d.a.load()["revision"]
    assert d.a.load()["holdout"]["recomputation"]["status"] == "complete"


def test_a_failure_exits_with_code_3(make, capsys):
    d = make()
    add_finding_failing_on_holdout(d)
    rev = str(d.a.load()["revision"])
    assert main(["confirm", "--analysis", str(d.a.root), "--request-id", "c1", "--expected-revision", rev,
                 "--user-words", "Final, open it."]) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["schema"] == "alibi.failure/1" and out["code"] == "holdout_recomputation_failed"


def test_queries_cannot_read_the_snapshot_file(make):
    d = make()
    path = d.a.snapshot_path
    sql = f"SELECT count(*) AS n FROM read_parquet('{path}')"
    assert code_of(d.run, sql=sql, label="sneak") == "query_failed"


def test_exploration_excludes_holdout_rows(make):
    d = make()
    res = d.run(sql="SELECT count(*) AS n, sum(CASE WHEN id % 5 = 0 THEN 1 ELSE 0 END) AS held FROM data", label="count")
    assert res["rows"] == [[320, 0]]


def test_sealed_snapshot_cannot_change(make):
    d = make()
    assert code_of(d.seal, holdout="id % 3 = 0", user_words="Another holdout.") == "already_sealed"


def test_snapshot_tampering_is_detected(make):
    d = make()
    d.a.snapshot_path.write_bytes(b"tampered")
    assert code_of(d.run, sql="SELECT 1 AS x", label="x") == "snapshot_corrupted"


def test_key_must_be_unique(tmp_path, db):
    with duckdb.connect(str(db)) as con:
        con.execute("INSERT INTO sales VALUES (1, 'A', 1.0)")
    root = tmp_path / "dup"
    engine.new(root, db=str(db), source="sales", key="id", type_id="sizing", mode="express")
    d = Driver(root)
    d.card_propose({"question": "q", "population": "p", "metric": "m"})
    d.card_confirm("Yes, go.")
    assert code_of(d.seal, holdout=None, user_words="No holdout.") == "key_not_unique"


# I3: every query is logged -----------------------------------------------------------------


def test_every_run_is_logged(make):
    d = make()
    d.run(sql=GROUP_SQL, label="one", cut="all")
    d.run(sql=GROUP_SQL, label="again", cut="all")  # same result, still a look
    looks = d.a.exposure("exploration_query")
    assert [r["label"] for r in looks] == ["one", "again"]


# I4: analyst's words -----------------------------------------------------------------------


def test_confirmation_needs_words(make):
    d = make()
    d.decide_propose("periods", value="2026", rationale="r")
    assert code_of(d.decide_confirm, ["periods"], user_words=" ok") == "user_words_required"


def test_batch_confirmation_only_in_express(make):
    g = make()
    g.decide_propose("periods", value="2026", rationale="r")
    g.decide_propose("segments", value="A/B", rationale="r")
    assert code_of(g.decide_confirm, None, user_words="All good.", all_pending=True) == "batch_confirm_guided"
    e = make(mode="express", holdout=None)
    e.decide_propose("periods", value="2026", rationale="r")
    e.decide_propose("segments", value="A/B", rationale="r")
    assert e.decide_confirm(None, user_words="All good.", all_pending=True)["confirmed"] == ["periods", "segments"]


def test_a_refused_confirmation_leaves_no_line_in_the_decisions_log(make):
    d = make(mode="express", holdout=None)
    d.decide_propose("periods", value="2026", rationale="r")
    assert code_of(d.decide_confirm, ["periods", "nope"], user_words="Both agreed.") == "nothing_to_confirm"
    assert [e["event"] for e in d.a.decision_log()] == ["proposed"]


def test_question_card_mirror_follows_the_state(make):
    d = make(card=False)
    d.card_propose({"question": "q"})
    assert code_of(d.card_confirm, "Yes, go.") == "card_incomplete"
    assert yaml.safe_load((d.a.root / "question.yaml").read_text())["status"] == "proposed"
    d.card_propose({"question": "q", "decision": "d", "decision_owner": "o", "population": "p", "period": "p", "metric": "m"})
    d.card_confirm("Yes, go.")
    mirror = yaml.safe_load((d.a.root / "question.yaml").read_text())
    assert mirror["status"] == "confirmed" and mirror["confirmed_in_analyst_words"] == "Yes, go."


def test_changing_a_decision_makes_dependents_stale(make):
    d = make()
    d.decide_propose("segments", value="A/B", rationale="r")
    d.decide_confirm(["segments"], user_words="Agreed, A versus B.")
    res = d.run(sql=GROUP_SQL, label="by group", depends_on=["segments"])
    d.decide_propose("segments", value="A/B/C", rationale="r2")
    out = d.decide_confirm(["segments"], user_words="Actually three segments.")
    assert out["stale_results"] == [res["result_id"]]
    assert code_of(d.finding_add, result_id=res["result_id"], statement="B is higher.") == "stale_result"


# I5: numbers come from the registry --------------------------------------------------------


def test_numbers_must_come_from_the_result(make):
    d = make()
    res = d.run(sql=GROUP_SQL, label="by group")
    assert code_of(d.finding_add, result_id=res["result_id"], statement="B averages 120.5.") == "number_not_in_registry"
    d.finding_add(result_id=res["result_id"], statement="B averages 113.0 against 103.0 for A.")


def test_registry_tampering_is_detected(make):
    d = make()
    rid = d.run(sql=GROUP_SQL, label="by group")["result_id"]
    path = d.a.root / ".alibi" / "registry" / f"{rid}.json"  # past the interface on purpose: an attack
    rec = json.loads(path.read_text())
    rec["values"]["rows"][0][2] = 999.0
    path.write_text(json.dumps(rec))
    assert code_of(d.a.get_result, rid) == "result_corrupted"


# I6: computed caveats ----------------------------------------------------------------------


def caveat_ids(d: Driver) -> set[str]:
    return {i["id"] for i in caveats.compute(d.a, d.a.load())["items"]}


def test_robust_finding_is_defensible(make):
    d = make()
    confirm_mandatory(d)
    res = d.run(sql=GROUP_SQL, label="by group", n_column="n")
    d.finding_add(result_id=res["result_id"], statement="B averages 113.0 against 103.0 for A.")
    assert "finding_not_confirmed" in caveat_ids(d)
    d.confirm_on_holdout(user_words="Final, open it.")
    cav = caveats.compute(d.a, d.a.load())
    assert cav["badge"]["kind"] == "defensible", cav["items"]


def test_holdout_disagreement_blocks(tmp_path):
    db = tmp_path / "trap.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("CREATE TABLE sales (id INTEGER, grp VARCHAR, amount DOUBLE)")
        # The gap between groups exists only in rows 1-300; the holdout (id > 300) has none.
        rows = [(i, "A" if i % 2 else "B", 100.0 + (20 if (i % 2 == 0 and i <= 300) else 0)) for i in range(1, 401)]
        con.executemany("INSERT INTO sales VALUES (?, ?, ?)", rows)
    (tmp_path / "c.yaml").write_text(
        "contract: {version: '1'}\nmodel: {metrics: [{name: avg_amount, expression: AVG(amount)}]}\n"
    )
    root = tmp_path / "trap"
    engine.new(root, db=str(db), source="sales", key="id", type_id="comparison")
    d = Driver(root)
    d.card_propose({"question": "q", "decision": "d", "decision_owner": "o", "population": "p", "period": "p",
                    "metric": {"name": "avg_amount", "contract": str(tmp_path / "c.yaml"), "version": "1"}})
    d.card_confirm("Yes, that is it.")
    d.seal(holdout="id > 300", user_words="Last hundred rows aside.")
    res = d.run(sql=GROUP_SQL, label="by group")
    d.finding_add(result_id=res["result_id"], statement="B averages 120.0 against 100.0 for A.")
    d.confirm_on_holdout(user_words="Final, open it.")
    assert "holdout_disagrees" in caveat_ids(d)


def test_metric_outside_contract_blocks(make):
    d = make()
    res = d.run(sql="SELECT grp, round(avg(amount), 1) AS avg FROM data GROUP BY grp ORDER BY grp", label="raw")
    d.finding_add(result_id=res["result_id"], statement="B averages 113.0.")
    assert "metric_outside_contract" in caveat_ids(d)


def test_express_without_holdout_is_a_caveat(make):
    d = make(mode="express", holdout=None)
    res = d.run(sql=GROUP_SQL, label="by group")
    d.finding_add(result_id=res["result_id"], statement="B averages 113.0.")
    found = {i["id"]: i["level"] for i in caveats.compute(d.a, d.a.load())["items"]}
    assert found["no_holdout"] == "caveat"


def test_causal_wording_is_flagged(make):
    d = make()
    res = d.run(sql=GROUP_SQL, label="by group")
    d.finding_add(result_id=res["result_id"], statement="Being in group B drove a higher average, 113.0.")
    assert "causal_reading" in caveat_ids(d)


def test_unconfirmed_decision_blocks(make):
    d = make()
    d.decide_propose("periods", value="2026", rationale="r")
    assert "decision_unconfirmed" in caveat_ids(d)


# Write contract ----------------------------------------------------------------------------


def test_stale_revision_and_idempotency(make):
    d = make()
    rev = d.a.load()["revision"]
    first = engine.decide_propose(d.a, "periods", value="2026", rationale="r", request_id="x1", expected_revision=rev)
    replay = engine.decide_propose(d.a, "periods", value="2026", rationale="r", request_id="x1", expected_revision=rev)
    assert replay["replayed"] and replay["proposal_id"] == first["proposal_id"]
    with pytest.raises(AlibiError) as exc:
        engine.decide_propose(d.a, "periods", value="2027", rationale="r", request_id="x1", expected_revision=rev)
    assert exc.value.code == "idempotency_conflict"
    with pytest.raises(AlibiError) as exc:
        engine.decide_propose(d.a, "periods", value="2027", rationale="r", request_id="x2", expected_revision=rev)
    assert exc.value.code == "stale_revision"


def test_render_and_cli(make, capsys):
    d = make()
    rid = d.run(sql=GROUP_SQL, label="by group")["result_id"]
    out = render.render(d.a)
    html = (d.a.root / "report" / "analysis.html").read_text()
    assert rid in html and out["badge"]["kind"] == "not_defensible"
    assert main(["status", "--analysis", str(d.a.root)]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["revision"] == d.a.load()["revision"]
    assert main(["run", "--analysis", str(d.a.root), "--request-id", "c1", "--expected-revision", "0",
                 "--sql", "SELECT 1 AS x", "--label", "x"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "stale_revision"
