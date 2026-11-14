"""Programmatic client for the Oceanus governed data platform.

Public surface:

* OceanusClient        - transport, session and the three domain facades
* client.catalog       - tables, schemas, lineage (datasets)
* client.queries       - SQL submission, polling, result pages
* client.tasks         - scheduling view, rerun, cancel, time-window mutation
* errors               - ApiError / QueryFailed / WaitTimeout / TableNotFound
"""

from __future__ import annotations

from .client import DEFAULT_BASE_URL, OceanusClient
from .errors import (
    ApiError,
    ConfigError,
    OceanusError,
    QueryFailed,
    TableNotFound,
    TransportError,
    WaitTimeout,
)
from .models import (
    Column,
    Lineage,
    LineageNode,
    ModifyItem,
    ModifyReport,
    Profile,
    QueryHandle,
    QueryResult,
    QueueSlot,
    ScanResult,
    SchedulingSnapshot,
    Table,
    Task,
)
from .timeutil import humanize_age, iso, parse_when, utcnow

__version__ = "0.1.0"

__all__ = [
    "OceanusClient",
    "DEFAULT_BASE_URL",
    "ApiError",
    "ConfigError",
    "OceanusError",
    "QueryFailed",
    "TableNotFound",
    "TransportError",
    "WaitTimeout",
    "Column",
    "Lineage",
    "LineageNode",
    "ModifyItem",
    "ModifyReport",
    "Profile",
    "QueryHandle",
    "QueryResult",
    "QueueSlot",
    "ScanResult",
    "SchedulingSnapshot",
    "Table",
    "Task",
    "humanize_age",
    "iso",
    "parse_when",
    "utcnow",
    "__version__",
]
