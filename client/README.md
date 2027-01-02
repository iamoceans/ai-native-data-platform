# Oceanus client

A dependency-free Python client and CLI for the Oceanus governed data platform.
It talks to the same public API the web UI uses (session cookie + CSRF header),
so anything a person can do on the platform can be scripted:

| Workflow | CLI | Python |
|---|---|---|
| Query data | `oceanus sql "select ..." --datasource pg_demo` | `client.queries.run(...)` / `client.sql(...)` |
| Scheduling status | `oceanus jobs scheduling` | `client.tasks.scheduling()` |
| Rerun a task | `oceanus jobs rerun <id>` | `client.tasks.rerun(task)` |
| List tables | `oceanus tables` | `client.catalog.list()` |
| Table lineage | `oceanus lineage <table>` | `client.catalog.lineage_for(...)` |
| Mutate tasks in a time window | `oceanus jobs modify --since ... --until ... --action rerun / cancel` | `client.tasks.modify_window(...)` |

The client is licensed under [APACHE2.0NC-1.0](LICENSE). Previously granted
Apache-2.0 rights for earlier versions are unaffected.

Python 3.9+. No third-party runtime dependency (stdlib `urllib`, `http.cookiejar`,
`argparse`).

## 中文速览

```powershell
# 在仓库根目录运行，不安装包也可以（client/ 加进 PYTHONPATH）
$env:PYTHONPATH="client"

python -m oceanus_client login --url http://127.0.0.1:8000 --username admin
python -m oceanus_client tables --q revenue
python -m oceanus_client lineage ads_revenue_daily --depth 2
python -m oceanus_client sql "select * from ads_revenue_daily limit 20" --datasource pg_demo
python -m oceanus_client jobs scheduling
python -m oceanus_client jobs rerun <task-id>
python -m oceanus_client jobs modify --since -2h --until now --action cancel --dry-run
```

登录后会话与 CSRF 令牌写入 `~/.oceanus/credentials.json`（POSIX 下 chmod 0600；
Windows 上 `os.chmod` 只改只读位，文件依赖用户目录 ACL，不额外声称加固；只存令牌，
不存密码）；也可以只用环境变量。所有命令加 `--json` 输出机器可读结果。

## Install / run

The package is not published. Either put the source on the path:

```bash
export PYTHONPATH=client          # PowerShell: $env:PYTHONPATH="client"
python -m oceanus_client --help
```

or install it as an editable package and use the `oceanus` entry point:

```bash
pip install -e client
oceanus --help
```

## Authentication

Three ways, in order of precedence:

1. Environment (best for CI):
   `OCEANUS_BASE_URL`, `OCEANUS_SESSION_TOKEN`, `OCEANUS_CSRF_TOKEN`
   (optionally `OCEANUS_CONFIG` to move the credential file).
2. `oceanus login --username admin`: prints nothing secret; stores the HttpOnly
   session token and the CSRF token in `~/.oceanus/credentials.json` under the
   normalised base URL. On POSIX that file is chmod 0600; on Windows `os.chmod`
   only toggles the read-only bit, so the token relies on the ACL inherited from
   the user profile (no extra hardening is claimed there). The password is read
   from `OCEANUS_PASSWORD`, stdin (`--password-stdin`) or a TTY prompt.
3. In code: `OceanusClient(url).login(user, password)` or
   `OceanusClient(url, session_token=..., csrf_token=...)`.

The platform authenticates with a session cookie; write calls additionally need
`X-CSRF-Token`. The client sends both automatically and refuses to guess when a
write has no CSRF token. Sessions expire after the platform's configured TTL
(8 hours by default) - a later call fails with `UNAUTHENTICATED` and the CLI
exits 3, so run `oceanus login` again.

## CLI

