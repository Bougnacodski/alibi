"""The analysis folder on disk: authoritative state, append-only logs, result registry.

Every mutation goes through `Analysis.mutate`, which takes the writer lock, replays a known
request id without writing, refuses a stale revision, and bumps the revision on success.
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


class Analysis:
    """One ad hoc request = one folder."""

    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()
        self.dir = self.root / DIR

    # Paths -------------------------------------------------------------------------------
    @property
    def state_path(self) -> Path:
        return self.dir / "state.json"

    @property
    def registry_dir(self) -> Path:
        return self.dir / "registry"

    @property
    def exposure_path(self) -> Path:
        return self.dir / "exposure.jsonl"

    @property
    def decisions_log_path(self) -> Path:
        return self.dir / "decisions.jsonl"

    @property
    def snapshot_path(self) -> Path:
        return self.dir / "snapshot" / "data.parquet"

    @property
    def queries_dir(self) -> Path:
        return self.root / "queries"

    def exists(self) -> bool:
        return self.state_path.exists()

    # State -------------------------------------------------------------------------------
    def load(self) -> dict:
        if not self.exists():
            raise AlibiError(
                "not_an_analysis", f"No Alibi analysis at {self.root}", path=str(self.root)
            )
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        digest = state.pop("state_sha256", None)
        if digest is not None and digest != sha256(canonical(state)):
            raise AlibiError("state_corrupted", "state.json does not match its digest")
        return state

    def save(self, state: dict) -> None:
        body = dict(state)
        body.pop("state_sha256", None)
        body["state_sha256"] = sha256(canonical({k: v for k, v in body.items() if k != "state_sha256"}))
        write_atomic(
            self.state_path,
            json.dumps(body, indent=2, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )

    def create(self, state: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.registry_dir.mkdir(exist_ok=True)
        self.exposure_path.touch()
        self.decisions_log_path.touch()
        self.save(state)

    # Logs --------------------------------------------------------------------------------
    def append(self, path: Path, record: dict) -> None:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def read_jsonl(self, path: Path) -> list[dict]:
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    # Registry ----------------------------------------------------------------------------
    def put_result(self, record: dict) -> None:
        path = self.registry_dir / f"{record['result_id']}.json"
        if not path.exists():
            write_atomic(path, json.dumps(record, indent=2, ensure_ascii=False).encode("utf-8"))

    def get_result(self, result_id: str) -> dict:
        path = self.registry_dir / f"{result_id}.json"
        if not path.exists():
            raise AlibiError("unknown_result", f"No result {result_id} in the registry", result_id=result_id)
        record = json.loads(path.read_text(encoding="utf-8"))
        expected = sha256(canonical(record["values"]))
        if record["output_sha256"] != expected:
            raise AlibiError("result_corrupted", f"Result {result_id} does not match its digest")
        return record

    # Mutations ---------------------------------------------------------------------------
    def mutate(
        self,
        *,
        request_id: str | None,
        expected_revision: int | None,
        action: str,
        params: dict,
        apply: Callable[..., dict],
        checkpoint: bool = False,
    ) -> dict:
        """Apply one request under the lock. `apply` edits the state and returns the receipt.

        With `checkpoint=True`, `apply(state, checkpoint)` may call `checkpoint(interrupted)` once,
        after its last guard: the state is saved with a new revision before `apply` goes on, so
        evidence it then records (a holdout opening) cannot be undone. From then on the request
        cannot be refused: an exception still saves the state as `apply` left it and is raised as
        an `AlibiFailure`. `interrupted` is the failure a replay raises if the process dies before
        the end.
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
            saved = False

            def save_checkpoint(interrupted: AlibiFailure) -> None:
                nonlocal saved
                if saved:
                    raise RuntimeError("checkpoint() may be called once per mutation")
                state["revision"] += 1
                state["requests"][request_id] = {"hash": request_hash, "failure": interrupted.payload()}
                self.save(state)
                saved = True

            try:
                receipt = apply(state, save_checkpoint) if checkpoint else apply(state)
            except Exception as exc:
                if not saved:
                    raise
                failure = exc if isinstance(exc, AlibiFailure) else AlibiFailure(
                    "failed_after_checkpoint", f"The request failed after changing the analysis: {exc!r}"
                )
                state["revision"] += 1
                state["requests"][request_id] = {"hash": request_hash, "failure": failure.payload()}
                self.save(state)
                raise failure from exc
            state["revision"] += 1
            receipt = {**receipt, "action": action, "revision": state["revision"], "replayed": False}
            state["requests"][request_id] = {"hash": request_hash, "receipt": receipt}
            self.save(state)
            return receipt
