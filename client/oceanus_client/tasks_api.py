"""Job scheduling, rerun, cancellation and time-window mutation.

Terminology: on Oceanus a 'task' is one query job ('kind=query') or one analysis
task ('kind=analysis'). Both are queued in the same task_queue table; the API has
no cron-style scheduler, so 'scheduling status' means the live queue state of the
tasks the caller can see, plus the global counters from /health/ready.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple, Union

from .errors import ApiError, ConfigError, OceanusError, TransportError, WaitTimeout
from .models import (
    ANALYSIS_TERMINAL,
    QUERY_TERMINAL,
    ModifyItem,
    ModifyReport,
    QueueSlot,
    ScanResult,
    SchedulingSnapshot,
    Task,
)
from .timeutil import age_seconds, parse_when, utcnow
from .transport import new_idempotency_key

if TYPE_CHECKING:  # pragma: no cover
    from .client import OceanusClient

TaskRef = Union[str, Task]

_QUEUED_STATUSES = {"query": {"QUEUED"}, "analysis": {"CREATED"}}

# AnalysisContext is a StrictModel(extra='forbid'): a context copied from an older
# row must be filtered before it is posted back as a new analysis.
_CONTEXT_FIELDS = (
    "metric_key",
    "baseline_start",
    "baseline_end",
    "current_start",
    "current_end",
    "dimensions",
    "filters",
    "data_complete",
    "completeness",
)


def _is_queued(task: Task) -> bool:
    return task.status in _QUEUED_STATUSES.get(task.kind, set())


def _date_str(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return parse_when(str(value)).date().isoformat()


class TasksAPI:
    def __init__(self, client: "OceanusClient") -> None:
        self._client = client

    # -- listing / reading ----------------------------------------------
    def list(
        self,
        kind: str = "all",
        *,
        status: Optional[str] = None,
        since: Optional[Any] = None,
        until: Optional[Any] = None,
        limit: Optional[int] = None,
        scan: int = 1000,
    ) -> List[Task]:
        return self.scan_detail(
            kind=kind, status=status, since=since, until=until, limit=limit, scan=scan
        ).tasks

    def scan(
        self,
        kind: str = "all",
        *,
        status: Optional[str] = None,
        since: Optional[Any] = None,
        until: Optional[Any] = None,
        limit: Optional[int] = None,
        scan: int = 1000,
    ) -> Tuple[List[Task], int, bool]:
        """Backward-compatible view of scan_detail(): (tasks, scanned, truncated)."""

        result = self.scan_detail(
            kind=kind, status=status, since=since, until=until, limit=limit, scan=scan
        )
        return result.tasks, result.scanned, result.truncated

    def scan_detail(
        self,
        kind: str = "all",
        *,
        status: Optional[str] = None,
        since: Optional[Any] = None,
        until: Optional[Any] = None,
        limit: Optional[int] = None,
        scan: int = 1000,
    ) -> ScanResult:
        if kind not in {"query", "analysis", "all"}:
            raise ConfigError("kind must be 'query', 'analysis' or 'all'")
        if limit is not None and int(limit) < 1:
            raise ConfigError("limit must be at least 1")
        since_at = parse_when(since) if since is not None else None
        until_at = parse_when(until, end_of_day=True) if until is not None else None
        if since_at and until_at and since_at > until_at:
            raise ConfigError("since must not be after until")
        budget = max(1, int(scan))
        limit_value = int(limit) if limit is not None else None
        kinds = ["query", "analysis"] if kind == "all" else [kind]
        collected: List[Task] = []
        scanned = 0
        truncated = False
        for current in kinds:
            path = "/queries" if current == "query" else "/analyses"
            cursor: Optional[str] = None
            kind_scanned = 0
            kind_start = len(collected)
            while True:
                page_size = min(100, budget - kind_scanned)
                if limit_value is not None:
                    # One extra match distinguishes a deliberate cap from an exact fit.
                    page_size = min(page_size, limit_value + 1 - (len(collected) - kind_start))
                params: Dict[str, Any] = {"limit": page_size}
                if status:
                    params["status"] = status
                if cursor:
                    params["cursor"] = cursor
                page = self._client.get(path, params) or {}
                items = page.get("items") or []
                stop_kind = False
                for item in items[:page_size]:
                    task = (
                        Task.from_query(item) if current == "query" else Task.from_analysis(item)
                    )
                    scanned += 1
                    kind_scanned += 1
                    if since_at is not None and task.created_at < since_at:
                        # Results are newest-first: the window is covered, the rest is
                        # older than the caller asked for. That is not a partial scan.
                        stop_kind = True
                        break
                    if until_at is not None and task.created_at > until_at:
                        continue
                    collected.append(task)
                    if limit_value is not None and len(collected) - kind_start > limit_value:
                        stop_kind = True
                        break
                if stop_kind:
                    break
                cursor = page.get("next_cursor")
                if not cursor and len(items) <= page_size:
                    break
                if kind_scanned >= budget or not cursor or not items:
                    # Each kind gets its own budget; otherwise one kind would starve
                    # the other and a batch would silently cover half the window.
                    truncated = True
                    break
        collected.sort(key=lambda task: task.created_at, reverse=True)
        limit_reached = limit_value is not None and len(collected) > limit_value
        return ScanResult(
            tasks=collected[:limit_value],
            scanned=scanned,
            truncated=truncated,
            limit_reached=limit_reached,
        )

    def get(self, task_id: str, kind: str = "auto") -> Task:
        text = str(task_id)
        kinds = ["query", "analysis"] if kind == "auto" else [str(kind)]
        last_error: Optional[ApiError] = None
        for current in kinds:
            path = f"/queries/{text}" if current == "query" else f"/analyses/{text}"
            try:
                payload = self._client.get(path) or {}
            except ApiError as exc:
                if exc.is_not_found or exc.status in {400, 422}:
                    last_error = exc
                    continue
                raise
            if not payload:
                continue
            return Task.from_query(payload) if current == "query" else Task.from_analysis(payload)
        raise last_error or ApiError(404, "NOT_FOUND", f"task {task_id} not found", retryable=False)

    def _coerce(self, task: TaskRef, kind: str = "auto") -> Task:
        if isinstance(task, Task):
            return task
        return self.get(str(task), kind)

    # -- waiting ---------------------------------------------------------
    def wait(
        self,
        task: TaskRef,
        *,
        timeout: float = 300.0,
        poll_interval: float = 0.5,
    ) -> Task:
        current = self._coerce(task)
        deadline = time.monotonic() + max(0.0, float(timeout))
        interval = max(0.02, float(poll_interval))
        while not current.terminal:
            if time.monotonic() >= deadline:
                raise WaitTimeout(current.id, timeout, current.status)
            time.sleep(interval)
            current = self.get(current.id, current.kind)
        return current

    # -- mutations -------------------------------------------------------
    def cancel(self, task: TaskRef) -> Task:
        current = self._coerce(task)
        path = (
            f"/queries/{current.id}/cancel"
            if current.kind == "query"
            else f"/analyses/{current.id}/cancel"
        )
        payload = self._client.post(path, None) or {}
        return (
            Task.from_query(payload) if current.kind == "query" else Task.from_analysis(payload)
        )

    def rerun(
        self,
        task: TaskRef,
        *,
        parameters: Optional[Mapping[str, Any]] = None,
        limits: Optional[Mapping[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Task:
        """Rerun a settled task.

        Analyses use the platform's dedicated endpoint (it reuses the recorded
        scope and creates a child task). Query jobs are immutable history, so a
        rerun is a new submission of the recorded SQL, parameters and limits.
        """

        current = self._coerce(task)
        if not current.terminal:
            raise ConfigError(
                f"task {current.id} is still {current.status}; wait for it to settle before rerunning"
            )
        if current.kind == "analysis":
            key = idempotency_key or new_idempotency_key("oceanus-rerun")
            payload = self._client.post(
                f"/analyses/{current.id}/rerun", None, idempotency_key=key
            ) or {}
            return self.get(str(payload.get("analysis_id", "")), "analysis")

        recorded = current.payload
        merged_parameters = dict(recorded.get("parameters") or {})
        merged_parameters.update(dict(parameters or {}))
        merged_limits = dict(recorded.get("limits") or {})
        merged_limits.update(dict(limits or {}))
        handle = self._client.queries.submit(
            str(recorded.get("sql") or ""),
            datasource=str(recorded.get("datasource_id") or ""),
            parameters=merged_parameters,
            limits=merged_limits,
            purpose=str(recorded.get("purpose") or "query"),
            idempotency_key=idempotency_key,
        )
        return self.get(handle.query_id, "query")

    def retime(
        self,
        task: TaskRef,
        *,
        current_start: Any,
        current_end: Any,
        baseline_start: Optional[Any] = None,
        baseline_end: Optional[Any] = None,
        question: Optional[str] = None,
        completeness: Optional[str] = None,
        data_complete: Optional[bool] = None,
        idempotency_key: Optional[str] = None,
    ) -> Task:
        """Rewrite an analysis task's date window and submit the new task.

        The source analysis must be settled and its session idle: the platform
        routes this through POST /analyses, which refuses a session that already
        has an active analysis (409 SESSION_BUSY). Completeness defaults to
        'unknown'/False, mirroring the platform's rerun semantics.
        """

        current = self._coerce(task, "analysis")
        if not current.terminal:
            raise ConfigError(
                f"analysis {current.id} is still {current.status}; only a settled analysis can be retimed"
            )
        if completeness is not None and completeness not in {"unknown", "complete", "incomplete"}:
            raise ConfigError("completeness must be 'unknown', 'complete' or 'incomplete'")
        stored = current.payload.get("context") or {}
        context = {key: value for key, value in stored.items() if key in _CONTEXT_FIELDS}
        if not context.get("metric_key"):
            raise ConfigError(f"analysis {current.id} has no metric_key in its context")
        context["current_start"] = _date_str(current_start)
        context["current_end"] = _date_str(current_end)
        if baseline_start is not None:
            context["baseline_start"] = _date_str(baseline_start)
        if baseline_end is not None:
            context["baseline_end"] = _date_str(baseline_end)
        context["completeness"] = completeness or "unknown"
        if data_complete is None:
            data_complete = completeness == "complete"
        context["data_complete"] = bool(data_complete)
        if context["current_start"] >= context["current_end"]:
            raise ConfigError("current_start must be before current_end")
        if context.get("baseline_start") and context.get("baseline_end"):
            if context["baseline_start"] >= context["baseline_end"]:
                raise ConfigError("baseline_start must be before baseline_end")

        body = {
            "session_id": current.session_id,
            "question": question or str(current.payload.get("question") or ""),
            "context": context,
            "parent_id": current.id,
        }
        payload = self._client.post(
            "/analyses", body, idempotency_key=idempotency_key or new_idempotency_key("oceanus-retime")
        ) or {}
        return self.get(str(payload.get("analysis_id", "")), "analysis")

    def modify_window(
        self,
        since: Any,
        until: Any,
        *,
        action: str = "cancel",
        kind: str = "all",
        status: Optional[str] = None,
        dry_run: bool = False,
        limit: Optional[int] = None,
        scan: int = 1000,
        parameters: Optional[Mapping[str, Any]] = None,
    ) -> ModifyReport:
        """Apply one action to every task created inside the given window.

        action='cancel' targets live tasks; action='rerun' targets settled ones.
        Both skip the opposite state instead of failing the batch.
        """

        if action not in {"cancel", "rerun"}:
            raise ConfigError("action must be 'cancel' or 'rerun'")
        if parameters and kind == "analysis":
            raise ConfigError(
                "parameters apply to query jobs only; an analysis rerun keeps its recorded scope "
                "(use retime() for a new date window)"
            )
        since_at = parse_when(since)
        until_at = parse_when(until, end_of_day=True)
        if since_at > until_at:
            raise ConfigError("since must not be after until")

        outcome = self.scan_detail(
            kind=kind, status=status, since=since_at, until=until_at, limit=limit, scan=scan
        )
        tasks = outcome.tasks
        items: List[ModifyItem] = []
        applied = skipped = failed = 0

        for task in tasks:
            if action == "cancel":
                if not task.active:
                    items.append(
                        ModifyItem(task, action, "skipped", f"already settled ({task.status})")
                    )
                    skipped += 1
                    continue
                if dry_run:
                    items.append(ModifyItem(task, action, "planned", "would request cancellation"))
                    continue
                try:
                    updated = self.cancel(task)
                except (ApiError, OceanusError) as exc:
                    items.append(ModifyItem(task, action, "failed", str(exc)))
                    failed += 1
                    continue
                items.append(
                    ModifyItem(task, action, "applied", f"now {updated.status}")
                )
                applied += 1
                continue

            # rerun
            if not task.terminal:
                items.append(ModifyItem(task, action, "skipped", f"still {task.status}"))
                skipped += 1
                continue
            if dry_run:
                items.append(ModifyItem(task, action, "planned", "would resubmit"))
                continue
            try:
                created = self.rerun(task, parameters=parameters)
            except (ApiError, OceanusError) as exc:
                items.append(ModifyItem(task, action, "failed", str(exc)))
                failed += 1
                continue
            detail = f"new {created.kind} submitted"
            if parameters and task.kind == "analysis":
                detail += "; recorded scope kept (parameters apply to query jobs only)"
            items.append(ModifyItem(task, action, "applied", detail, created.id))
            applied += 1

        return ModifyReport(
            since=since_at,
            until=until_at,
            action=action,
            dry_run=dry_run,
            matched=len(tasks),
            applied=applied,
            skipped=skipped,
            failed=failed,
            items=items,
            scanned=outcome.scanned,
            truncated=outcome.truncated,
            limit_reached=outcome.limit_reached,
        )

    # -- scheduling view -------------------------------------------------
    def scheduling(
        self,
        *,
        kind: str = "all",
        recent: int = 10,
        scan: int = 200,
    ) -> SchedulingSnapshot:
        server: Dict[str, Any] = {"status": "unknown", "checks": {}}
        try:
            payload = self._client.get("/health/ready") or {}
            server = {
                "status": payload.get("status"),
                "checks": dict(payload.get("checks") or {}),
            }
        except (ApiError, TransportError) as exc:
            server = {"status": "unavailable", "checks": {}, "error": str(exc)}

        outcome = self.scan_detail(kind=kind, scan=scan)
        tasks, scanned, truncated = outcome.tasks, outcome.scanned, outcome.truncated
        counts: Dict[str, Dict[str, int]] = {"query": {}, "analysis": {}}
        for task in tasks:
            bucket = counts.setdefault(task.kind, {})
            bucket[task.status] = bucket.get(task.status, 0) + 1

        # Query jobs carry QUEUED until a worker claims them. Analyses have no
        # started_at in the API; CREATED is the enqueued state and WAITING_INPUT is
        # a turn that waits for the person, not for a worker.
        active = [task for task in tasks if task.active]
        queued_tasks = [task for task in active if _is_queued(task)]
        waiting_tasks = [
            task
            for task in active
            if task.kind == "analysis" and task.status == "WAITING_INPUT"
        ]
        parked = {(task.kind, task.id) for task in queued_tasks + waiting_tasks}
        running_tasks = [task for task in active if (task.kind, task.id) not in parked]
        queued_tasks.sort(key=lambda item: item.created_at)
        waiting_tasks.sort(key=lambda item: item.created_at)
        running_tasks.sort(key=lambda item: item.started_at or item.created_at)
        now = utcnow()
        queued = [
            QueueSlot(task=task, position=index + 1, age_seconds=age_seconds(task.created_at, now=now))
            for index, task in enumerate(queued_tasks)
        ]
        running = [
            QueueSlot(task=task, position=index + 1, age_seconds=age_seconds(task.created_at, now=now))
            for index, task in enumerate(running_tasks)
        ]
        waiting = [
            QueueSlot(task=task, position=index + 1, age_seconds=age_seconds(task.created_at, now=now))
            for index, task in enumerate(waiting_tasks)
        ]

        notes = [
            "queue slots are derived from the caller's own tasks (query QUEUED / analysis CREATED); "
            "the API exposes no worker-lease listing, so global depth is read from /health/ready.",
        ]
        if truncated:
            notes.append(
                f"the scan was bounded by the time window or the row cap after {scanned} row(s); "
                "older tasks were not inspected."
            )
        if recent:
            notes.append(f"counts cover the newest {len(tasks)} visible task(s).")

        return SchedulingSnapshot(
            generated_at=now,
            server=server,
            counts=counts,
            queued=queued,
            running=running,
            waiting=waiting,
            scanned=scanned,
            truncated=truncated,
            notes=notes,
        )
