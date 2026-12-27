"""The analysis folder on disk: authoritative state, append-only logs, result registry.

Every mutation goes through `Analysis.mutate`, which takes the writer lock, replays a known
request id without writing, refuses a stale revision, and bumps the revision on success.
Evidence (the exposure log) is written when the act happens; what the state references (the
registry, the queries) is written before it; what describes it (the decisions log, question.yaml)
after it. See docs/adr/0001.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable

import yaml

from .errors import AlibiError, AlibiFailure

STATE_SCHEMA = "alibi.state/1"
DIR = ".alibi"


def canonical(value: Any) -> bytes:
    """UTF-8 JSON with sorted keys and no spaces; NaN refused."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        if os.name == "nt":  # pragma: no cover - Windows
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


# Purposes of an exposure record, and events of the decisions log.
STRUCTURAL_INSPECTION = "structural_inspection"
EXPLORATION_QUERY = "exploration_query"
HOLDOUT_CONFIRMATION = "holdout_confirmation"
PURPOSES = (STRUCTURAL_INSPECTION, EXPLORATION_QUERY, HOLDOUT_CONFIRMATION)
DECISION_EVENTS = ("proposed", "confirmed", "withdrawn")


class Analysis:
    """One ad hoc request = one folder.

    Its interface speaks the domain: the state, the exposure log, the decisions log, the result
    registry, the queries, the question card mirror and the report. Only `root` and
    `snapshot_path` are locations.
    """

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.dir = self.root / DIR
        self._state_path = self.dir / "state.json"
        self._registry_dir = self.dir / "registry"
        self._exposure_path = self.dir / "exposure.jsonl"
        self._decisions_log_path = self.dir / "decisions.jsonl"
        self._queries_dir = self.root / "queries"

    @property
    def snapshot_path(self) -> Path:
        return self.dir / "snapshot" / "data.parquet"

    def exists(self) -> bool:
        return self._state_path.exists()

    # State -------------------------------------------------------------------------------
    def load(self) -> dict:
        if not self.exists():
            raise AlibiError(
                "not_an_analysis", f"No Alibi analysis at {self.root}", path=str(self.root)
            )
        state = json.loads(self._state_path.read_text(encoding="utf-8"))
        digest = state.pop("state_sha256", None)
        if digest is not None and digest != sha256(canonical(state)):
            raise AlibiError("state_corrupted", "state.json does not match its digest")
        return state

    def save(self, state: dict) -> None:
        body = dict(state)
        body.pop("state_sha256", None)
        body["state_sha256"] = sha256(canonical({k: v for k, v in body.items() if k != "state_sha256"}))
        write_atomic(
            self._state_path,
            json.dumps(body, indent=2, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )

    def create(self, state: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self._registry_dir.mkdir(exist_ok=True)
        self._exposure_path.touch()
        self._decisions_log_path.touch()
        self.save(state)

    # Exposure log (I3): evidence, written when the data is read, never undone ---------------
    def record_exposure(self, purpose: str, *, revision: int, **fields) -> None:
        if purpose not in PURPOSES:
            raise ValueError(f"Unknown exposure purpose {purpose}")
        _append(self._exposure_path, {"time": now(), "revision": revision, "purpose": purpose, **fields})

    def exposure(self, purpose: str | None = None) -> list[dict]:
        return [r for r in _read_jsonl(self._exposure_path) if purpose is None or r["purpose"] == purpose]

    # Decisions log (I4): describes the state, written after it -----------------------------
    def decision_log(self) -> list[dict]:
        return _read_jsonl(self._decisions_log_path)

    # Registry (I5) and queries: referenced by the state, written before it -----------------
    def put_result(self, record: dict) -> None:
        path = self._registry_dir / f"{record['result_id']}.json"
        if not path.exists():
            write_atomic(path, json.dumps(record, indent=2, ensure_ascii=False).encode("utf-8"))

    def get_result(self, result_id: str) -> dict:
        path = self._registry_dir / f"{result_id}.json"
        if not path.exists():
            raise AlibiError("unknown_result", f"No result {result_id} in the registry", result_id=result_id)
        record = json.loads(path.read_text(encoding="utf-8"))
        expected = sha256(canonical(record["values"]))
        if record["output_sha256"] != expected:
            raise AlibiError("result_corrupted", f"Result {result_id} does not match its digest")
        return record

    def write_query(self, sql: str) -> None:
        write_atomic(self._queries_dir / f"{sha256(sql.encode('utf-8'))[:12]}.sql", (sql.strip() + "\n").encode("utf-8"))

    # Readable copies of the state ----------------------------------------------------------
    def _write_card_mirror(self, state: dict) -> None:
        card = state["card"]
        if card["status"] == "empty":
            return
        body = {"status": card["status"], **card["fields"]}
        if card.get("user_words"):
            body["confirmed_in_analyst_words"] = card["user_words"]
        write_atomic(
            self.root / "question.yaml",
            yaml.safe_dump(body, sort_keys=False, allow_unicode=True).encode("utf-8"),
        )

    def write_report(self, html: str) -> Path:
        out = self.root / "report" / "analysis.html"
        write_atomic(out, html.encode("utf-8"))
        return out

    # Mutations ---------------------------------------------------------------------------
    def mutate(
        self,
        *,
        request_id: str | None,
        expected_revision: int | None,
        action: str,
        params: dict,
        apply: Callable[[dict, Mutation], dict],
    ) -> dict:
        """Apply one request under the lock. `apply(state, folder)` edits the state, writes through
        `folder` and returns the receipt.

        A refusal before `folder.checkpoint()` changes nothing: the decision log lines it queued are
        dropped. After the checkpoint, an exception still saves the state as `apply` left it and is
        raised as an `AlibiFailure`. After every save, the queued decision log lines are written and
        the question card mirror is regenerated.
        """
        if not request_id:
            raise AlibiError("invalid_arguments", "--request-id is required on every mutation")
        if expected_revision is None:
            raise AlibiError("invalid_arguments", "--expected-revision is required on every mutation")
        request_hash = sha256(canonical({"action": action, "params": params}))
        with file_lock(self.dir / "lock"):
            state = self.load()
            known = state["requests"].get(request_id)
            if known is not None:
                if known["hash"] != request_hash:
                    raise AlibiError(
                        "idempotency_conflict",
                        f"Request id {request_id} was already used for a different request",
                    )
                if "failure" in known:
                    raise AlibiFailure.from_payload(known["failure"], replayed=True)
                return {**known["receipt"], "replayed": True}
            if expected_revision != state["revision"]:
                raise AlibiError(
                    "stale_revision",
                    f"Expected revision {expected_revision}, the analysis is at {state['revision']}",
                    current_revision=state["revision"],
                )
            folder = Mutation(self, state, request_id, request_hash)
            try:
                receipt = apply(state, folder)
            except Exception as exc:
                if not folder.checkpointed:
                    raise
                failure = exc if isinstance(exc, AlibiFailure) else AlibiFailure(
                    "failed_after_checkpoint", f"The request failed after changing the analysis: {exc!r}"
                )
                state["revision"] += 1
                state["requests"][request_id] = {"hash": request_hash, "failure": failure.payload()}
                self._commit(state, folder)
                raise failure from exc
            state["revision"] += 1
            receipt = {**receipt, "action": action, "revision": state["revision"], "replayed": False}
            state["requests"][request_id] = {"hash": request_hash, "receipt": receipt}
            self._commit(state, folder)
            return receipt

    def _commit(self, state: dict, folder: Mutation) -> None:
        self.save(state)
        for event in folder.decision_events:
            _append(self._decisions_log_path, event)
        self._write_card_mirror(state)


class Mutation:
    """What `apply` writes through while `Analysis.mutate` applies one request."""

    def __init__(self, analysis: Analysis, state: dict, request_id: str, request_hash: str):
        self._analysis = analysis
        self._state = state
        self._request_id = request_id
        self._request_hash = request_hash
        self.checkpointed = False
        self.decision_events: list[dict] = []

    def checkpoint(self, interrupted: AlibiFailure) -> None:
        """Save the state with a new revision before `apply` goes on, once, after its last guard.

        Evidence recorded from then on (a holdout opening) cannot be undone, and the request can no
        longer be refused. `interrupted` is the failure a replay raises if the process dies before
        the end.
        """
        if self.checkpointed:
            raise RuntimeError("checkpoint() may be called once per mutation")
        self._state["revision"] += 1
        self._state["requests"][self._request_id] = {"hash": self._request_hash, "failure": interrupted.payload()}
        self._analysis.save(self._state)
        self.checkpointed = True

    def record_exposure(self, purpose: str, **fields) -> None:
        """Written now, with the revision this request will save."""
        self._analysis.record_exposure(purpose, revision=self._state["revision"] + 1, **fields)

    def put_result(self, record: dict) -> None:
        self._analysis.put_result(record)

    def write_query(self, sql: str) -> None:
        self._analysis.write_query(sql)

    def log_decision(self, event: str, decision: str, **fields) -> None:
        """Queued, and written after the state is saved."""
        if event not in DECISION_EVENTS:
            raise ValueError(f"Unknown decision event {event}")
        self.decision_events.append({"event": event, "decision": decision, **fields})


def _append(path: Path, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
