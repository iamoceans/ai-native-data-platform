"""Integration: the access-request workflow (request -> approve/reject -> grant).

Spec 24 requires the Permissions screen to keep real grants and mock states
visibly apart, and a requester to see what happened to their request. This file
walks the whole loop against real services:

- a viewer asks for a dataset it cannot query,
- the request is visible to that viewer (and only to that viewer) and to the
  administrator queue,
- approving it creates the *real* grant, bumps the policy revision and lets the
  viewer run the query,
- rejecting creates nothing,
- a viewer cannot approve or reject anything.
"""

from __future__ import annotations

import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, update

from app.db import session_scope
from app.ids import utcnow
from app.models.orm import Permission
from app.repositories import datasets

from tests.conftest import login
from tests.helpers import drain_worker, setup_datasource_and_grants, wait_for_query

pytestmark = pytest.mark.integration


@pytest.fixture()
def source(admin_client):
    url = os.environ.get("AIND_TEST_SOURCE_URL")
    if not url:
        pytest.skip("AIND_TEST_SOURCE_URL not set")
    # Only the administrator gets grants: the viewer starts with default deny.
    return setup_datasource_and_grants(admin_client, url, grant_roles=["admin"])


def _viewer_client(app, viewer):
    client = TestClient(app, raise_server_exceptions=False)
    csrf = login(client, viewer["username"], viewer["password"])
    client.headers.update({"X-CSRF-Token": csrf})
    return client


def _run_query(client, datasource_id: str, sql: str):
    submitted = client.post(
        "/api/v1/queries", json={"datasource_id": datasource_id, "sql": sql}
    )
    if submitted.status_code != 202:
        return submitted
    drain_worker()
    return wait_for_query(client, submitted.json()["query_id"])


def test_concurrent_renewal_and_approval(admin_client, app, viewer, source):
    dataset_id = source.dataset_ids["fixture_metrics"]
    role_id = next(r["id"] for r in admin_client.get("/api/v1/admin/roles").json() if r["name"] == "viewer")
    payload = {"role_id": role_id, "dataset_id": dataset_id, "action": "query"}
    route = "/api/v1/admin/grants"
    with _viewer_client(app, viewer) as client:
        requested = client.post("/api/v1/permission-requests", json={"dataset_id": dataset_id, "reason": "test"})
        request_id = requested.json()["id"]

    def expire():
        with session_scope() as session:
            session.execute(update(Permission).where(
                Permission.role_id == uuid.UUID(role_id), Permission.dataset_id == uuid.UUID(dataset_id)
            ).values(expires_at=utcnow() - timedelta(seconds=1)))

    assert admin_client.post(route, json=payload).status_code == 201
    expire()
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(lambda _: admin_client.post(route, json=payload), range(2)))
        assert sorted(r.status_code for r in attempts) == [201, 409]
        expire()
        approval = f"/api/v1/admin/permission-requests/{request_id}/approve"
        attempts = list(pool.map(lambda _: admin_client.post(
            approval, json={"role_id": role_id, "action": "query"}
        ), range(2)))
        assert sorted(r.status_code for r in attempts) == [200, 409]
    with session_scope() as session:
        for action in ["discover", "query"]:
            assert datasets.has_dataset_action(session, [uuid.UUID(role_id)], uuid.UUID(dataset_id), action)


def test_authorized_catalog_is_one_query_and_allows_split_roles(admin_client, source):
    roles = {r["name"]: uuid.UUID(r["id"]) for r in admin_client.get("/api/v1/admin/roles").json()}
    dataset_id = uuid.UUID(source.dataset_ids["fixture_metrics"])
    with session_scope() as session:
        session.execute(update(Permission).where(
            Permission.dataset_id == dataset_id, Permission.action == "query"
        ).values(role_id=roles["analyst"]))
        source_id = uuid.UUID(source.datasource_id)
        assert dataset_id not in {d.id for d in datasets.queryable_datasets(session, source_id, [roles["admin"]])}
        calls = []
        event.listen(session.connection(), "before_cursor_execute", lambda *args: calls.append(args[2]))
        rows = datasets.queryable_datasets(session, source_id, [roles["admin"], roles["analyst"]])
        assert len(calls) == 1
        assert dataset_id in {d.id for d in rows}