```text
oceanus [--url URL] [--config PATH] [--timeout S] [--json] <command>

  login --username U [--password-stdin] [--password-env VAR]
  logout | whoami
  datasources
  tables    [--q TEXT] [--datasource NAME] [--schema S] [--domain D] [--limit N] [--all]
  lineage   TABLE [--direction upstream|downstream] [--depth 1|2] [--schema S]
  sql       SQL|- --datasource NAME [--param k=v ...] [--max-rows N]
                   [--query-timeout S] [--wait S] [--format table|csv|json] [--out FILE]
  jobs list       [--kind query|analysis|all] [--status S] [--since T] [--until T]
                  [--limit N] [--scan N]
  jobs scheduling [--kind ...] [--scan N]
  jobs show       ID [--kind auto|query|analysis]
  jobs rerun      ID [--param k=v ...] [--wait S]
  jobs cancel     ID
  jobs modify     --since T --until T [--action cancel|rerun] [--kind ...]
                  [--status S] [--limit N] [--param k=v ...] [--dry-run] [--yes]
  jobs retime     ID --current-start D --current-end D [--baseline-start D]
                  [--baseline-end D] [--question TEXT] [--completeness unknown|complete|incomplete]
                  [--wait S]
```

Time values accept ISO-8601 (`2026-11-14T06:00:00Z`, offset, or naive = UTC), a
date (`2026-11-14`), or a relative form (`-90m`, `-24h`, `-7d`, `now`,
`today`, `yesterday`). A date used as `--until` covers the whole day
(23:59:59.999999 UTC).

Examples:

```bash
# 1. query data, table output
oceanus sql "select channel, sum(amount) from ads_revenue_daily group by 1" --datasource pg_demo

# 2. what the scheduler is doing for me right now
oceanus jobs scheduling

# 3. rerun a settled analysis (new child task) and follow it
oceanus jobs rerun 6f1c... --wait 300

# 4. what tables exist, as JSON
oceanus tables --all --json

# 5. lineage (documented depth is 1 or 2)
oceanus lineage ads_revenue_daily --direction upstream --depth 2

# 6. change every task created in a window: preview, then apply
oceanus jobs modify --since -24h --until now --action rerun --dry-run
oceanus jobs modify --since 2026-11-13 --until 2026-11-14 --action cancel --yes
```

Exit codes: `0` ok, `1` API/transport/query failure, `2` usage,
`3` authentication, `4` not found / ambiguous table. `jobs modify` exits
`1` when any item failed **or when the --scan budget did not cover the whole
window** (see `truncated` below); a deliberate `--limit` is not a failure.

## Python

```python
from oceanus_client import OceanusClient

client = OceanusClient("http://127.0.0.1:8000")
profile = client.login("admin", "...")

# catalog
tables = client.tables(q="revenue", limit=50)
table = client.catalog.resolve("ads_revenue_daily")
columns = client.catalog.schema(table.id)
lineage = client.catalog.lineage(table.id, direction="upstream", depth=2)

# query data: submit, poll, page (rows are lists; columns carry names/types)
result = client.sql(
    "select * from ads_revenue_daily limit 100",
    datasource="pg_demo",
    max_rows=100,
)
print(result.names, len(result), result.truncated)
for row in result.dicts():
    ...

# scheduling view + rerun
snapshot = client.tasks.scheduling()
print(snapshot.server, snapshot.counts, [(s.position, s.task.id) for s in snapshot.queued])

task = client.tasks.get("6f1c...")
if task.terminal:
    child = client.tasks.rerun(task)

# mutate everything created inside a window
report = client.tasks.modify_window("-24h", "now", action="cancel", dry_run=True)
print(report.matched, report.applied, report.skipped, report.failed)

# rewrite an analysis date window and submit it as a child task
client.tasks.retime(
    "6f1c...",
    current_start="2026-11-05",
    current_end="2026-11-12",
    baseline_start="2026-10-29",
    baseline_end="2026-11-05",
)
```

Catalog, task, profile and lineage objects keep their raw `payload`, so fields
added by the server stay reachable without waiting for a client release
(`QueryResult` holds columns, rows and warnings instead).

## Semantics and limits (read before trusting a number)

