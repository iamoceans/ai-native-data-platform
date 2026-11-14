"""Catalog, schema and lineage operations (datasets and datasources)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .errors import ConfigError, TableNotFound
from .models import Column, Lineage, Table

if TYPE_CHECKING:  # pragma: no cover
    from .client import OceanusClient


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, AttributeError, TypeError):
        return False


def _require_dataset_id(value: Any) -> str:
    text = str(value)
    if not _looks_like_uuid(text):
        raise TableNotFound(
            text,
            reason=f"{text!r} is not a dataset id (the API expects a UUID); "
            "use catalog.resolve(name) for a table name",
        )
    return text


class CatalogAPI:
    def __init__(self, client: "OceanusClient") -> None:
        self._client = client

    # -- datasources -----------------------------------------------------
    def datasources(self) -> List[Dict[str, Any]]:
        return list(self._client.paginate("/datasources", limit=100))

    def datasource(self, ref: str) -> Dict[str, Any]:
        text = str(ref).strip()
        items = self.datasources()
        for item in items:
            if str(item.get("id")) == text:
                return item
        lowered = text.lower()
        by_name = [item for item in items if str(item.get("name", "")).lower() == lowered]
        if len(by_name) == 1:
            return by_name[0]
        by_kind = [item for item in items if str(item.get("kind", "")).lower() == lowered]
        if len(by_kind) == 1:
            return by_kind[0]
        names = ", ".join(sorted(str(item.get("name")) for item in items)) or "none registered"
        raise ConfigError(f"datasource {ref!r} is not uniquely matched; available: {names}")

    # -- datasets --------------------------------------------------------
    def facets(self) -> Dict[str, Any]:
        return self._client.get("/datasets/facets") or {}

    def list(
        self,
        *,
        q: Optional[str] = None,
        datasource: Optional[str] = None,
        schema: Optional[str] = None,
        domain: Optional[str] = None,
        page_limit: int = 100,
        max_items: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> List[Table]:
        if limit is not None:
            max_items = int(limit)
        params: Dict[str, Any] = {}
        if q:
            params["q"] = q
        if schema:
            params["schema"] = schema
        if domain:
            params["domain"] = domain
        if datasource:
            params["datasource_id"] = (
                str(datasource) if _looks_like_uuid(str(datasource)) else self.datasource(datasource)["id"]
            )
        rows = self._client.paginate(
            "/datasets", params=params, limit=page_limit, max_items=max_items
        )
        return [Table.from_payload(row) for row in rows]

    def get(self, dataset_id: str) -> Table:
        payload = self._client.get(f"/datasets/{_require_dataset_id(dataset_id)}") or {}
        return Table.from_payload(payload)

    def context(self, dataset_id: str) -> Dict[str, Any]:
        return self._client.get(f"/datasets/{_require_dataset_id(dataset_id)}") or {}

    def schema(self, dataset_id: str) -> List[Column]:
        payload = self._client.get(f"/datasets/{_require_dataset_id(dataset_id)}/schema") or {}
        return [Column.from_payload(item) for item in payload.get("columns", []) or []]

    def lineage(self, dataset_id: str, *, direction: str = "upstream", depth: int = 1) -> Lineage:
        if direction not in {"upstream", "downstream"}:
            raise ConfigError("direction must be 'upstream' or 'downstream'")
        depth = max(1, min(int(depth), 2))
        payload = self._client.get(
            f"/datasets/{_require_dataset_id(dataset_id)}/lineage",
            {"direction": direction, "depth": depth},
        ) or {}
        return Lineage.from_payload(payload)

    def resolve(
        self,
        name: str,
        *,
        datasource: Optional[str] = None,
        schema: Optional[str] = None,
    ) -> Table:
        """Resolve a human table name (object, schema.object or UUID) to one row."""

        text = str(name).strip()
        if not text:
            raise ConfigError("a table name is required")
        if _looks_like_uuid(text):
            return self.get(text)

        # The API's q filter matches object/schema/catalog names as substrings, so a
        # schema-qualified name ("public.fact_orders") has to be searched by its tail
        # and then compared exactly here.
        terms = [text]
        if "." in text:
            tail = text.rsplit(".", 1)[-1].strip()
            if tail and tail.lower() != text.lower():
                terms.append(tail)
        found: List[Table] = []
        seen = set()
        for term in terms:
            for table in self.list(q=term, datasource=datasource, schema=schema, page_limit=100):
                if table.id in seen:
                    continue
                seen.add(table.id)
                found.append(table)
        candidates = found
        target = text.lower()
        exact = [
            table
            for table in candidates
            if table.object_name.lower() == target
            or table.qualified_name.lower() == target
            or f"{table.catalog}.{table.qualified_name}".lower() == target
        ]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            narrowed = [table for table in exact if schema and table.schema_name.lower() == schema.lower()]
            if len(narrowed) == 1:
                return narrowed[0]
            exact = narrowed or exact
        if not candidates:
            raise TableNotFound(text, reason=f"no table matches {text!r} (discover grant or wrong name?)")
        names = ", ".join(sorted({table.qualified_name for table in candidates})[:10])
        raise TableNotFound(
            text,
            candidates=candidates,
            reason=f"{len(exact) if exact else len(candidates)} tables match {text!r}; narrow with --schema/--datasource: {names}",
        )

    def lineage_for(
        self,
        name: str,
        *,
        direction: str = "upstream",
        depth: int = 1,
        datasource: Optional[str] = None,
        schema: Optional[str] = None,
    ) -> Lineage:
        table = self.resolve(name, datasource=datasource, schema=schema)
        return self.lineage(table.id, direction=direction, depth=depth)
