"""Refusals and failures. A refusal has a stable code and changes nothing; a failure changed the analysis."""

from __future__ import annotations


class _Outcome(Exception):
    schema: str

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def payload(self) -> dict:
        return {
            "schema": self.schema,
            "ok": False,
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class AlibiError(_Outcome):
    """A refusal without effect. The CLI prints it as JSON and exits with code 2."""

    schema = "alibi.error/1"


class AlibiFailure(_Outcome):
    """A failure after the analysis changed, recorded in the state. The CLI exits with code 3.

    It is never a second chance: replaying the request raises the same failure.
    """

    schema = "alibi.failure/1"

    @classmethod
    def from_payload(cls, payload: dict, **extra) -> AlibiFailure:
        return cls(payload["code"], payload["message"], **{**payload["details"], **extra})