- **Tasks are query jobs and analysis tasks.** The platform has no cron scheduler;
  `jobs scheduling` reports the caller's own queue/live state plus the global
  counters from `/health/ready` (`queries_queued`, `queries_running`). Worker
  leases and other users' task lists are not exposed by the API.
- **A rerun is not a retry of the same row.** Analyses use the platform's
  `POST /analyses/{id}/rerun` (child task, frozen scope). Query jobs are immutable
  history, so `rerun` submits a new query with the recorded SQL, parameters and
  limits; pass `--param` to change a parameter (for example a date) on the way.
  `--param` applies to query jobs only: requesting it with
  `jobs modify --kind analysis` is an error, and in a mixed batch the analysis
  items say "recorded scope kept" in their detail.
- **`retime` needs a settled source and an idle session.** It submits a child
  `POST /analyses`, so the platform refuses a session that already runs an
  analysis (`409 CONFLICT`, surfaced with its `details.status`). The new
  window defaults to `completeness="unknown", data_complete=False`; pass
  `--completeness complete` when the window is fully loaded.
- **Time windows are filtered client-side.** `GET /queries` and `GET /analyses`
  filter by status only, so `--since` / `--until` page through the newest tasks
  and stop early once results are older than the window. `--scan` (default 1000)
  bounds rows inspected **per kind**, including partial pages. Both kinds
  are merged by creation time, newest first, before applying `--limit`.
  `ModifyReport.scanned` / `truncated` /
  `limit_reached` keep them apart: a scan budget that ends early prints
  `PARTIAL` and exits 1, a deliberate `--limit` prints `LIMITED` and exits 0.
- **Results expire.** The platform keeps result files for its configured TTL
  (7 days by default); `QueryResult.expires_at` carries the deadline, and an
  expired result raises `QueryFailed` with `RESULT_EXPIRED`.
- **Permissions are per user.** Catalog search, lineage nodes, query submission
  and downloads honour the caller's grants; a table you cannot discover is absent
  from `tables` and `lineage` rather than reported as empty.
- **Lineage comes from DataHub.** When DataHub is disabled or an asset is not
  ingested, `status` is `unavailable` / `not_ingested` and `message`
  explains why; the client never invents edges.
- **Truncation is explicit.** `QueryResult.truncated` mirrors the server flag and
  warnings are preserved; `--max-rows` adds a client-side cap marked
  `CLIENT_ROW_CAP` (only when rows were actually dropped).
- **Analysis failures carry no error text.** `AnalysisDetail` has no error field,
  so `jobs show` can report only the status; the failure text lives in the
  session diagnostics, which this client does not read.

## Tests

The suite drives a real socket against a stub of the platform API
(`tests/fake_api.py`: cookies, CSRF checks, pagination, error envelope), so it
needs no services:

```bash
# from the repository root; pytest is the runner for the whole suite
uv run --project backend --frozen pytest client/tests -q
```

The formatting, time and credential tests use pytest functions. Use the
command above to include those as well as the class-based tests.

The Windows run covered 67 cases with 66 passed and one POSIX-only skip for
the 0600 assertion. Coverage includes login/identity,
CSRF refusal (client- and server-side), catalog paging and cursor-loop detection,
table resolution (exact, schema-qualified, ambiguous) and UUID guards, lineage
direction/depth, submit/poll/page, query failure, idempotent submission replay,
wait timeout, server limit bounds, result expiry mapping, row-cap warnings,
time-window listing, per-kind scan budgets and partial-coverage reporting
(`scanned` / `truncated` / `limit_reached`), scheduling snapshot, rerun (analysis
and query), cancel, windowed modify (applied, skipped, planned, no-write dry run,
no fabricated new id on cancel), retime (context filtering, guard, completeness,
session conflict), CLI table/CSV/JSON output, parameters and exit codes, plus the
formatting, timestamp and credential-store units.

The [live PostgreSQL check](../docs/acceptance.md#2027-01-02-review-fixes)
covered SDK login, SQL execution and result retrieval, a mixed query/analysis
scan, newest-first limiting, a dry-run rerun preview and logout. The CLI and
write-side batch operations still have stub coverage only.
