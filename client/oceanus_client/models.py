"""Typed views over the platform's JSON responses.

The client deliberately keeps the raw payload on every object ('payload'): new
server fields stay reachable without a client release, while the documented
attributes cover the workflows this package promises.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterator, List, Optional, Sequence

from .timeutil import age_seconds, iso, parse_when

QUERY_TERMINAL = frozenset({"SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT", "LOST"})
ANALYSIS_TERMINAL = frozenset({"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"})


def _dt(value: Any) -> Optional[datetime]:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return parse_when(value)
    return parse_when(str(value))


@dataclass
class Profile:
    id: str
    username: str
    roles: List[str] = field(default_factory=list)
    capabilities: List[str] = field(default_factory=list)
    display_name: str = ""
    locale: Optional[str] = None
    timezone: Optional[str] = None
    settings_version: int = 1
    payload: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Dict[str, Any]) -> "Profile":
        return cls(
            id=str(payload.get("id", "")),
            username=str(payload.get("username", "")),
            roles=list(payload.get("roles", []) or []),
            capabilities=list(payload.get("capabilities", []) or []),
            display_name=str(payload.get("display_name", "")),
            locale=payload.get("locale"),
            timezone=payload.get("timezone"),
            settings_version=int(payload.get("settings_version", 1)),
            payload=payload,
        )


@dataclass
class Table:
    id: str
    datasource_id: str
    catalog: str
    schema_name: str
    object_name: str
    object_type: str
    domain: Optional[str] = None
    datahub_urn: Optional[str] = None
    sync_status: str = "unknown"
    active: bool = True
    last_synced_at: Optional[datetime] = None
    payload: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Dict[str, Any]) -> "Table":
        return cls(
            id=str(payload.get("id", "")),
            datasource_id=str(payload.get("datasource_id", "")),
            catalog=str(payload.get("catalog", "")),
            schema_name=str(payload.get("schema_name", "")),
            object_name=str(payload.get("object_name", "")),
            object_type=str(payload.get("object_type", "")),
            domain=payload.get("domain"),
            datahub_urn=payload.get("datahub_urn"),
            sync_status=str(payload.get("sync_status", "unknown")),
            active=bool(payload.get("active", True)),
            last_synced_at=_dt(payload.get("last_synced_at")),
            payload=payload,
        )

    @property
    def qualified_name(self) -> str:
        return f"{self.schema_name}.{self.object_name}" if self.schema_name else self.object_name

    def __str__(self) -> str:
        return self.qualified_name


@dataclass
class Column:
    name: str
    type: str
    id: Optional[str] = None
    nullable: Optional[bool] = None
    scale: Optional[int] = None
    classification: Optional[str] = None

    @classmethod
    def from_payload(cls, payload: Dict[str, Any]) -> "Column":
        return cls(
            name=str(payload.get("name", "")),
            type=str(payload.get("type", "")),
            id=payload.get("id"),
            nullable=payload.get("nullable"),
            scale=payload.get("scale"),
            classification=payload.get("classification"),
        )


@dataclass
class LineageNode:
    urn: str
    name: str
    dataset_id: Optional[str] = None
    namespace: Optional[str] = None
    platform: Optional[str] = None
    label: str = "unknown"
    degree: int = 1
    mapped: bool = False

    @classmethod
    def from_payload(cls, payload: Dict[str, Any]) -> "LineageNode":
        return cls(
            urn=str(payload.get("urn", "")),
            name=str(payload.get("name", "")),
            dataset_id=payload.get("dataset_id"),
            namespace=payload.get("namespace"),
            platform=payload.get("platform"),
            label=str(payload.get("label", "unknown")),
            degree=int(payload.get("degree", 1) or 1),
            mapped=bool(payload.get("mapped", False)),
        )


@dataclass
class Lineage:
    dataset_id: str
    direction: str
    depth: int
    status: str
    message: Optional[str] = None
    nodes: List[LineageNode] = field(default_factory=list)
    edges: List[Dict[str, Any]] = field(default_factory=list)
    filtered_nodes: int = 0
    labels: List[str] = field(default_factory=list)
    analysis_evidence: List[Dict[str, Any]] = field(default_factory=list)
    payload: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: Dict[str, Any]) -> "Lineage":
        return cls(
            dataset_id=str(payload.get("dataset_id", "")),
            direction=str(payload.get("direction", "")),
            depth=int(payload.get("depth", 1) or 1),
            status=str(payload.get("status", "unknown")),
            message=payload.get("message"),
            nodes=[LineageNode.from_payload(item) for item in payload.get("nodes", []) or []],
            edges=list(payload.get("edges", []) or []),
            filtered_nodes=int(payload.get("filtered_nodes", 0) or 0),
            labels=list(payload.get("labels", []) or []),
            analysis_evidence=list(payload.get("analysis_evidence", []) or []),
            payload=payload,
        )

    def name_by_urn(self, urn: str) -> str:
        for node in self.nodes:
            if node.urn == urn:
                return f"{node.namespace}.{node.name}" if node.namespace else node.name
        return urn


@dataclass
class QueryHandle:
    query_id: str
    status: str
    payload: Dict[str, Any] = field(default_factory=dict)


@dataclass
class QueryResult:
    query_id: str
    status: str
    columns: List[Column] = field(default_factory=list)
    rows: List[Sequence[Any]] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    warnings: List[str] = field(default_factory=list)
    trace_id: Optional[str] = None
    expires_at: Optional[datetime] = None
    pages: int = 0

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self) -> Iterator[Sequence[Any]]:
        return iter(self.rows)

    @property
    def names(self) -> List[str]:
        return [column.name for column in self.columns]

    def dicts(self) -> Iterator[Dict[str, Any]]:
        names = self.names
        for row in self.rows:
            yield {
                name: (row[index] if index < len(row) else None)
                for index, name in enumerate(names)
            }

    def to_csv(self, path: str, *, delimiter: str = ",") -> int:
        import csv

        with open(path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter=delimiter)
            writer.writerow(self.names)
            for row in self.rows:
                writer.writerow(["" if value is None else value for value in row])
        return len(self.rows)

    def to_pandas(self):
        import pandas as pd

        return pd.DataFrame(self.rows, columns=self.names)


@dataclass
class Task:
    kind: str
    id: str
    status: str
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    datasource_id: Optional[str] = None
    title: str = ""
    error: Optional[Dict[str, Any]] = None
    payload: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_query(cls, payload: Dict[str, Any]) -> "Task":
        created = _dt(payload.get("created_at")) or parse_when(0)
        error = payload.get("error") if isinstance(payload.get("error"), dict) else None
        sql = " ".join(str(payload.get("sql") or "").split())
        return cls(
            kind="query",
            id=str(payload.get("id", "")),
            status=str(payload.get("status", "")),
            created_at=created,
            started_at=_dt(payload.get("started_at")),
            finished_at=_dt(payload.get("finished_at")),
            datasource_id=str(payload.get("datasource_id") or "") or None,
            title=sql[:120],
            error=error,
            payload=payload,
        )

    @classmethod
    def from_analysis(cls, payload: Dict[str, Any]) -> "Task":
        created = _dt(payload.get("created_at")) or parse_when(0)
        error = payload.get("error") if isinstance(payload.get("error"), dict) else None
        question = " ".join(str(payload.get("question") or "").split())
        return cls(
            kind="analysis",
            id=str(payload.get("id", "")),
            status=str(payload.get("status", "")),
            created_at=created,
            started_at=_dt(payload.get("started_at")),
            finished_at=_dt(payload.get("finished_at")),
            datasource_id=None,
            title=question[:120],
            error=error,
            payload=payload,
        )

    @property
    def terminal(self) -> bool:
        return self.status in (QUERY_TERMINAL if self.kind == "query" else ANALYSIS_TERMINAL)

    @property
    def active(self) -> bool:
        return not self.terminal

    @property
    def session_id(self) -> Optional[str]:
        value = self.payload.get("session_id")
        return str(value) if value else None

    @property
    def attempt(self) -> int:
        return int(self.payload.get("attempt", 0) or 0)

    def age_seconds(self) -> int:
        return age_seconds(self.created_at)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "status": self.status,
            "created_at": iso(self.created_at),
            "started_at": iso(self.started_at) if self.started_at else None,
            "finished_at": iso(self.finished_at) if self.finished_at else None,
            "datasource_id": self.datasource_id,
            "title": self.title,
            "error": self.error,
            "attempt": self.attempt,
        }


@dataclass
class ScanResult:
    """Outcome of a task scan, including why it stopped.

    'truncated' means the per-kind row budget ended the scan before the requested
    window was covered; 'limit_reached' means the caller's own limit did. They are
    different failures: only the first one makes a batch partial.
    """

    tasks: List[Task] = field(default_factory=list)
    scanned: int = 0
    truncated: bool = False
    limit_reached: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "scanned": self.scanned,
            "truncated": self.truncated,
            "limit_reached": self.limit_reached,
            "tasks": [task.as_dict() for task in self.tasks],
        }


@dataclass
class QueueSlot:
    task: Task
    position: int
    age_seconds: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "position": self.position,
            "age_seconds": self.age_seconds,
            "task": self.task.as_dict(),
        }


@dataclass
class SchedulingSnapshot:
    generated_at: datetime
    server: Dict[str, Any]
    counts: Dict[str, Dict[str, int]]
    queued: List[QueueSlot]
    running: List[QueueSlot]
    scanned: int
    truncated: bool
    waiting: List[QueueSlot] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "generated_at": iso(self.generated_at),
            "server": self.server,
            "counts": self.counts,
            "queued": [slot.as_dict() for slot in self.queued],
            "running": [slot.as_dict() for slot in self.running],
            "waiting": [slot.as_dict() for slot in self.waiting],
            "scanned": self.scanned,
            "truncated": self.truncated,
            "notes": self.notes,
        }


@dataclass
class ModifyItem:
    task: Task
    action: str
    outcome: str
    detail: Optional[str] = None
    new_task_id: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "task": self.task.as_dict(),
            "action": self.action,
            "outcome": self.outcome,
            "detail": self.detail,
            "new_task_id": self.new_task_id,
        }


@dataclass
class ModifyReport:
    since: datetime
    until: datetime
    action: str
    dry_run: bool
    matched: int
    applied: int
    skipped: int
    failed: int
    items: List[ModifyItem] = field(default_factory=list)
    scanned: int = 0
    truncated: bool = False
    limit_reached: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "since": iso(self.since),
            "until": iso(self.until),
            "action": self.action,
            "dry_run": self.dry_run,
            "matched": self.matched,
            "applied": self.applied,
            "skipped": self.skipped,
            "failed": self.failed,
            "scanned": self.scanned,
            "truncated": self.truncated,
            "limit_reached": self.limit_reached,
            "items": [item.as_dict() for item in self.items],
        }
