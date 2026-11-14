"""Error types raised by the Oceanus client.

The platform answers every failure with the same envelope::

    {"error": {"code", "message", "retryable", "details"},
     "request_id": "...", "trace_id": "..."}

The client preserves that envelope instead of flattening it into a string, so a
caller can branch on 'code' and quote 'request_id' / 'trace_id' when asking an
operator to look the request up in the audit log.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional


class OceanusError(Exception):
    """Base class for every client failure."""


class ConfigError(OceanusError):
    """The client is misconfigured (missing URL, tokens, credentials)."""


class TransportError(OceanusError):
    """The HTTP request never produced a usable response."""

    def __init__(self, method: str, url: str, reason: str) -> None:
        super().__init__(f"{method} {url} failed: {reason}")
        self.method = method
        self.url = url
        self.reason = reason


class ApiError(OceanusError):
    """The platform answered with a structured error."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: Optional[Mapping[str, Any]] = None,
        request_id: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = dict(details or {})
        self.request_id = request_id
        self.trace_id = trace_id

    @classmethod
    def from_payload(
        cls,
        status: int,
        payload: Any,
        *,
        request_id: Optional[str] = None,
        trace_id: Optional[str] = None,
    ) -> "ApiError":
        body = payload if isinstance(payload, Mapping) else {}
        error = body.get("error") if isinstance(body.get("error"), Mapping) else {}
        return cls(
            status=status,
            code=str(error.get("code") or f"HTTP_{status}"),
            message=str(error.get("message") or f"request failed with HTTP {status}"),
            retryable=bool(error.get("retryable", False)),
            details=error.get("details") if isinstance(error.get("details"), Mapping) else {},
            request_id=request_id or body.get("request_id"),
            trace_id=trace_id or body.get("trace_id"),
        )

    @property
    def is_auth_error(self) -> bool:
        return self.status == 401 or self.code in {"UNAUTHENTICATED", "CSRF_INVALID"}

    @property
    def is_not_found(self) -> bool:
        return self.status == 404 or self.code == "NOT_FOUND"

    def __str__(self) -> str:
        parts = [f"{self.code}: {self.message} (HTTP {self.status})"]
        if self.request_id:
            parts.append(f"request_id={self.request_id}")
        return " ".join(parts)


class QueryFailed(OceanusError):
    """A submitted query reached a terminal state that produced no rows."""

    def __init__(
        self,
        query_id: str,
        status: str,
        message: str,
        *,
        code: Optional[str] = None,
        details: Optional[Mapping[str, Any]] = None,
    ) -> None:
        super().__init__(f"query {query_id} ended as {status}: {message}")
        self.query_id = query_id
        self.status = status
        self.code = code
        self.message = message
        self.details = dict(details or {})


class WaitTimeout(OceanusError):
    """Polling a task exceeded the caller's deadline."""

    def __init__(self, task_id: str, timeout: float, status: str) -> None:
        super().__init__(f"task {task_id} still {status} after {timeout:.0f}s")
        self.task_id = task_id
        self.timeout = timeout
        self.status = status


class TableNotFound(OceanusError):
    """A table name did not resolve to exactly one catalog entry."""

    def __init__(self, name: str, candidates: Optional[list] = None, reason: str = "") -> None:
        message = reason or f"no catalog entry matches {name!r}"
        super().__init__(message)
        self.name = name
        self.candidates = list(candidates or [])
