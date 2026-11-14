"""SQL submission, polling and result paging (the 'query data' workflow)."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING, Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from .errors import ApiError, ConfigError, QueryFailed, WaitTimeout
from .models import QUERY_TERMINAL, Column, QueryHandle, QueryResult, Task
from .transport import new_idempotency_key

if TYPE_CHECKING:  # pragma: no cover
    from .client import OceanusClient

LIMIT_BOUNDS = {
    "max_rows": (1, 100_000),
    "max_bytes": (1_024, 100 * 1024 * 1024),
    "timeout_seconds": (1, 3_600),
}


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def clean_limits(limits: Optional[Mapping[str, Any]]) -> Dict[str, int]:
    cleaned: Dict[str, int] = {}
    for key, (lower, upper) in LIMIT_BOUNDS.items():
        if limits and limits.get(key) is not None:
            try:
                value = int(limits[key])
            except (TypeError, ValueError):
                raise ConfigError(f"limit {key} must be an integer")
            if not lower <= value <= upper:
                raise ConfigError(f"limit {key} must be between {lower} and {upper}")
            cleaned[key] = value
    return cleaned


class QueriesAPI:
    def __init__(self, client: "OceanusClient") -> None:
        self._client = client

    # -- submission ------------------------------------------------------
    def submit(
        self,
        sql: str,
        *,
        datasource: str,
        parameters: Optional[Mapping[str, Any]] = None,
        limits: Optional[Mapping[str, Any]] = None,
        purpose: str = "query",
        idempotency_key: Optional[str] = None,
    ) -> QueryHandle:
        if not str(sql).strip():
            raise ConfigError("sql must not be empty")
        if purpose not in {"query", "explain"}:
            raise ConfigError("purpose must be 'query' or 'explain'")
        datasource_id = (
            str(datasource)
            if _looks_like_uuid(str(datasource))
            else str(self._client.catalog.datasource(datasource)["id"])
        )
        body = {
            "datasource_id": datasource_id,
            "sql": str(sql),
            "parameters": dict(parameters or {}),
            "limits": clean_limits(limits),
            "purpose": purpose,
        }
        key = idempotency_key or new_idempotency_key("oceanus-query")
        payload = self._client.post("/queries", body, idempotency_key=key) or {}
        return QueryHandle(
            query_id=str(payload.get("query_id", "")),
            status=str(payload.get("status", "")),
            payload=payload,
        )

    def get(self, query_id: str) -> Task:
        payload = self._client.get(f"/queries/{query_id}") or {}
        return Task.from_query(payload)

    def list(
        self,
        *,
        status: Optional[str] = None,
        page_limit: int = 100,
        max_items: Optional[int] = None,
    ) -> List[Task]:
        params: Dict[str, Any] = {}
        if status:
            params["status"] = status
        rows = self._client.paginate(
            "/queries", params=params, limit=page_limit, max_items=max_items
        )
        return [Task.from_query(row) for row in rows]

    def cancel(self, query_id: str) -> Task:
        payload = self._client.post(f"/queries/{query_id}/cancel", None) or {}
        return Task.from_query(payload)

    # -- waiting ---------------------------------------------------------
    def wait(
        self,
        query_id: str,
        *,
        timeout: float = 120.0,
        poll_interval: float = 0.2,
    ) -> Task:
        deadline = time.monotonic() + max(0.0, float(timeout))
        interval = max(0.02, float(poll_interval))
        task = self.get(query_id)
        while not task.terminal:
            if time.monotonic() >= deadline:
                raise WaitTimeout(query_id, timeout, task.status)
            time.sleep(interval)
            task = self.get(query_id)
        return task

    # -- results ---------------------------------------------------------
    def _result_page(self, query_id: str, params: Mapping[str, Any]) -> Dict[str, Any]:
        try:
            return self._client.get(f"/queries/{query_id}/results", params) or {}
        except ApiError as exc:
            if exc.code in {"RESULT_EXPIRED", "RESULT_UNAVAILABLE"}:
                raise QueryFailed(
                    query_id,
                    "EXPIRED" if exc.code == "RESULT_EXPIRED" else "UNAVAILABLE",
                    exc.message,
                    code=exc.code,
                    details=exc.details,
                ) from exc
            raise

    def iter_pages(
        self,
        query_id: str,
        *,
        page_limit: int = 500,
    ) -> Iterator[Tuple[List[Column], List[Sequence[Any]], str]]:
        cursor: Optional[str] = None
        while True:
            params: Dict[str, Any] = {"limit": max(1, min(int(page_limit), 500))}
            if cursor:
                params["cursor"] = cursor
            payload = self._result_page(query_id, params)
            status = str(payload.get("status", ""))
            result = payload.get("result")
            if not isinstance(result, dict):
                warnings = payload.get("warnings") or []
                code = str(warnings[0]).split(":", 1)[0] if warnings else None
                if status in QUERY_TERMINAL:
                    raise QueryFailed(
                        query_id,
                        status,
                        "; ".join(str(item) for item in warnings) or "the query produced no result",
                        code=code,
                    )
                raise QueryFailed(query_id, status, "the query has not finished yet")
            columns = [Column.from_payload(item) for item in result.get("columns", []) or []]
            rows = list(result.get("rows", []) or [])
            yield columns, rows, str(result.get("next_cursor") or "")
            cursor = result.get("next_cursor")
            if not cursor:
                return

    def results(
        self,
        query_id: str,
        *,
        page_limit: int = 500,
        max_rows: Optional[int] = None,
    ) -> QueryResult:
        rows: List[Sequence[Any]] = []
        columns: List[Column] = []
        warnings: List[str] = []
        pages = 0
        truncated = False
        row_count = 0
        expires_at = None
        trace_id = None

        cursor: Optional[str] = None
        while True:
            params: Dict[str, Any] = {"limit": max(1, min(int(page_limit), 500))}
            if cursor:
                params["cursor"] = cursor
            payload = self._result_page(query_id, params)
            status = str(payload.get("status", ""))
            trace_id = payload.get("trace_id") or trace_id
            for warning in payload.get("warnings") or []:
                if str(warning) not in warnings:
                    warnings.append(str(warning))
            result = payload.get("result")
            if not isinstance(result, dict):
                code = str(warnings[0]).split(":", 1)[0] if warnings else None
                if status in QUERY_TERMINAL:
                    raise QueryFailed(
                        query_id,
                        status,
                        "; ".join(warnings) or "the query produced no result",
                        code=code,
                    )
                raise QueryFailed(query_id, status, "the query has not finished yet")

            columns = [Column.from_payload(item) for item in result.get("columns", []) or []]
            page_rows = list(result.get("rows", []) or [])
            rows.extend(page_rows)
            pages += 1
            truncated = bool(result.get("truncated", False))
            row_count = int(result.get("row_count", len(rows)) or len(rows))
            raw_expires = result.get("expires_at")
            if raw_expires:
                from .timeutil import parse_when

                expires_at = parse_when(str(raw_expires))

            if max_rows is not None and len(rows) >= int(max_rows):
                capped = int(max_rows)
                has_more = bool(result.get("next_cursor")) or len(rows) > capped
                rows = rows[:capped]
                if has_more:
                    warnings.append(f"CLIENT_ROW_CAP: stopped after {capped} rows")
                break
            cursor = result.get("next_cursor")
            if not cursor:
                break

        return QueryResult(
            query_id=query_id,
            status=status,
            columns=columns,
            rows=rows,
            row_count=row_count,
            truncated=truncated,
            warnings=warnings,
            trace_id=trace_id,
            expires_at=expires_at,
            pages=pages,
        )

    # -- convenience -----------------------------------------------------
    def run(
        self,
        sql: str,
        *,
        datasource: str,
        parameters: Optional[Mapping[str, Any]] = None,
        limits: Optional[Mapping[str, Any]] = None,
        purpose: str = "query",
        timeout: float = 120.0,
        poll_interval: float = 0.2,
        page_limit: int = 500,
        max_rows: Optional[int] = None,
    ) -> QueryResult:
        handle = self.submit(
            sql,
            datasource=datasource,
            parameters=parameters,
            limits=limits,
            purpose=purpose,
        )
        task = self.wait(handle.query_id, timeout=timeout, poll_interval=poll_interval)
        if task.status != "SUCCEEDED":
            error = task.error or {}
            raise QueryFailed(
                handle.query_id,
                task.status,
                str(error.get("message") or "the query did not succeed"),
                code=str(error.get("code")) if error.get("code") else None,
                details=error.get("details") if isinstance(error.get("details"), dict) else {},
            )
        effective_max = max_rows
        if limits and limits.get("max_rows") and max_rows is None:
            effective_max = int(limits["max_rows"])
        return self.results(handle.query_id, page_limit=page_limit, max_rows=effective_max)
