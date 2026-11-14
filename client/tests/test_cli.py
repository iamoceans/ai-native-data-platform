"""End-to-end tests for the 'oceanus' CLI against the stub API."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from oceanus_client.cli import main
from oceanus_client.timeutil import utcnow

from tests.fake_api import FakeOceanus


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeOceanus().start()
        self.addCleanup(self.fake.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = str(Path(self.tmp.name) / "credentials.json")
        os.environ["OCEANUS_TEST_PASSWORD"] = "pw"
        self.addCleanup(os.environ.pop, "OCEANUS_TEST_PASSWORD", None)

    def run_cli(self, *argv):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def login(self):
        code, out, err = self.run_cli(
            "login",
            "--url",
            self.fake.base_url,
            "--username",
            "admin",
            "--password-env",
            "OCEANUS_TEST_PASSWORD",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("logged in", out)
        data = json.loads(Path(self.config).read_text(encoding="utf-8"))
        self.assertTrue(data["profiles"][self.fake.base_url]["session_token"])

    def test_login_logout_whoami(self) -> None:
        self.login()
        code, out, err = self.run_cli("whoami", "--config", self.config, "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["username"], "admin")

        code, out, err = self.run_cli("logout", "--config", self.config)
        self.assertEqual(code, 0, err)
        stored = json.loads(Path(self.config).read_text(encoding="utf-8"))
        self.assertNotIn(self.fake.base_url, stored["profiles"])

    def test_tables_json(self) -> None:
        self.login()
        code, out, err = self.run_cli("tables", "--config", self.config, "--json")
        self.assertEqual(code, 0, err)
        rows = json.loads(out)
        self.assertEqual(len(rows), 4)
        self.assertIn("public.ads_revenue_daily", [row["table"] for row in rows])

    def test_lineage_text(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "lineage", "ads_revenue_daily", "--depth", "2", "--config", self.config
        )
        self.assertEqual(code, 0, err)
        self.assertIn("public.fact_orders", out)
        self.assertIn("declared_by_demo_pipeline", out)

    def test_unknown_table_exits_not_found(self) -> None:
        self.login()
        code, out, err = self.run_cli("lineage", "no_such_table", "--config", self.config)
        self.assertEqual(code, 4)
        self.assertIn("not found", err)

    def test_sql_json_and_csv(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "sql",
            "select * from ads_revenue_daily",
            "--datasource",
            "pg_demo",
            "--format",
            "json",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "SUCCEEDED")
        self.assertEqual(len(payload["rows"]), 3)

        target = Path(self.tmp.name) / "rows.csv"
        code, out, err = self.run_cli(
            "sql",
            "select * from ads_revenue_daily",
            "--datasource",
            "pg_demo",
            "--format",
            "csv",
            "--out",
            str(target),
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        lines = target.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(lines[0], "id,name,amount")
        self.assertEqual(len(lines), 4)

    def test_jobs_list_and_scheduling(self) -> None:
        self.login()
        code, out, err = self.run_cli("jobs", "list", "--config", self.config, "--json")
        self.assertEqual(code, 0, err)
        tasks = json.loads(out)
        self.assertTrue(any(task["kind"] == "analysis" for task in tasks))

        code, out, err = self.run_cli("jobs", "scheduling", "--config", self.config, "--json")
        self.assertEqual(code, 0, err)
        snapshot = json.loads(out)
        self.assertEqual(snapshot["server"]["status"], "ok")
        self.assertTrue(snapshot["queued"])

    def test_modify_requires_yes_without_tty(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "jobs",
            "modify",
            "--since",
            "2026-01-01T00:00:00Z",
            "--until",
            "2026-12-31T00:00:00Z",
            "--action",
            "cancel",
            "--config",
            self.config,
        )
        self.assertEqual(code, 2)
        self.assertIn("--yes", err)

    def test_modify_dry_run(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "jobs",
            "modify",
            "--since",
            "-2h",
            "--until",
            "now",
            "--action",
            "cancel",
            "--dry-run",
            "--json",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(report["dry_run"])
        outcomes = {item["outcome"] for item in report["items"]}
        self.assertTrue(outcomes <= {"planned", "skipped"})
        self.assertIn("planned", outcomes)

    def test_retime_and_rerun(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "jobs",
            "rerun",
            "a-done",
            "--json",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["kind"], "analysis")

        code, out, err = self.run_cli(
            "jobs",
            "retime",
            "a-old",
            "--current-start",
            "2026-11-05",
            "--current-end",
            "2026-11-12",
            "--completeness",
            "complete",
            "--json",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["kind"], "analysis")

    def test_datasources_json(self) -> None:
        self.login()
        code, out, err = self.run_cli("datasources", "--json", "--config", self.config)
        self.assertEqual(code, 0, err)
        rows = json.loads(out)
        self.assertEqual({row["name"] for row in rows}, {"pg_demo", "mysql_demo"})

    def test_jobs_show_and_cancel(self) -> None:
        self.login()
        code, out, err = self.run_cli("jobs", "show", "q-done", "--json", "--config", self.config)
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["kind"], "query")
        self.assertEqual(payload["task"]["status"], "SUCCEEDED")

        code, out, err = self.run_cli("jobs", "show", "a-done", "--json", "--config", self.config)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["kind"], "analysis")

        code, out, err = self.run_cli("jobs", "cancel", "q-live", "--json", "--config", self.config)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["status"], "CANCELLED")

    def test_sql_table_and_csv_stdout(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "sql",
            "select * from ads_revenue_daily",
            "--datasource",
            "pg_demo",
            "--format",
            "table",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("alpha", out)
        self.assertIn("amount", out)
        self.assertIn("3 row(s) shown", out)

        code, out, err = self.run_cli(
            "sql",
            "select * from ads_revenue_daily",
            "--datasource",
            "pg_demo",
            "--format",
            "csv",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        lines = out.strip().splitlines()
        self.assertEqual(lines[0], "id,name,amount")
        self.assertEqual(len(lines), 4)

    def test_sql_parameters_reach_the_wire(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "sql",
            "select 1",
            "--datasource",
            "pg_demo",
            "--param",
            "day=2026-11-01",
            "--format",
            "json",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        submissions = [
            item for item in self.fake.requests if item["method"] == "POST" and item["path"] == "/queries"
        ]
        self.assertEqual(submissions[-1]["body"]["parameters"], {"day": "2026-11-01"})

    def test_modify_limit_is_not_a_partial_failure(self) -> None:
        self.login()
        code, out, err = self.run_cli(
            "jobs",
            "modify",
            "--since",
            "-1d",
            "--until",
            "now",
            "--action",
            "cancel",
            "--limit",
            "1",
            "--dry-run",
            "--json",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        self.assertTrue(report["limit_reached"])
        self.assertFalse(report["truncated"])

        code, out, err = self.run_cli(
            "jobs",
            "modify",
            "--since",
            "-1d",
            "--until",
            "now",
            "--action",
            "cancel",
            "--limit",
            "1",
            "--dry-run",
            "--config",
            self.config,
        )
        self.assertEqual(code, 0, err)
        self.assertIn("LIMITED", out)
        self.assertNotIn("PARTIAL", out)

    def test_modify_scan_budget_is_a_partial_failure(self) -> None:
        for index in range(130):
            query_id = f"q-bulk-{index}"
            self.fake.queries[query_id] = self.fake._query(
                query_id, "SUCCEEDED", utcnow() - timedelta(hours=5), sql="select 1"
            )
        self.login()
        code, out, err = self.run_cli(
            "jobs",
            "modify",
            "--since",
            "-1d",
            "--until",
            "now",
            "--kind",
            "query",
            "--scan",
            "100",
            "--action",
            "cancel",
            "--dry-run",
            "--json",
            "--config",
            self.config,
        )
        self.assertEqual(code, 1, err)
        self.assertTrue(json.loads(out)["truncated"])

        code, out, err = self.run_cli(
            "jobs",
            "modify",
            "--since",
            "-1d",
            "--until",
            "now",
            "--kind",
            "query",
            "--scan",
            "100",
            "--action",
            "cancel",
            "--dry-run",
            "--config",
            self.config,
        )
        self.assertEqual(code, 1, err)
        self.assertIn("PARTIAL", out)

    def test_auth_error_exit_code(self) -> None:
        os.environ["OCEANUS_SESSION_TOKEN"] = "stale"
        os.environ["OCEANUS_CSRF_TOKEN"] = "stale"
        self.addCleanup(os.environ.pop, "OCEANUS_SESSION_TOKEN", None)
        self.addCleanup(os.environ.pop, "OCEANUS_CSRF_TOKEN", None)
        code, out, err = self.run_cli("whoami", "--url", self.fake.base_url, "--config", self.config)
        self.assertEqual(code, 3)
        self.assertIn("UNAUTHENTICATED", err)


if __name__ == "__main__":
    unittest.main()
