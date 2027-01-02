"""Oceanus API client facade.

    from oceanus_client import OceanusClient

    client = OceanusClient("http://127.0.0.1:8000")
    profile = client.login("admin", "...")
    for table in client.tables(q="revenue"):
        print(table.qualified_name)
    result = client.sql("select 1 as ok", datasource="pg_demo")
    print(result.names, result.rows)

Every domain object (catalog / queries / tasks) talks to the same transport, so
cookies, CSRF and retries are shared rather than re-implemented per call site.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterator, List, Mapping, Optional

from .catalog import CatalogAPI
from .credentials import ENV_BASE_URL, ENV_CSRF_TOKEN, ENV_SESSION_TOKEN
from .errors import OceanusError
from .models import Lineage, Profile, QueryResult, Table
from .queries_api import QueriesAPI
from .tasks_api import TasksAPI
from .transport import Transport

DEFAULT_BASE_URL = "http://127.0.0.1:8000"


class OceanusClient:
    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        api_prefix: str = "/api/v1",
        timeout: float = 30.0,
        max_attempts: int = 3,
        retry_backoff: float = 0.25,
        verify_tls: bool = True,
        session_token: Optional[str] = None,
        csrf_token: Optional[str] = None,
        session_cookie: str = "ainative_session",
    ) -> None:
        resolved = (base_url or os.environ.get(ENV_BASE_URL) or DEFAULT_BASE_URL).strip()
        self.transport = Transport(
            resolved,
            api_prefix=api_prefix,
            timeout=timeout,
            max_attempts=max_attempts,
            retry_backoff=retry_backoff,
            verify_tls=verify_tls,
        )
        self.session_cookie = session_cookie
        token = session_token or os.environ.get(ENV_SESSION_TOKEN)
        if token:
            self.transport.set_session_token(token, cookie_name=session_cookie)
        csrf = csrf_token or os.environ.get(ENV_CSRF_TOKEN)
        if csrf:
            self.transport.csrf_token = csrf
        self.catalog = CatalogAPI(self)
        self.queries = QueriesAPI(self)
        self.tasks = TasksAPI(self)
        self._profile: Optional[Profile] = None

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------
    @property
    def base_url(self) -> str:
        return self.transport.base_url

    @property
    def api_root(self) -> str:
        return f"{self.transport.base_url}{self.transport.api_prefix}"

    def get(self, path: str, params: Optional[Mapping[str, Any]] = None) -> Any:
        response = self.transport.request("GET", path, params=params)
        return response.payload

    def post(
        self,
        path: str,
        body: Optional[Mapping[str, Any]] = None,
        *,
        idempotency_key: Optional[str] = None,
        require_csrf: bool = True,
    ) -> Any:
        response = self.transport.request(
            "POST",
            path,
            body=body,
            idempotency_key=idempotency_key,
            require_csrf=require_csrf,
        )
        return response.payload

    def paginate(
        self,
        path: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        limit: int = 100,
        max_items: Optional[int] = None,
        item_key: str = "items",
        cursor_key: str = "next_cursor",
    ) -> Iterator[Dict[str, Any]]:
        cursor: Optional[str] = None
        seen_cursors: set = set()
        emitted = 0
        while True:
            query: Dict[str, Any] = dict(params or {})
            query["limit"] = max(1, min(int(limit), 100))
            if cursor:
                if cursor in seen_cursors:
                    raise OceanusError(
                        f"pagination cursor repeated for {path}; the server would loop forever"
                    )
                seen_cursors.add(cursor)
                query["cursor"] = cursor
            page = self.get(path, query) or {}
            items = page.get(item_key) or []
            for item in items:
                yield item
                emitted += 1
                if max_items is not None and emitted >= max_items:
                    return
            cursor = page.get(cursor_key)
            if not cursor:
                return

    def get_all(self, path: str, **kwargs: Any) -> List[Dict[str, Any]]:
        return list(self.paginate(path, **kwargs))

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------
    def login(self, username: str, password: str) -> Profile:
        payload = self.post(
            "/auth/login",
            {"username": username, "password": password},
            require_csrf=False,
        ) or {}
        token = payload.get("csrf_token") or self.transport.cookie_value("ainative_csrf")
        if token:
            self.transport.csrf_token = str(token)
        profile = Profile.from_payload(payload.get("profile") or {})
        self._profile = profile
        return profile

    def logout(self) -> None:
        self.post("/auth/logout", None)
        self.transport.csrf_token = None
        self.transport.cookies.clear()
        self._profile = None

    def me(self, *, refresh: bool = False) -> Profile:
        if self._profile is None or refresh:
            self._profile = Profile.from_payload(self.get("/auth/me") or {})
        return self._profile

    @property
    def profile(self) -> Optional[Profile]:
        return self._profile

    def session_token(self) -> Optional[str]:
        return self.transport.cookie_value(self.session_cookie)

    @property
    def csrf_token(self) -> Optional[str]:
        return self.transport.csrf_token

    # ------------------------------------------------------------------
    # Shortcuts for the six documented workflows
    # ------------------------------------------------------------------
    def tables(self, **kwargs: Any) -> List[Table]:
        return self.catalog.list(**kwargs)

    def lineage(self, table: str, **kwargs: Any) -> Lineage:
        return self.catalog.lineage_for(table, **kwargs)

    def sql(self, sql: str, *, datasource: str, **kwargs: Any) -> QueryResult:
        return self.queries.run(sql, datasource=datasource, **kwargs)

    # ------------------------------------------------------------------
    def close(self) -> None:
        self.transport.cookies.clear()

    def __enter__(self) -> "OceanusClient":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()
