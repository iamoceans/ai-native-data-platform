"""HTTP transport for the Oceanus API.

Design notes:

* Standard library only. The package has no third-party dependency, so it can run
  next to any Python 3.9+ interpreter that can reach the API.
* Authentication is the platform's own session cookie plus the X-CSRF-Token
  double-submit header; both are carried here so every domain object shares one
  connection state.
* A retry only happens for methods whose repeated execution is safe: GET, or any
  request carrying an Idempotency-Key (the platform de-duplicates those).
"""

from __future__ import annotations

import http.client
import http.cookiejar
import json
import socket
import ssl
import time
import uuid
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib import error, parse
from urllib import request as urllib_request

from .errors import ApiError, ConfigError, TransportError

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
DEFAULT_USER_AGENT = "oceanus-client/0.1.0"


def split_base_url(base_url: str, api_prefix: str = "/api/v1") -> Tuple[str, str]:
    """Accept 'http://host:port' as well as a full '.../api/v1' URL."""

    value = (base_url or "").strip().rstrip("/")
    if not value:
        raise ConfigError("a base URL is required, e.g. http://127.0.0.1:8000")
    parts = parse.urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(f"base URL must be http(s)://host[:port], got {base_url!r}")
    if api_prefix and parts.path.endswith(api_prefix):
        value = value[: -len(api_prefix)].rstrip("/")
    elif parts.path not in {"", "/"}:
        raise ConfigError(
            f"base URL must be scheme://host[:port] or end with {api_prefix}, got {base_url!r}"
        )
    return value, api_prefix


class Response:
    def __init__(self, status: int, headers: Mapping[str, str], payload: Any, raw: bytes) -> None:
        self.status = status
        self.headers = {key.lower(): value for key, value in headers.items()}
        self.payload = payload
        self.raw = raw

    @property
    def request_id(self) -> Optional[str]:
        return self.headers.get("x-request-id")

    @property
    def trace_id(self) -> Optional[str]:
        return self.headers.get("x-trace-id") or self.headers.get("x-dsh-trace-id")


class Transport:
    def __init__(
        self,
        base_url: str,
        *,
        api_prefix: str = "/api/v1",
        timeout: float = 30.0,
        max_attempts: int = 3,
        retry_backoff: float = 0.25,
        verify_tls: bool = True,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.base_url, self.api_prefix = split_base_url(base_url, api_prefix)
        self.timeout = float(timeout)
        self.max_attempts = max(1, int(max_attempts))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self.user_agent = user_agent
        self.csrf_token: Optional[str] = None
        self.cookies = http.cookiejar.CookieJar()
        handlers = [urllib_request.HTTPCookieProcessor(self.cookies)]
        if not verify_tls:
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            handlers.append(urllib_request.HTTPSHandler(context=context))
        self._opener = urllib_request.build_opener(*handlers)

    # -- cookies ---------------------------------------------------------
    def set_session_token(self, value: str, *, cookie_name: str = "ainative_session") -> None:
        host = parse.urlsplit(self.base_url).hostname or "127.0.0.1"
        cookie = http.cookiejar.Cookie(
            version=0,
            name=cookie_name,
            value=value,
            port=None,
            port_specified=False,
            domain=host,
            domain_specified=False,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=False,
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={"HttpOnly": None},
            rfc2109=False,
        )
        self.cookies.set_cookie(cookie)

    def cookie_value(self, name: str) -> Optional[str]:
        for cookie in self.cookies:
            if cookie.name == name:
                return cookie.value
        return None

    # -- requests --------------------------------------------------------
    def absolute_url(self, path: str, params: Optional[Mapping[str, Any]] = None) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            base = path
        else:
            suffix = path if path.startswith("/") else "/" + path
            base = f"{self.base_url}{self.api_prefix}{suffix}"
        if params:
            cleaned = {key: value for key, value in params.items() if value is not None}
            if cleaned:
                separator = "&" if parse.urlsplit(base).query else "?"
                base = f"{base}{separator}{parse.urlencode(cleaned, doseq=True)}"
        return base

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        body: Optional[Mapping[str, Any]] = None,
        headers: Optional[Mapping[str, str]] = None,
        idempotency_key: Optional[str] = None,
        require_csrf: bool = True,
        attempts: Optional[int] = None,
    ) -> Response:
        method = method.upper()
        url = self.absolute_url(path, params)
        data = None
        request_headers: Dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if method in UNSAFE_METHODS and require_csrf:
            if not self.csrf_token:
                raise ConfigError(
                    "this write needs a CSRF token; call login() or pass --csrf-token"
                )
            request_headers["X-CSRF-Token"] = self.csrf_token
        if idempotency_key:
            request_headers["Idempotency-Key"] = idempotency_key
        if headers:
            request_headers.update({key: value for key, value in headers.items() if value})

        total_attempts = max(1, int(attempts or self.max_attempts))
        can_retry = method == "GET" or bool(idempotency_key)
        last_error: Optional[Exception] = None

        for attempt in range(1, total_attempts + 1):
            request = urllib_request.Request(
                url, data=data, headers=request_headers, method=method
            )
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    raw = response.read()
                    response_headers = dict(response.headers.items())
                    status = int(response.status)
            except error.HTTPError as exc:
                raw = exc.read()
                response_headers = dict(exc.headers.items()) if exc.headers else {}
                status = int(exc.code)
            except (
                error.URLError,
                socket.timeout,
                TimeoutError,
                ConnectionError,
                http.client.HTTPException,
            ) as exc:
                last_error = exc
                if can_retry and attempt < total_attempts:
                    self._sleep(attempt, None)
                    continue
                raise TransportError(method, url, str(getattr(exc, "reason", exc))) from exc

            payload = self._decode(raw, response_headers)
            result = Response(status, response_headers, payload, raw)

            if 200 <= status < 300:
                return result

            if can_retry and status in RETRYABLE_STATUS and attempt < total_attempts:
                self._sleep(attempt, response_headers.get("retry-after"))
                continue

            raise ApiError.from_payload(
                status,
                payload,
                request_id=result.request_id,
                trace_id=result.trace_id,
            )

        raise TransportError(method, url, str(last_error) if last_error else "no response")

    def _sleep(self, attempt: int, retry_after: Optional[str]) -> None:
        delay = self.retry_backoff * (2 ** (attempt - 1))
        if retry_after:
            try:
                delay = max(delay, min(float(retry_after), 30.0))
            except (TypeError, ValueError):
                pass
        if delay > 0:
            time.sleep(delay)

    @staticmethod
    def _decode(raw: bytes, headers: Mapping[str, str]) -> Any:
        if not raw:
            return None
        content_type = ""
        for key, value in headers.items():
            if key.lower() == "content-type":
                content_type = str(value).lower()
                break
        if "json" in content_type or raw[:1] in {b"{", b"["}:
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None
        return None


def new_idempotency_key(prefix: str = "oceanus-client") -> str:
    return f"{prefix}-{uuid.uuid4()}"
