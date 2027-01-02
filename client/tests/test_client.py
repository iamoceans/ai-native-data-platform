"""Behavioural tests for the Oceanus client against the stub API."""

from __future__ import annotations

import time
import unittest
from datetime import timedelta

from oceanus_client import OceanusClient
from oceanus_client.errors import (
    ApiError,
    ConfigError,
    OceanusError,
    QueryFailed,
    TableNotFound,
    WaitTimeout,
)
from oceanus_client.models import QUERY_TERMINAL
from oceanus_client.timeutil import iso, utcnow

from tests.fake_api import DS_A, DS_B, DS_C, FakeOceanus


class ClientTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOceanus().start()
        self.addCleanup(self.fake.stop)
        self.client = OceanusClient(
            self.fake.base_url, max_attempts=1, retry_backoff=0.0, timeout=10.0
        )
        self.client.login("admin", "pw")
        self.addCleanup(self.client.close)

    def posts(self):
        return [item for item in self.fake.requests if item["method"] == "POST"]

    # -- auth ------------------------------------------------------------
    def test_login_and_me(self) -> None:
        profile = self.client.me(refresh=True)
        self.assertEqual(profile.username, "admin")
        self.assertIn("admin.manage", profile.capabilities)
        self.assertEqual(self.client.session_token(), "session-test-token")
        self.assertEqual(self.client.csrf_token, "csrf-test-token")

    def test_missing_csrf_is_refused_locally(self) -> None:
        client = OceanusClient(
            self.fake.base_url,
            session_token="session-test-token",
            max_attempts=1,
            retry_backoff=0.0,
        )
        with self.assertRaises(ConfigError):
            client.queries.submit("select 1", datasource="pg_demo")

    def test_bad_csrf_is_refused_by_the_server(self) -> None:
        client = OceanusClient(
            self.fake.base_url,
            session_token="session-test-token",
            csrf_token="wrong",
            max_attempts=1,
            retry_backoff=0.0,
        )
        with self.assertRaises(ApiError) as caught:
            client.queries.submit("select 1", datasource="pg_demo")
        self.assertEqual(caught.exception.code, "CSRF_INVALID")
        self.assertEqual(caught.exception.status, 403)

    # -- catalog ---------------------------------------------------------
    def test_tables_page_through_the_catalog(self) -> None:
        tables = self.client.tables()
        self.assertEqual(len(tables), 4)
        self.assertEqual(
            sorted(item.qualified_name for item in tables),
            ["analytics.dim_user", "public.ads_revenue_daily", "public.dim_user", "public.fact_orders"],
        )
        self.assertEqual(len(self.client.tables(limit=2)), 2)

    def test_resolve_prefers_exact_then_schema(self) -> None:
        table = self.client.catalog.resolve("ads_revenue_daily")
        self.assertEqual(table.id, DS_A)
        self.assertEqual(table.qualified_name, "public.ads_revenue_daily")

        with self.assertRaises(TableNotFound) as caught:
            self.client.catalog.resolve("dim_user")
        self.assertEqual(len(caught.exception.candidates), 2)

        narrowed = self.client.catalog.resolve("dim_user", schema="analytics")
        self.assertEqual(narrowed.id, DS_C)

        qualified = self.client.catalog.resolve("public.fact_orders")
        self.assertEqual(qualified.id, DS_B)
        self.assertEqual(qualified.qualified_name, "public.fact_orders")

        with self.assertRaises(TableNotFound):
            self.client.catalog.get("not-a-uuid")

    def test_lineage_for_a_table(self) -> None:
        lineage = self.client.lineage("ads_revenue_daily", depth=2)
        self.assertEqual(lineage.status, "available")
        self.assertEqual(lineage.direction, "upstream")
        self.assertEqual(lineage.depth, 2)
        self.assertEqual(len(lineage.nodes), 2)
        lineage_requests = [item for item in self.fake.requests if item["path"].endswith("/lineage")]
        self.assertEqual(lineage_requests[-1]["query"], {"direction": "upstream", "depth": "2"})
        self.assertEqual(lineage.edges[0]["label"], "declared_by_demo_pipeline")
        self.assertEqual(
            lineage.name_by_urn("urn:li:dataset:(demo.fact_orders,PROD)"), "public.fact_orders"
        )

    def test_missing_dataset_reports_the_envelope(self) -> None:
        with self.assertRaises(ApiError) as caught:
            self.client.catalog.get("00000000-0000-4000-8000-000000000000")
        error = caught.exception
        self.assertTrue(error.is_not_found)
        self.assertEqual(error.code, "NOT_FOUND")
        self.assertTrue(error.request_id)

    # -- queries ---------------------------------------------------------
    def test_sql_run_polls_and_pages_rows(self) -> None:
        started = time.monotonic()
        result = self.client.queries.run(
            "select * from ads_revenue_daily",
            datasource="pg_demo",
            page_limit=2,
            poll_interval=0.01,
            timeout=10,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(result.status, "SUCCEEDED")
        self.assertEqual(len(result), 3)
        self.assertEqual(result.pages, 2)
        self.assertEqual(result.names, ["id", "name", "amount"])
        self.assertEqual(result.rows[0], [1, "alpha", 10.5])
        self.assertLess(elapsed, 5)

    def test_sql_failure_raises_query_failed(self) -> None:
        with self.assertRaises(QueryFailed) as caught:
            self.client.queries.run(
                "select * from missing_table -- fail",
                datasource="pg_demo",
                poll_interval=0.01,
                timeout=10,
            )
        self.assertEqual(caught.exception.status, "FAILED")
        self.assertEqual(caught.exception.code, "DATABASE_ERROR")

    def test_wait_timeout(self) -> None:
        handle = self.client.queries.submit("select pg_sleep(60) -- hang", datasource="pg_demo")
        with self.assertRaises(WaitTimeout):
            self.client.queries.wait(handle.query_id, timeout=0.15, poll_interval=0.02)

    def test_idempotent_submission_replays(self) -> None:
        first = self.client.queries.submit("select 1", datasource="pg_demo", idempotency_key="fixed-key")
        second = self.client.queries.submit("select 1", datasource="pg_demo", idempotency_key="fixed-key")
        self.assertEqual(first.query_id, second.query_id)
        submissions = [item for item in self.posts() if item["path"] == "/queries"]
        self.assertEqual(len(submissions), 2)  # both sent; the server replayed
        keys = [item["headers"].get("idempotency-key") for item in submissions]
        self.assertEqual(keys, ["fixed-key", "fixed-key"])

    def test_datasource_resolution_by_name_and_kind(self) -> None:
        self.assertEqual(self.client.catalog.datasource("pg_demo")["id"], self.fake.datasources[0]["id"])
        self.assertEqual(self.client.catalog.datasource("mysql")["name"], "mysql_demo")
        with self.assertRaises(ConfigError):
            self.client.catalog.datasource("nope")

    # -- tasks -----------------------------------------------------------
    def test_list_filters_by_created_window(self) -> None:
        since = utcnow() - timedelta(hours=2)
        tasks = self.client.tasks.list(kind="all", since=since, until=utcnow() + timedelta(minutes=1))
        ids = {task.id for task in tasks}
        self.assertIn("a-done", ids)
        self.assertIn("a-queued", ids)
        self.assertIn("q-live", ids)
        self.assertNotIn("a-old", ids)
        self.assertNotIn("q-done", ids)
        for task in tasks:
            self.assertGreaterEqual(task.created_at, since)

    def test_scheduling_snapshot(self) -> None:
        snapshot = self.client.tasks.scheduling(scan=200)
        self.assertEqual(snapshot.server["status"], "ok")
        self.assertEqual(snapshot.server["checks"]["queries_queued"], "2")
        queued_ids = [slot.task.id for slot in snapshot.queued]
        running_ids = [slot.task.id for slot in snapshot.running]
        waiting_ids = [slot.task.id for slot in snapshot.waiting]
        self.assertEqual(queued_ids, ["a-queued"])
        self.assertIn("q-live", running_ids)
        self.assertIn("a-open", running_ids)
        self.assertEqual(waiting_ids, ["a-wait"])
        self.assertEqual(snapshot.counts["query"]["RUNNING"], 1)
        self.assertEqual(snapshot.queued[0].position, 1)
        self.assertTrue(snapshot.notes)

    def test_get_auto_detects_task_kind(self) -> None:
        self.assertEqual(self.client.tasks.get("q-done").kind, "query")
        self.assertEqual(self.client.tasks.get("a-done").kind, "analysis")

    def test_rerun_analysis_uses_the_dedicated_endpoint(self) -> None:
        task = self.client.tasks.get("a-done", "analysis")
        created = self.client.tasks.rerun(task)
        self.assertEqual(created.kind, "analysis")
        self.assertNotEqual(created.id, "a-done")
        rerun_posts = [item for item in self.posts() if item["path"].endswith("/rerun")]
        self.assertEqual(len(rerun_posts), 1)
        self.assertTrue(rerun_posts[0]["headers"].get("idempotency-key"))

    def test_rerun_query_resubmits_recorded_sql(self) -> None:
        task = self.client.tasks.get("q-done", "query")
        created = self.client.tasks.rerun(task, parameters={"day": "2026-11-01"})
        self.assertEqual(created.kind, "query")
        self.assertNotEqual(created.id, "q-done")
        self.assertEqual(created.payload["sql"], "select 1 as ok")
        self.assertEqual(created.payload["parameters"], {"day": "2026-11-01"})

    def test_rerun_requires_a_settled_task(self) -> None:
        task = self.client.tasks.get("q-live", "query")
        with self.assertRaises(ConfigError):
            self.client.tasks.rerun(task)

    def test_modify_window_cancels_only_live_tasks(self) -> None:
        report = self.client.tasks.modify_window(
            utcnow() - timedelta(minutes=10),
            utcnow(),
            action="cancel",
            limit=50,
        )
        self.assertGreaterEqual(report.matched, 2)
        self.assertGreaterEqual(report.applied, 1)
        cancelled = {
            item.task.id for item in report.items if item.outcome == "applied"
        }
        self.assertIn("q-live", cancelled)
        self.assertIn("a-queued", cancelled)
        self.assertEqual(self.fake.queries["q-live"]["status"], "CANCELLED")
        self.assertEqual(self.fake.analyses["a-queued"]["status"], "CANCELLED")

    def test_modify_window_dry_run_makes_no_writes(self) -> None:
        before = len(self.posts())
        report = self.client.tasks.modify_window(
            utcnow() - timedelta(minutes=10), utcnow(), action="cancel", dry_run=True
        )
        self.assertTrue(report.dry_run)
        self.assertTrue(all(item.outcome == "planned" for item in report.items))
        self.assertEqual(len(self.posts()), before)

    def test_modify_window_reruns_settled_tasks_in_window(self) -> None:
        report = self.client.tasks.modify_window(
            utcnow() - timedelta(hours=2), utcnow(), action="rerun"
        )
        applied = [item for item in report.items if item.outcome == "applied"]
        self.assertTrue(applied)
        self.assertTrue(all(item.task.terminal for item in applied))
        skipped = [item for item in report.items if item.outcome == "skipped"]
        self.assertTrue(all(item.task.active for item in skipped))
        self.assertEqual(report.failed, 0)

    def test_retime_rewrites_the_analysis_window(self) -> None:
        created = self.client.tasks.retime(
            "a-done",
            current_start="2026-11-05",
            current_end="2026-11-12",
            baseline_start="2026-10-07",
            baseline_end="2026-10-14",
            question="same question, new window",
        )
        record = self.fake.analyses[created.id]
        self.assertEqual(record["context"]["current_start"], "2026-11-05")
        self.assertEqual(record["context"]["current_end"], "2026-11-12")
        self.assertEqual(record["context"]["baseline_start"], "2026-10-07")
        self.assertEqual(record["context"]["completeness"], "unknown")
        self.assertFalse(record["context"]["data_complete"])
        self.assertEqual(record["parent_id"], "a-done")
        self.assertEqual(record["question"], "same question, new window")

    def test_retime_drops_unknown_context_fields(self) -> None:
        self.fake.analyses["a-done"]["context"]["legacy_scope_field"] = "old"
        created = self.client.tasks.retime(
            "a-done", current_start="2026-11-05", current_end="2026-11-12"
        )
        context = self.fake.analyses[created.id]["context"]
        self.assertNotIn("legacy_scope_field", context)
        self.assertEqual(context["current_start"], "2026-11-05")

    def test_small_scan_and_mixed_window_respect_global_order(self) -> None:
        now = utcnow()
        self.fake.analyses["latest"] = self.fake._analysis(
            "latest", "EXECUTING", now, session_id="s-2"
        )
        scan = self.client.tasks.scan_detail(scan=1)
        self.assertEqual(scan.scanned, 2)
        self.assertTrue(scan.truncated)
        self.assertEqual([task.kind for task in scan.tasks], ["analysis", "query"])
        report = self.client.tasks.modify_window(
            now - timedelta(days=1), now, action="cancel", limit=1, dry_run=True
        )
        self.assertEqual([item.task.id for item in report.items], ["latest"])
        self.assertTrue(report.limit_reached)
        self.assertFalse(report.truncated)
        self.assertEqual(report.items[0].outcome, "planned")

    def test_modify_limit_is_a_deliberate_cap(self) -> None:
        outcome = self.client.tasks.scan_detail(
            since=utcnow() - timedelta(days=1), until=utcnow(), limit=1
        )
        self.assertEqual(len(outcome.tasks), 1)
        self.assertTrue(outcome.limit_reached)
        self.assertFalse(outcome.truncated)

        report = self.client.tasks.modify_window(
            utcnow() - timedelta(days=1), utcnow(), action="cancel", dry_run=True, limit=1
        )
        self.assertEqual(report.matched, 1)
        self.assertTrue(report.limit_reached)
        self.assertFalse(report.truncated)

    def test_cancel_query_and_analysis(self) -> None:
        query = self.client.tasks.cancel("q-live")
        self.assertEqual(query.status, "CANCELLED")
        analysis = self.client.tasks.cancel("a-open")
        self.assertEqual(analysis.status, "CANCELLED")

    def test_limit_bounds_are_validated_locally(self) -> None:
        with self.assertRaises(ConfigError):
            self.client.queries.submit("select 1", datasource="pg_demo", limits={"max_rows": 200000})
        with self.assertRaises(ConfigError):
            self.client.queries.submit(
                "select 1", datasource="pg_demo", limits={"timeout_seconds": 7200}
            )

    def test_expired_result_maps_to_query_failed(self) -> None:
        handle = self.client.queries.submit("select 1 as ok -- expire", datasource="pg_demo")
        self.client.queries.wait(handle.query_id, poll_interval=0.01, timeout=10)
        with self.assertRaises(QueryFailed) as caught:
            self.client.queries.results(handle.query_id)
        self.assertEqual(caught.exception.code, "RESULT_EXPIRED")
        self.assertEqual(caught.exception.status, "EXPIRED")

    def test_row_cap_only_warns_when_rows_were_dropped(self) -> None:
        whole = self.client.queries.run(
            "select 1", datasource="pg_demo", max_rows=3, poll_interval=0.01
        )
        self.assertEqual(len(whole), 3)
        self.assertFalse(any("CLIENT_ROW_CAP" in warning for warning in whole.warnings))

        capped = self.client.queries.run(
            "select 1", datasource="pg_demo", max_rows=2, poll_interval=0.01
        )
        self.assertEqual(len(capped), 2)
        self.assertTrue(any("CLIENT_ROW_CAP" in warning for warning in capped.warnings))

    def test_pagination_cursor_loop_is_detected(self) -> None:
        with self.assertRaises(OceanusError):
            self.client.catalog.list(q="loop")

    def test_scan_reports_partial_coverage(self) -> None:
        for index in range(130):
            query_id = f"q-bulk-{index}"
            self.fake.queries[query_id] = self.fake._query(
                query_id, "SUCCEEDED", utcnow() - timedelta(hours=5), sql="select 1"
            )
        tasks, scanned, truncated = self.client.tasks.scan(kind="query", scan=100)
        self.assertEqual(len(tasks), 100)
        self.assertEqual(scanned, 100)
        self.assertTrue(truncated)

        combined, _, _ = self.client.tasks.scan(scan=100)
        self.assertIn("a-done", {task.id for task in combined})

        report = self.client.tasks.modify_window(
            utcnow() - timedelta(days=1),
            utcnow(),
            action="cancel",
            kind="query",
            scan=100,
            dry_run=True,
        )
        self.assertTrue(report.truncated)
        self.assertEqual(report.scanned, 100)

    def test_modify_cancel_does_not_report_a_new_task_id(self) -> None:
        report = self.client.tasks.modify_window(
            utcnow() - timedelta(minutes=10), utcnow(), action="cancel"
        )
        applied = [item for item in report.items if item.outcome == "applied"]
        self.assertTrue(applied)
        self.assertTrue(all(item.new_task_id is None for item in applied))
        self.assertFalse(report.truncated)

    def test_retime_requires_a_settled_analysis(self) -> None:
        with self.assertRaises(ConfigError):
            self.client.tasks.retime(
                "a-open", current_start="2026-11-05", current_end="2026-11-12"
            )

    def test_retime_can_mark_the_window_complete(self) -> None:
        created = self.client.tasks.retime(
            "a-done",
            current_start="2026-11-05",
            current_end="2026-11-12",
            completeness="complete",
        )
        context = self.fake.analyses[created.id]["context"]
        self.assertEqual(context["completeness"], "complete")
        self.assertTrue(context["data_complete"])

    def test_surfaces_session_busy_conflict(self) -> None:
        self.client.tasks.rerun("a-done")  # active child in s-1
        with self.assertRaises(ApiError) as caught:
            self.client.tasks.retime(
                "a-done", current_start="2026-11-05", current_end="2026-11-12"
            )
        self.assertEqual(caught.exception.code, "CONFLICT")
        self.assertEqual(caught.exception.details.get("status"), "CREATED")

    def test_query_statuses_are_terminal(self) -> None:
        task = self.client.tasks.get("q-done", "query")
        self.assertTrue(task.terminal)
        self.assertIn(task.status, QUERY_TERMINAL)
        self.assertTrue(iso(task.created_at).endswith("Z"))


if __name__ == "__main__":
    unittest.main()