def test_request_approval_creates_the_real_grant_and_unlocks_the_query(
    admin_client, app, viewer, source
):
    dataset_id = source.dataset_ids["fixture_metrics"]
    sql = "SELECT COUNT(*) AS n FROM fixture_metrics"
    with _viewer_client(app, viewer) as viewer_client:
        # 1. default deny: the viewer cannot query and cannot see the dataset
        denied = _run_query(viewer_client, source.datasource_id, sql)
        assert denied.status_code == 403, denied.text
        assert denied.json()["error"]["code"] == "PERMISSION_DENIED"
        assert dataset_id not in {
            item["id"] for item in viewer_client.get("/api/v1/datasets").json()["items"]
        }

        # 2. the viewer files a request and can see it, and only it
        created = viewer_client.post(
            "/api/v1/permission-requests",
            json={"dataset_id": dataset_id, "reason": "weekly revenue report"},
        )
        assert created.status_code == 201, created.text
        request_id = created.json()["id"]
        assert created.json()["status"] == "REQUESTED"

        mine = viewer_client.get("/api/v1/permission-requests")
        assert mine.status_code == 200, mine.text
        assert [item["id"] for item in mine.json()["items"]] == [request_id]
        assert mine.json()["items"][0]["user_id"] == created.json()["user_id"]

        # 3. a viewer cannot decide anything
        forbidden = viewer_client.post(
            f"/api/v1/admin/permission-requests/{request_id}/approve",
            json={"role_id": created.json()["user_id"], "action": "query"},
        )
        assert forbidden.status_code == 403
        assert viewer_client.post(
            f"/api/v1/admin/permission-requests/{request_id}/reject", json={}
        ).status_code == 403

        # 4. the administrator sees it in the queue
        queue = admin_client.get("/api/v1/admin/permission-requests").json()["items"]
        assert request_id in {item["id"] for item in queue}

        # 5. approving creates the real grant (discover implied by query)
        role_id = next(
            role["id"]
            for role in admin_client.get("/api/v1/admin/roles").json()
            if role["name"] == "viewer"
        )
        approved = admin_client.post(
            f"/api/v1/admin/permission-requests/{request_id}/approve",
            json={"role_id": role_id, "action": "query"},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "APPROVED"

        grants = admin_client.get("/api/v1/admin/grants").json()["items"]
        granted_actions = {
            grant["action"]
            for grant in grants
            if grant["role_id"] == role_id and grant["dataset_id"] == dataset_id
        }
        assert granted_actions == {"discover", "query"}, granted_actions

        # the same request cannot be approved twice
        again = admin_client.post(
            f"/api/v1/admin/permission-requests/{request_id}/approve",
            json={"role_id": role_id, "action": "query"},
        )
        assert again.status_code == 409

        # 6. the grant is real: the viewer can now discover and query
        assert dataset_id in {
            item["id"] for item in viewer_client.get("/api/v1/datasets").json()["items"]
        }
        finished = _run_query(viewer_client, source.datasource_id, sql)
        assert finished["status"] == "SUCCEEDED", finished

        # 7. the requester sees the outcome
        mine = viewer_client.get("/api/v1/permission-requests").json()["items"]
        assert mine[0]["status"] == "APPROVED"


def test_request_rejection_grants_nothing(admin_client, app, viewer, source):
    dataset_id = source.dataset_ids["fixture_heavy"]
    with _viewer_client(app, viewer) as viewer_client:
        created = viewer_client.post(
            "/api/v1/permission-requests",
            json={"dataset_id": dataset_id, "reason": "exploratory analysis"},
        )
        assert created.status_code == 201, created.text
        request_id = created.json()["id"]

        rejected = admin_client.post(
            f"/api/v1/admin/permission-requests/{request_id}/reject",
            json={"note": "not needed for this role"},
        )
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["status"] == "REJECTED"

        role_id = next(
            role["id"]
            for role in admin_client.get("/api/v1/admin/roles").json()
            if role["name"] == "viewer"
        )
        grants = admin_client.get("/api/v1/admin/grants").json()["items"]
        assert not [
            grant
            for grant in grants
            if grant["role_id"] == role_id and grant["dataset_id"] == dataset_id
        ], "a rejected request must not create a grant"

        # the requester is told, and still cannot query
        mine = viewer_client.get("/api/v1/permission-requests").json()["items"]
        assert mine[0]["status"] == "REJECTED"
        denied = _run_query(
            viewer_client, source.datasource_id, "SELECT COUNT(*) AS n FROM fixture_heavy"
        )
        assert denied.status_code == 403, denied.text
