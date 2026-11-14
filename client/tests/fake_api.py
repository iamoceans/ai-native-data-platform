"""A dependency-free stub of the Oceanus HTTP API used by the client tests.

It implements only the endpoints the client touches, but it does so over a real
socket with real cookies, a real CSRF header check and the platform's error
envelope - so the tests exercise the transport, not a mock of it.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

CSRF_TOKEN = "csrf-test-token"
SESSION_TOKEN = "session-test-token"
PASSWORD = "pw"

DS_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DS_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
DS_C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
DS_D = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


def _error(status: int, code: str, message: str, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "retryable": False,
            "details": details or {},
        },
        "request_id": "req-" + uuid.uuid4().hex[:8],
        "trace_id": "trace-" + uuid.uuid4().hex[:8],
    }


CONTEXT_KEYS = {
    "metric_key",
    "baseline_start",
    "baseline_end",
    "current_start",
    "current_end",
    "dimensions",
    "filters",
    "data_complete",
    "completeness",
}
TERMINAL_ANALYSIS = {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"}


def _context_error(context: Any) -> Optional[str]:
    if not isinstance(context, dict):
        return "context must be an object"
    unknown = sorted(set(context) - CONTEXT_KEYS)
    if unknown:
        return f"unknown context field(s): {', '.join(unknown)}"
    for key in ("metric_key", "baseline_start", "baseline_end", "current_start", "current_end"):
        if not context.get(key):
            return f"{key} is required"
    if str(context["current_start"]) >= str(context["current_end"]):
        return "current period must be a non-empty half-open range"
    if str(context["baseline_start"]) >= str(context["baseline_end"]):
        return "baseline period must be a non-empty half-open range"
    if len(context.get("dimensions") or []) > 3:
        return "at most 3 dimensions"
    return None


class FakeOceanus:
    def __init__(self) -> None:
        now = _now()
        self.now = now
        self.datasources = [
            {
                "id": "11111111-1111-1111-1111-111111111111",
                "name": "pg_demo",
                "kind": "postgres",
                "enabled": True,
                "health_status": "healthy",
                "capabilities": {"dialect": "postgres", "explain": True},
                "created_by": "user-1",
                "created_at": _iso(now),
                "version": 1,
            },
            {
                "id": "22222222-2222-2222-2222-222222222222",
                "name": "mysql_demo",
                "kind": "mysql",
                "enabled": True,
                "health_status": "degraded",
                "capabilities": {"dialect": "mysql", "explain": True},
                "created_by": "user-1",
                "created_at": _iso(now),
                "version": 1,
            },
        ]
        self.datasets = [
            self._dataset(DS_A, "11111111-1111-1111-1111-111111111111", "public", "ads_revenue_daily", "table"),
            self._dataset(DS_B, "11111111-1111-1111-1111-111111111111", "public", "fact_orders", "table"),
            self._dataset(DS_C, "22222222-2222-2222-2222-222222222222", "analytics", "dim_user", "view"),
            self._dataset(DS_D, "11111111-1111-1111-1111-111111111111", "public", "dim_user", "table"),
        ]
        self.analyses: Dict[str, Dict[str, Any]] = {
            "a-open": self._analysis("a-open", "EXECUTING", now - timedelta(minutes=6), session_id="s-2"),
            "a-queued": self._analysis("a-queued", "CREATED", now - timedelta(minutes=2), session_id="s-2"),
            "a-wait": self._analysis("a-wait", "WAITING_INPUT", now - timedelta(minutes=3), session_id="s-2"),
            "a-done": self._analysis("a-done", "COMPLETED", now - timedelta(hours=1), session_id="s-1"),
            "a-old": self._analysis("a-old", "FAILED", now - timedelta(days=3), session_id="s-3"),
        }
        self.queries: Dict[str, Dict[str, Any]] = {
            "q-done": self._query(
                "q-done",
                "SUCCEEDED",
                now - timedelta(hours=4),
                sql="select 1 as ok",
                started_at=now - timedelta(hours=4),
                finished_at=now - timedelta(hours=4) + timedelta(seconds=3),
            ),
            "q-live": self._query(
                "q-live",
                "RUNNING",
                now - timedelta(minutes=1),
                sql="select pg_sleep(10)",
                started_at=now - timedelta(seconds=50),
            ),
        }
        self.query_seq = 0
        self.analysis_seq = 0
        self.requests: List[Dict[str, Any]] = []
        self.idempotency: Dict[str, str] = {}
        self._lock = threading.Lock()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.server.api = self  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    # -- lifecycle -------------------------------------------------------
    def start(self) -> "FakeOceanus":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def base_url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    # -- fixtures --------------------------------------------------------
    def _dataset(self, dataset_id: str, datasource_id: str, schema: str, name: str, object_type: str) -> Dict[str, Any]:
        return {
            "id": dataset_id,
            "datasource_id": datasource_id,
            "catalog": "demo",
            "schema_name": schema,
            "object_name": name,
            "object_type": object_type,
            "datahub_urn": f"urn:li:dataset:(demo.{name},PROD)",
            "sync_status": "synced",
            "schema_hash": "sha256:abc",
            "active": True,
            "last_synced_at": _iso(self.now),
            "domain": "growth" if name.startswith("ads_") else None,
        }

    def _analysis(
        self,
        analysis_id: str,
        status: str,
        created_at: datetime,
        *,
        session_id: str = "s-1",
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        return {
            "id": analysis_id,
            "session_id": session_id,
            "parent_id": None,
            "status": status,
            "question": "why did revenue drop",
            "context": context
            or {
                "metric_key": "revenue_daily_total",
                "baseline_start": "2026-10-01",
                "baseline_end": "2026-10-08",
                "current_start": "2026-11-01",
                "current_end": "2026-11-08",
                "dimensions": ["channel"],
                "filters": {},
                "data_complete": True,
            },
            "plan": {},
            "budget": {},
            "state": {},
            "checkpoint_version": 0,
            "policy_revision": 1,
            "final_report": {"summary": "ok"} if status == "COMPLETED" else None,
            "steps": [],
            "created_at": _iso(created_at),
            "finished_at": _iso(created_at + timedelta(minutes=2)) if status in {"COMPLETED", "FAILED"} else None,
        }

    def _query(
        self,
        query_id: str,
        status: str,
        created_at: datetime,
        *,
        sql: str = "select 1",
        started_at: Optional[datetime] = None,
        finished_at: Optional[datetime] = None,
        datasource_id: str = "11111111-1111-1111-1111-111111111111",
        parameters: Optional[Dict[str, Any]] = None,
        auto: bool = False,
    ) -> Dict[str, Any]:
        return {
            "id": query_id,
            "datasource_id": datasource_id,
            "analysis_id": None,
            "status": status,
            "purpose": "query",
            "sql": sql,
            "validated_sql": sql,
            "parameters": parameters or {},
            "sql_hash": "sha256:abc",
            "limits": {"max_rows": 1000},
            "policy_revision": 1,
            "attempt": 1,
            "error": None,
            "result": None,
            "created_at": _iso(created_at),
            "started_at": _iso(started_at) if started_at else None,
            "finished_at": _iso(finished_at) if finished_at else None,
            "cancel_requested_at": None,
            "_polls": 0,
            "_auto": auto,
        }

    # -- routing ---------------------------------------------------------
    def _handler(self):
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                api._dispatch(self, "GET")

            def do_POST(self) -> None:
                api._dispatch(self, "POST")

            def do_PATCH(self) -> None:
                api._dispatch(self, "PATCH")

        return Handler

    def _dispatch(self, handler: BaseHTTPRequestHandler, method: str) -> None:
        parsed = urlparse(handler.path)
        path = parsed.path
        if path.startswith("/api/v1"):
            path = path[len("/api/v1") :]
        if not path.startswith("/"):
            path = "/" + path
        query = parse_qs(parsed.query)
        length = int(handler.headers.get("Content-Length") or 0)
        raw = handler.rfile.read(length) if length else b""
        body = json.loads(raw.decode("utf-8")) if raw else None
        headers = {key.lower(): value for key, value in handler.headers.items()}
        flat_query = {key: values[0] for key, values in query.items() if values}
        with self._lock:
            self.requests.append(
                {
                    "method": method,
                    "path": path,
                    "query": flat_query,
                    "headers": headers,
                    "body": body,
                }
            )
            status, payload, extra_headers = self._route(method, path, query, body, headers)
        self._send(handler, status, payload, extra_headers)

    def _send(
        self,
        handler: BaseHTTPRequestHandler,
        status: int,
        payload: Any,
        headers: Optional[List[Tuple[str, str]]] = None,
    ) -> None:
        data = b"" if payload is None else json.dumps(payload).encode("utf-8")
        handler.send_response(status)
        if payload is not None:
            handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("X-Request-Id", "req-" + uuid.uuid4().hex[:8])
        for key, value in headers or []:
            handler.send_header(key, value)
        handler.end_headers()
        if data:
            handler.wfile.write(data)

    def _authenticated(self, headers: Dict[str, str]) -> bool:
        return f"{'ainative_session'}={SESSION_TOKEN}" in (headers.get("cookie") or "")

    def _csrf_ok(self, headers: Dict[str, str]) -> bool:
        return headers.get("x-csrf-token") == CSRF_TOKEN

    def _session_busy(self, session_id: str) -> Optional[str]:
        for record in self.analyses.values():
            if record["session_id"] == session_id and record["status"] not in TERMINAL_ANALYSIS:
                return str(record["status"])
        return None

    def _profile(self) -> Dict[str, Any]:
        return {
            "id": "user-1",
            "username": "admin",
            "roles": ["admin", "analyst"],
            "capabilities": ["admin.manage", "analysis.create", "query.submit"],
            "display_name": "Admin",
            "analysis_defaults": {},
            "locale": "zh-CN",
            "timezone": "Asia/Shanghai",
            "settings_version": 1,
        }

    def _route(
        self,
        method: str,
        path: str,
        query: Dict[str, List[str]],
        body: Optional[Dict[str, Any]],
        headers: Dict[str, str],
    ) -> Tuple[int, Any, Optional[List[Tuple[str, str]]]]:
        if path == "/auth/login" and method == "POST":
            if not body or body.get("username") != "admin" or body.get("password") != PASSWORD:
                return 401, _error(401, "UNAUTHENTICATED", "invalid username or password"), None
            cookies = [
                ("Set-Cookie", f"ainative_session={SESSION_TOKEN}; Path=/; HttpOnly; SameSite=Lax"),
                ("Set-Cookie", f"ainative_csrf={CSRF_TOKEN}; Path=/; SameSite=Lax"),
            ]
            return 200, {"profile": self._profile(), "csrf_token": CSRF_TOKEN}, cookies

        if path == "/health/ready" and method == "GET":
            return (
                200,
                {
                    "status": "ok",
                    "checks": {"control_db": "ok", "queries_running": "1", "queries_queued": "2"},
                },
                None,
            )

        if not self._authenticated(headers):
            return 401, _error(401, "UNAUTHENTICATED", "authentication required"), None

        if method in {"POST", "PATCH", "PUT", "DELETE"} and not self._csrf_ok(headers):
            return 403, _error(403, "CSRF_INVALID", "invalid or missing CSRF token"), None

        if path == "/auth/me" and method == "GET":
            return 200, self._profile(), None
        if path == "/auth/logout" and method == "POST":
            return 204, None, None

        if path == "/datasources" and method == "GET":
            return 200, {"items": self.datasources, "next_cursor": None}, None

        if path == "/datasets/facets" and method == "GET":
            return 200, {"datasources": [], "schemas": [], "domains": [], "undeclared_domain": 0}, None

        if path == "/datasets" and method == "GET":
            items = self.datasets
            text = (query.get("q") or [""])[0].lower()
            schema = (query.get("schema") or [""])[0]
            datasource = (query.get("datasource_id") or [""])[0]
            if text == "loop":
                return 200, {"items": items[:1], "next_cursor": "0", "total": len(items)}, None
            if text:
                items = [item for item in items if text in item["object_name"].lower()]
            if schema:
                items = [item for item in items if item["schema_name"] == schema]
            if datasource:
                items = [item for item in items if item["datasource_id"] == datasource]
            items = sorted(items, key=lambda item: item["object_name"])
            limit = int((query.get("limit") or ["100"])[0])
            offset = int((query.get("cursor") or ["0"])[0])
            page = items[offset : offset + 2]  # force multi-page behaviour
            next_cursor = str(offset + len(page)) if offset + len(page) < len(items) else None
            return 200, {"items": page, "next_cursor": next_cursor, "total": len(items)}, None

        if path.startswith("/datasets/") and method == "GET":
            parts = path.strip("/").split("/")
            dataset_id = parts[1]
            try:
                uuid.UUID(dataset_id)
            except ValueError:
                return 422, _error(422, "VALIDATION_ERROR", "request validation failed"), None
            found = next((item for item in self.datasets if item["id"] == dataset_id), None)
            if found is None:
                return 404, _error(404, "NOT_FOUND", "dataset not found or not visible"), None
            if len(parts) == 2:
                return 200, {**found, "columns": [], "grain": [], "lineage_status": "available"}, None
            if parts[2] == "schema":
                return 200, {
                    "dataset_id": dataset_id,
                    "schema_hash": "sha256:abc",
                    "columns": [
                        {"id": "c0", "name": "day", "type": "date", "nullable": False},
                        {"id": "c1", "name": "amount", "type": "numeric", "nullable": True},
                    ],
                    "fetched_at": _iso(self.now),
                    "expires_at": _iso(self.now + timedelta(hours=1)),
                    "source": "snapshot",
                }, None
            if parts[2] == "lineage":
                if dataset_id != DS_A:
                    return 200, {
                        "dataset_id": dataset_id,
                        "direction": "upstream",
                        "depth": 1,
                        "status": "no_upstream",
                        "message": "no lineage captured in DataHub for this asset",
                        "nodes": [],
                        "edges": [],
                        "filtered_nodes": 0,
                        "labels": [],
                        "analysis_evidence": [],
                    }, None
                return 200, {
                    "dataset_id": DS_A,
                    "direction": (query.get("direction") or ["upstream"])[0],
                    "depth": int((query.get("depth") or ["1"])[0]),
                    "status": "available",
                    "nodes": [
                        {
                            "urn": "urn:li:dataset:(demo.ads_revenue_daily,PROD)",
                            "dataset_id": DS_A,
                            "name": "ads_revenue_daily",
                            "namespace": "public",
                            "platform": "postgres",
                            "degree": 1,
                            "label": "extracted",
                            "mapped": True,
                        },
                        {
                            "urn": "urn:li:dataset:(demo.fact_orders,PROD)",
                            "dataset_id": DS_B,
                            "name": "fact_orders",
                            "namespace": "public",
                            "platform": "postgres",
                            "degree": 1,
                            "label": "declared_by_demo_pipeline",
                            "mapped": True,
                        },
                    ],
                    "edges": [
                        {
                            "source": "urn:li:dataset:(demo.fact_orders,PROD)",
                            "target": "urn:li:dataset:(demo.ads_revenue_daily,PROD)",
                            "degree": 1,
                            "label": "declared_by_demo_pipeline",
                        }
                    ],
                    "filtered_nodes": 0,
                    "labels": ["declared_by_demo_pipeline", "extracted"],
                    "analysis_evidence": [],
                }, None
            return 404, _error(404, "NOT_FOUND", "unknown dataset sub-resource"), None

        if path == "/queries" and method == "POST":
            key = headers.get("idempotency-key")
            if not key:
                return 400, _error(400, "VALIDATION_ERROR", "Idempotency-Key required"), None
            if key in self.idempotency:
                return 202, {"query_id": self.idempotency[key], "status": "QUEUED"}, [
                    ("Idempotency-Replayed", "true")
                ]
            sql = str((body or {}).get("sql") or "")
            if not sql.strip():
                return 422, _error(422, "VALIDATION_ERROR", "sql is empty"), None
            self.query_seq += 1
            query_id = f"q-new-{self.query_seq}"
            job = self._query(
                query_id,
                "QUEUED",
                _now(),
                sql=sql,
                parameters=(body or {}).get("parameters") or {},
                datasource_id=str((body or {}).get("datasource_id")),
                auto=True,
            )
            if "fail" in sql.lower():
                job["_fail"] = True
            if "hang" in sql.lower():
                job["_hang"] = True
            if "expire" in sql.lower():
                job["_expire"] = True
            self.queries[query_id] = job
            self.idempotency[key] = query_id
            return 202, {"query_id": query_id, "status": "QUEUED"}, None

        if path == "/queries" and method == "GET":
            items = sorted(self.queries.values(), key=lambda item: item["created_at"], reverse=True)
            status = (query.get("status") or [None])[0]
            if status:
                items = [item for item in items if item["status"] == status]
            limit = int((query.get("limit") or ["20"])[0])
            offset = int((query.get("cursor") or ["0"])[0])
            page = items[offset : offset + limit]
            next_cursor = str(offset + len(page)) if offset + len(page) < len(items) else None
            return 200, {"items": [self._public_query(item) for item in page], "next_cursor": next_cursor}, None

        if path.startswith("/queries/") and method == "GET":
            parts = path.strip("/").split("/")
            query_id = parts[1]
            job = self.queries.get(query_id)
            if job is None:
                return 404, _error(404, "NOT_FOUND", "query not found"), None
            if len(parts) == 2:
                polls = int(job.get("_polls", 0)) + 1
                job["_polls"] = polls
                if not job.get("_auto"):
                    return 200, self._public_query(job), None
                if job["status"] == "QUEUED" and not job.get("_hang"):
                    job["status"] = "RUNNING"
                    job["started_at"] = job["started_at"] or _iso(_now())
                elif job["status"] == "RUNNING" and not job.get("_hang"):
                    job["status"] = "FAILED" if job.get("_fail") else "SUCCEEDED"
                    if job["status"] == "FAILED":
                        job["error"] = {
                            "code": "DATABASE_ERROR",
                            "message": "relation does not exist",
                            "retryable": False,
                            "details": {},
                        }
                    else:
                        job["result"] = {
                            "id": f"res-{query_id}",
                            "row_count": 3,
                            "byte_count": 120,
                            "truncated": False,
                            "content_hash": "sha256:def",
                            "created_at": _iso(_now()),
                            "expires_at": _iso(_now() + timedelta(days=7)),
                        }
                    job["finished_at"] = _iso(_now())
                return 200, self._public_query(job), None
            if parts[2] == "results":
                if job.get("_expire"):
                    return 410, _error(410, "RESULT_EXPIRED", "result has expired"), None
                if job["status"] != "SUCCEEDED":
                    return 200, {
                        "query_id": query_id,
                        "status": job["status"],
                        "result": None,
                        "warnings": [],
                        "trace_id": "trace-1",
                    }, None
                rows = [[1, "alpha", 10.5], [2, "beta", 12], [3, "gamma", None]]
                limit = int((query.get("limit") or ["100"])[0])
                offset = int((query.get("cursor") or ["0"])[0])
                page = rows[offset : offset + limit]
                next_cursor = str(offset + len(page)) if offset + len(page) < len(rows) else None
                return 200, {
                    "query_id": query_id,
                    "status": "SUCCEEDED",
                    "result": {
                        "id": f"res-{query_id}",
                        "row_count": len(rows),
                        "truncated": False,
                        "columns": [
                            {"id": "c0", "name": "id", "type": "integer", "nullable": False},
                            {"id": "c1", "name": "name", "type": "text", "nullable": False},
                            {"id": "c2", "name": "amount", "type": "numeric", "nullable": True},
                        ],
                        "rows": page,
                        "next_cursor": next_cursor,
                        "expires_at": _iso(_now() + timedelta(days=7)),
                    },
                    "warnings": [],
                    "trace_id": "trace-1",
                }, None
            return 404, _error(404, "NOT_FOUND", "unknown query sub-resource"), None

        if path.startswith("/queries/") and path.endswith("/cancel") and method == "POST":
            query_id = path.strip("/").split("/")[1]
            job = self.queries.get(query_id)
            if job is None:
                return 404, _error(404, "NOT_FOUND", "query not found"), None
            if job["status"] in {"SUCCEEDED", "FAILED", "CANCELLED"}:
                return 200, self._public_query(job), None
            job["status"] = "CANCELLED"
            job["finished_at"] = _iso(_now())
            return 200, self._public_query(job), None

        if path == "/analyses" and method == "GET":
            items = sorted(self.analyses.values(), key=lambda item: item["created_at"], reverse=True)
            status = (query.get("status") or [None])[0]
            if status:
                items = [item for item in items if item["status"] == status]
            limit = int((query.get("limit") or ["20"])[0])
            offset = int((query.get("cursor") or ["0"])[0])
            page = items[offset : offset + limit]
            next_cursor = str(offset + len(page)) if offset + len(page) < len(items) else None
            return 200, {"items": page, "next_cursor": next_cursor}, None

        if path == "/analyses" and method == "POST":
            payload = body or {}
            context = payload.get("context") or {}
            problem = _context_error(context)
            if problem:
                return 422, _error(422, "VALIDATION_ERROR", problem), None
            session_id = str(payload.get("session_id") or "")
            if not session_id:
                return 422, _error(422, "VALIDATION_ERROR", "session_id is required"), None
            busy = self._session_busy(session_id)
            if busy:
                return 409, _error(
                    409, "CONFLICT", "session already has an active analysis", {"status": busy}
                ), None
            self.analysis_seq += 1
            analysis_id = f"a-new-{self.analysis_seq}"
            record = self._analysis(analysis_id, "CREATED", _now(), session_id=session_id, context=context)
            record["question"] = payload.get("question") or record["question"]
            record["parent_id"] = payload.get("parent_id")
            self.analyses[analysis_id] = record
            return 202, {"analysis_id": analysis_id, "status": "CREATED"}, None

        if path.startswith("/analyses/") and method == "GET":
            analysis_id = path.strip("/").split("/")[1]
            record = self.analyses.get(analysis_id)
            if record is None:
                return 404, _error(404, "NOT_FOUND", "analysis not found"), None
            return 200, record, None

        if path.startswith("/analyses/") and path.endswith("/rerun") and method == "POST":
            analysis_id = path.strip("/").split("/")[1]
            if not headers.get("idempotency-key"):
                return 400, _error(400, "VALIDATION_ERROR", "Idempotency-Key header required"), None
            record = self.analyses.get(analysis_id)
            if record is None:
                return 404, _error(404, "NOT_FOUND", "analysis not found"), None
            if record["status"] not in TERMINAL_ANALYSIS:
                return 409, _error(409, "CONFLICT", "only settled analyses may be rerun"), None
            busy = self._session_busy(record["session_id"])
            if busy:
                return 409, _error(
                    409, "CONFLICT", "session already has an active analysis", {"status": busy}
                ), None
            self.analysis_seq += 1
            new_id = f"a-rerun-{self.analysis_seq}"
            clone = self._analysis(new_id, "CREATED", _now(), context=record["context"])
            clone["parent_id"] = analysis_id
            clone["question"] = record["question"]
            self.analyses[new_id] = clone
            return 202, {"analysis_id": new_id, "status": "CREATED"}, None

        if path.startswith("/analyses/") and path.endswith("/cancel") and method == "POST":
            analysis_id = path.strip("/").split("/")[1]
            record = self.analyses.get(analysis_id)
            if record is None:
                return 404, _error(404, "NOT_FOUND", "analysis not found"), None
            if record["status"] in {"COMPLETED", "FAILED", "CANCELLED"}:
                return 200, record, None
            record["status"] = "CANCELLED"
            record["finished_at"] = _iso(_now())
            return 200, record, None

        return 404, _error(404, "NOT_FOUND", f"no route for {method} {path}"), None

    def _public_query(self, job: Dict[str, Any]) -> Dict[str, Any]:
        return {key: value for key, value in job.items() if not key.startswith("_")}
