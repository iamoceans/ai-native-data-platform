"""M5 acceptance: API -> analysis worker -> Query Gateway -> evidence report."""

from __future__ import annotations

import uuid
from pathlib import Path
from decimal import Decimal

import pytest

from app.agent import runner as analysis_runner
from app.analysis.types import EFFECT_TOLERANCE
from app.config import get_settings
from app.db import session_scope
from app.metrics.registry import MetricDefinitionModel, sync_metric_definitions
from app.repositories import queue as queue_repo
from tests.helpers import drain_worker, setup_datasource_and_grants

pytestmark = pytest.mark.integration


def test_analysis_closes_loop_through_real_query_gateway(admin_client, integration_env):
    setup_datasource_and_grants(
        admin_client,
        integration_env["source_url"],
        grant_roles=["admin"],
    )
    definition = MetricDefinitionModel.model_validate(
        {
            "metric_key": "fixture_revenue",
            "version": 1,
            "name": "Fixture revenue",
            "dataset": "public.fixture_metrics",
            "components": {"revenue": {"aggregation": "sum", "column": "revenue_usd"}},
            "formula": "revenue",
            "unit": "USD",
            "currency": "USD",
            "timezone": "UTC",
            "grain": ["dt", "country", "platform"],
            "allowed_dimensions": ["country", "platform"],
            "aggregation_kind": "sum",
            "freshness": {"date_column": "dt", "completeness_source": "fixture"},
        }
    )
    with session_scope() as session:
        sync_metric_definitions(session, [definition])

    created_session = admin_client.post("/api/v1/sessions", json={"title": "Revenue check"})
    assert created_session.status_code == 201, created_session.text
    submitted = admin_client.post(
        "/api/v1/analyses",
        headers={"Idempotency-Key": "analysis-flow-1"},
        json={
            "session_id": created_session.json()["id"],
            "question": "Did fixture revenue change?",
            "context": {
                "metric_key": "fixture_revenue",
                "baseline_start": "2026-09-01",
                "baseline_end": "2026-09-02",
                "current_start": "2026-09-02",
                "current_end": "2026-09-03",
                "dimensions": [],
                "filters": {},
                "data_complete": True,
            },
        },
    )
    assert submitted.status_code == 202, submitted.text
    analysis_id = submitted.json()["analysis_id"]
    settings = get_settings()

    with session_scope() as session:
        claim = queue_repo.claim_next_analysis(
            session, worker_id=f"analysis-test-{uuid.uuid4().hex[:6]}", settings=settings
        )
    assert claim is not None
    with session_scope() as session:
        analysis_runner.execute_claim(session, claim=claim, settings=settings)

    assert drain_worker() == 2

    with session_scope() as session:
        claim = queue_repo.claim_next_analysis(
            session, worker_id=f"analysis-test-{uuid.uuid4().hex[:6]}", settings=settings
        )
    assert claim is not None
    with session_scope() as session:
        analysis_runner.execute_claim(session, claim=claim, settings=settings)

    detail = admin_client.get(f"/api/v1/analyses/{analysis_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "COMPLETED"
    assert len(detail.json()["steps"]) == 2
    report = admin_client.get(f"/api/v1/analyses/{analysis_id}/report")
    assert report.status_code == 200, report.text
    assert report.json()["claims"][0]["query_ids"]
    evidence = admin_client.get(f"/api/v1/analyses/{analysis_id}/evidence")
    assert evidence.status_code == 200, evidence.text
    assert len(evidence.json()["queries"]) == 2
    assert evidence.json()["calculations"][0]["kind"] == "period_comparison"


def _metric(payload: dict) -> MetricDefinitionModel:
    return MetricDefinitionModel.model_validate(payload)


def _submit_analysis(admin_client, *, key: str, question: str, context: dict) -> str:
    created = admin_client.post("/api/v1/sessions", json={"title": question[:40]})
    assert created.status_code == 201, created.text
    submitted = admin_client.post(
        "/api/v1/analyses",
        headers={"Idempotency-Key": key},
        json={"session_id": created.json()["id"], "question": question, "context": context},
    )
    assert submitted.status_code == 202, submitted.text
    return submitted.json()["analysis_id"]


def _run_analysis_until_settled(admin_client, analysis_id: str, *, max_rounds: int = 6) -> dict:
    """Claim, execute, drain query jobs, repeat - exactly what the worker does."""
    settings = get_settings()
    for _ in range(max_rounds):
        with session_scope() as session:
            claim = queue_repo.claim_next_analysis(
                session, worker_id=f"analysis-test-{uuid.uuid4().hex[:6]}", settings=settings
            )
        if claim is None or claim.analysis_id != uuid.UUID(analysis_id):
            break
        with session_scope() as session:
            analysis_runner.execute_claim(session, claim=claim, settings=settings)
        drain_worker()
        detail = admin_client.get(f"/api/v1/analyses/{analysis_id}").json()
        if detail["status"] in {"COMPLETED", "PARTIAL", "FAILED", "CANCELLED"}:
            return detail
    return admin_client.get(f"/api/v1/analyses/{analysis_id}").json()


def test_direct_and_rerun_budgets_start_from_settings(admin_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_max_queries", 1)
    monkeypatch.setattr(settings, "agent_max_tool_calls", 3)
    monkeypatch.setattr(settings, "agent_max_wall_seconds", 10)
    task_id = _submit_analysis(admin_client, key="limits", question="Compare", context={
        "metric_key": "unregistered", "baseline_start": "2026-09-01", "baseline_end": "2026-09-02",
        "current_start": "2026-09-02", "current_end": "2026-09-03",
    })
    for attempt in range(2):
        detail = admin_client.get(f"/api/v1/analyses/{task_id}").json()
        assert detail["budget"]["max_queries"] == 1
        assert detail["budget"]["max_wall_seconds"] == 10
        assert detail["budget"]["max_model_calls"] == detail["budget"]["max_tool_calls"] == 3
        if attempt == 0:
            assert admin_client.post(f"/api/v1/analyses/{task_id}/cancel").is_success
            rerun = admin_client.post(f"/api/v1/analyses/{task_id}/rerun", headers={"Idempotency-Key": "child"})
            assert rerun.status_code == 202, rerun.text
            task_id = rerun.json()["analysis_id"]


@pytest.mark.parametrize("filters", [{}, {"platform": "android"}])
def test_analysis_adapts_with_driver_decomposition(admin_client, integration_env, filters):
    """A material change plus a declared impressions metric buys one more step."""
    setup_datasource_and_grants(
        admin_client,
        integration_env["source_url"],
        grant_roles=["admin"],
    )
    with session_scope() as session:
        sync_metric_definitions(
            session,
            [
                _metric(
                    {
                        "metric_key": "fixture_ads_revenue",
                        "version": 1,
                        "name": "Fixture ads revenue",
                        "dataset": "public.fixture_metrics",
                        "components": {
                            "revenue": {"aggregation": "sum", "column": "revenue_usd"}
                        },
                        "formula": "revenue",
                        "unit": "USD",
                        "currency": "USD",
                        "timezone": "UTC",
                        "grain": ["dt", "country", "platform"],
                        "allowed_dimensions": ["country", "platform"],
                        "aggregation_kind": "sum",
                        "freshness": {"date_column": "dt", "completeness_source": "fixture"},
                        "driver_decomposition": {"impressions_metric": "fixture_impressions"},
                    }
                ),
                _metric(
                    {
                        "metric_key": "fixture_impressions",
                        "version": 1,
                        "name": "Fixture impressions",
                        "dataset": "public.fixture_metrics",
                        "components": {
                            "impressions": {"aggregation": "sum", "column": "impressions"}
                        },
                        "formula": "impressions",
                        "unit": "count",
                        "timezone": "UTC",
                        "grain": ["dt", "country", "platform"],
                        "allowed_dimensions": ["country", "platform"],
                        "aggregation_kind": "sum",
                        "freshness": {"date_column": "dt", "completeness_source": "fixture"},
                    }
                ),
            ],
        )
    analysis_id = _submit_analysis(
        admin_client,
        key="analysis-drivers-1",
        question="Why did fixture ads revenue change by country?",
        context={
            "metric_key": "fixture_ads_revenue",
            "baseline_start": "2026-09-01",
            "baseline_end": "2026-09-02",
            "current_start": "2026-09-07" if filters else "2026-09-09",
            "current_end": "2026-09-11",
            "dimensions": ["country"],
            "filters": filters,
            "data_complete": True,
        },
    )
    detail = _run_analysis_until_settled(admin_client, analysis_id)
    assert detail["status"] == "COMPLETED", detail.get("state", {}).get("last_error")
    step_keys = [step["key"] for step in detail["steps"]]
    assert step_keys == ["baseline_0", "baseline_drivers_0", "current_0", "current_drivers_0"]
    assert any(step["kind"] == "driver_decomposition" for step in detail["plan"]["steps"])
    assert detail["budget"]["queries"] == 4

    evidence = admin_client.get(f"/api/v1/analyses/{analysis_id}/evidence")
    assert evidence.status_code == 200, evidence.text
    kinds = {item["kind"] for item in evidence.json()["calculations"]}
    assert kinds == {"period_comparison", "driver_decomposition"}
    drivers = next(
        item
        for item in evidence.json()["calculations"]
        if item["kind"] == "driver_decomposition"
    )
    assert drivers["status"] == "ok"
    if filters:
        import psycopg
        from tests.helpers import source_dsn

        country = detail["state"]["observations"]["target"]["key"][0]
        with psycopg.connect(source_dsn(integration_env["source_url"])) as conn:
            for period, start, end in (("baseline", "2026-09-01", "2026-09-02"),
                                       ("current", "2026-09-07", "2026-09-11")):
                expected = conn.execute(
                    "SELECT SUM(impressions) FROM fixture_metrics WHERE platform = %s "
                    "AND country = %s AND dt >= %s AND dt < %s", ("android", country, start, end)
                ).fetchone()[0]
                assert Decimal(drivers[f"impressions_{period}"]) == expected
        companions = [q for q in detail["state"]["queries"] if q["role"] == "driver_impressions"]
        assert len(companions) == 2
        assert all(q["filters"] == {"country": country, "platform": "android"} for q in companions)
    residual = abs(
        Decimal(str(drivers["impression_effect"]))
        + Decimal(str(drivers["ecpm_effect"]))
        - Decimal(str(drivers["delta"]))
    )
    assert residual <= EFFECT_TOLERANCE

    report = admin_client.get(f"/api/v1/analyses/{analysis_id}/report").json()
    driver_claim = next(claim for claim in report["claims"] if claim["id"] == "claim-3")
    assert driver_claim["calculation_id"] == drivers["id"]
    assert driver_claim["value_pointer"] in {"/impression_effect", "/ecpm_effect"}
    assert drivers["impressions_metric"] == "fixture_impressions"
    assert all(claim["query_ids"] for claim in report["claims"])


DRIFT_DDL = """
DROP TABLE IF EXISTS public.drift_probe;
CREATE TABLE public.drift_probe (
  dt date NOT NULL,
  country text NOT NULL,
  revenue_usd numeric(20,6) NOT NULL,
  legacy_dim text NOT NULL
);
INSERT INTO public.drift_probe (dt, country, revenue_usd, legacy_dim)
SELECT
  DATE '2026-09-01' + (gs % 4),
  CASE WHEN gs % 2 = 0 THEN 'US' ELSE 'DE' END,
  ((gs % 501)::numeric / 4)::numeric(20,6),
  'legacy-' || (gs % 3)
FROM generate_series(1, 800) AS gs;
"""


def _source_execute(source_url: str, sql: str) -> None:
    import psycopg

    from tests.helpers import source_dsn

    with psycopg.connect(source_dsn(source_url)) as conn:
        conn.execute(sql)
        conn.commit()


def test_analysis_repairs_a_dropped_dimension_within_budget(admin_client, integration_env):
    """Schema drift: the registered snapshot still has the column, the source
    does not. The analysis drops that dimension, says so, and still answers."""
    setup = setup_datasource_and_grants(
        admin_client, integration_env["source_url"], grant_roles=["admin"]
    )
    _source_execute(integration_env["source_url"], DRIFT_DDL)
    refresh = admin_client.post(
        f"/api/v1/admin/datasources/{setup.datasource_id}/catalog-refresh",
        json={"schemas": ["public"]},
    )
    assert refresh.status_code == 200, refresh.text
    probe_id = next(
        item["id"] for item in refresh.json()["items"] if item["object_name"] == "drift_probe"
    )
    role_id = next(
        role["id"]
        for role in admin_client.get("/api/v1/admin/roles").json()
        if role["name"] == "admin"
    )
    for action in ("discover", "query"):
        granted = admin_client.post(
            "/api/v1/admin/grants",
            json={"role_id": role_id, "dataset_id": probe_id, "action": action},
        )
        assert granted.status_code == 201, granted.text
    with session_scope() as session:
        sync_metric_definitions(
            session,
            [
                _metric(
                    {
                        "metric_key": "fixture_drift_revenue",
                        "version": 1,
                        "name": "Fixture drift revenue",
                        "dataset": "public.drift_probe",
                        "components": {
                            "revenue": {"aggregation": "sum", "column": "revenue_usd"}
                        },
                        "formula": "revenue",
                        "unit": "USD",
                        "currency": "USD",
                        "timezone": "UTC",
                        "grain": ["dt", "country", "legacy_dim"],
                        "allowed_dimensions": ["country", "legacy_dim"],
                        "aggregation_kind": "sum",
                        "freshness": {"date_column": "dt", "completeness_source": "fixture"},
                    }
                )
            ],
        )
    try:
        analysis_id = _submit_analysis(
            admin_client,
            key="analysis-repair-1",
            question="Did drift revenue change by legacy dimension?",
            context={
                "metric_key": "fixture_drift_revenue",
                "baseline_start": "2026-09-01",
                "baseline_end": "2026-09-02",
                "current_start": "2026-09-03",
                "current_end": "2026-09-04",
                "dimensions": ["legacy_dim"],
                "filters": {},
                "data_complete": True,
            },
        )
        # Prepare first (the two queries must exist), then let the source drift:
        # this is the window between submission and execution that the executor
        # re-validation is there to catch.
        settings = get_settings()
        with session_scope() as session:
            claim = queue_repo.claim_next_analysis(
                session, worker_id="repair-prep", settings=settings
            )
        with session_scope() as session:
            analysis_runner.execute_claim(session, claim=claim, settings=settings)
        _source_execute(
            integration_env["source_url"], "ALTER TABLE public.drift_probe DROP COLUMN legacy_dim"
        )
        detail = _run_analysis_until_settled(admin_client, analysis_id)
        assert detail["status"] == "COMPLETED", detail.get("state", {}).get("last_error")
        repairs = detail["state"]["repairs"]
        applied = [item for item in repairs if item["applied"]]
        assert [item["dropped_dimension"] for item in applied] == ["legacy_dim"]
        assert len(applied[0]["replacement_query_ids"]) == 2
        assert detail["budget"]["sql_repairs"] == 1
        assert detail["budget"]["queries"] == 4
        statuses = {step["key"]: step["status"] for step in detail["steps"]}
        assert statuses["baseline_0"] == "SKIPPED"
        repaired_steps = [status for key, status in statuses.items() if key.startswith("baseline_repair_")]
        assert repaired_steps == ["SUCCEEDED"]
        report = admin_client.get(f"/api/v1/analyses/{analysis_id}/report").json()
        assert report["status"] == "COMPLETED"
        assert any("丢弃列 legacy_dim" in item for item in report["limitations"])
        assert report["claims"][0]["query_ids"]
    finally:
        _source_execute(integration_env["source_url"], "DROP TABLE IF EXISTS public.drift_probe")


def test_chart_artifact_reads_and_drills_down(admin_client, integration_env, monkeypatch):
    """The report's chart is readable, permission-checked and drillable (M6)."""
    setup_datasource_and_grants(
        admin_client, integration_env["source_url"], grant_roles=["admin"]
    )
    with session_scope() as session:
        sync_metric_definitions(
            session,
            [
                _metric(
                    {
                        "metric_key": "fixture_ads_revenue",
                        "version": 1,
                        "name": "Fixture ads revenue",
                        "dataset": "public.fixture_metrics",
                        "components": {
                            "revenue": {"aggregation": "sum", "column": "revenue_usd"}
                        },
                        "formula": "revenue",
                        "unit": "USD",
                        "currency": "USD",
                        "timezone": "UTC",
                        "grain": ["dt", "country", "platform"],
                        "allowed_dimensions": ["country", "platform"],
                        "aggregation_kind": "sum",
                        "freshness": {"date_column": "dt", "completeness_source": "fixture"},
                    }
                )
            ],
        )
    analysis_id = _submit_analysis(
        admin_client,
        key="analysis-chart-1",
        question="Which country moved fixture ads revenue?",
        context={
            "metric_key": "fixture_ads_revenue",
            "baseline_start": "2026-09-01",
            "baseline_end": "2026-09-02",
            "current_start": "2026-09-09",
            "current_end": "2026-09-11",
            "dimensions": ["country", "platform"],
            "filters": {},
            "data_complete": True,
        },
    )
    detail = _run_analysis_until_settled(admin_client, analysis_id)
    assert detail["status"] == "COMPLETED", detail.get("state", {}).get("last_error")
    report = admin_client.get(f"/api/v1/analyses/{analysis_id}/report").json()
    assert len(report["chart_ids"]) == 1
    chart_id = report["chart_ids"][0]

    chart = admin_client.get(f"/api/v1/charts/{chart_id}")
    assert chart.status_code == 200, chart.text
    body = chart.json()
    assert body["spec"]["kind"] == "bar"
    assert body["spec"]["data_ref"]["id"] == next(
        item["id"]
        for item in admin_client.get(f"/api/v1/analyses/{analysis_id}/evidence").json()[
            "calculations"
        ]
        if item["kind"] == "period_comparison"
    )
    assert body["total_points"] >= 1
    assert body["spec"]["evidence_ids"], "chart must keep the evidence ids"
    top = body["data"][0]
    assert top["dimension_values"][0] in {"US", "DE"}

    bounded = admin_client.get(f"/api/v1/charts/{chart_id}", params={"limit": 1})
    assert bounded.status_code == 200
    assert len(bounded.json()["data"]) == 1

    monkeypatch.setattr(get_settings(), "agent_max_queries", 1)
    monkeypatch.setattr(get_settings(), "agent_max_wall_seconds", 10)
    drilled = admin_client.post(
        f"/api/v1/charts/{chart_id}/drilldown",
        json={"dimension": "country", "value": top["dimension_values"][0], "period": "current"},
    )
    assert drilled.status_code == 202, drilled.text
    child_id = drilled.json()["analysis_id"]
    assert drilled.json()["parent_id"] == analysis_id
    child = admin_client.get(f"/api/v1/analyses/{child_id}").json()
    assert child["parent_id"] == analysis_id
    assert child["budget"]["max_queries"] == 1
    assert child["budget"]["max_wall_seconds"] == 10
    assert child["context"]["filters"]["country"] == top["dimension_values"][0]
    assert child["context"]["dimensions"] == ["platform"]

    refused = admin_client.post(
        f"/api/v1/charts/{chart_id}/drilldown",
        json={"dimension": "revenue_usd", "value": "1", "period": "current"},
    )
    assert refused.status_code == 422, refused.text


def test_metric_registry_exposes_its_declared_caveats(admin_client):
    """The metric YAML's `notes` must reach the API, not stop at the registry.

    The Ask screen shows them as the metric's 口径说明; without the passthrough
    the UI silently renders nothing for metrics that declare a caveat (for
    example "禁止 AVG(每日或各组 eCPM)").
    """
    from app.metrics.registry import load_metric_definitions, sync_metric_definitions

    declared = {
        definition.metric_key: definition.notes
        for definition in load_metric_definitions(Path(__file__).resolve().parents[3] / "metadata")
    }
    with session_scope() as session:
        sync_metric_definitions(session, list(load_metric_definitions(Path(__file__).resolve().parents[3] / "metadata")))

    response = admin_client.get("/api/v1/metrics")
    assert response.status_code == 200, response.text
    served = {item["metric_key"]: item.get("notes") for item in response.json()["items"]}
    with_notes = {key: note for key, note in declared.items() if note}
    assert with_notes, "the shipped metric definitions declare at least one caveat"
    for key, note in with_notes.items():
        assert served.get(key) == note, f"metric {key} served notes {served.get(key)!r}, declared {note!r}"
