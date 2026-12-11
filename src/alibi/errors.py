"""Refusals. Every refusal has a stable code and changes nothing."""

from __future__ import annotations


class AlibiError(Exception):
    """A refusal without effect. The CLI prints it as JSON and exits with code 2."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details

    def payload(self) -> dict:
        return {
            "schema": "alibi.error/1",
            "ok": False,
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }
