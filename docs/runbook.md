# Runbook

Use `make <target>` on Linux or WSL2. On Windows use `.\scripts\dev.ps1 <target>`
for the core commands below. The PowerShell dispatcher implements a subset of the
[Makefile](../Makefile). For example, `up-full`, `llm-check` and `eval-agent` are
Make targets only. Direct Docker and `uv` commands below can run in either shell
unless marked otherwise.

## 1. From a blank environment

Follow the [core startup commands](../README.md#run-locally) from the repository
root. Run `setup-secrets` on a fresh checkout before creating `.env`. It fills
missing keys and preserves existing values, including literal `__GENERATED__`
placeholders in a copied template. Keep credentials out of version control.
Review the `doctor` report even on exit code 0. Its default mode is advisory.

Core starts the API, UI, query worker, agent worker and two PostgreSQL services.
The source initialization script provisions the reader role. It creates no
example tables. After migration and bootstrap, check
[readiness](http://127.0.0.1:8000/api/v1/health/ready) for `control_db: ok`.

### First PostgreSQL query

**Use a fresh, isolated demo installation.** The commands below write two
synthetic tables to the source database. The smoke script registers or updates
`source-postgres`, refreshes `public` and gives the `viewer`, `analyst` and
`admin` roles discover and query access to **every dataset returned by that
refresh**. For existing or shared data, use [manual grants](#23-registering-a-datasource-and-granting-access-by-hand).

1. Publish just the source database on loopback for the host-side seeder.
   The base Compose file keeps database ports private. From the repository root
   run each command only after the preceding one succeeds.

   ```sh
   docker compose -f compose.yaml -f compose.dev.yaml --profile core up -d --wait source-postgres
   uv run --project backend --frozen python scripts/seed_sources.py --engine postgres
   ```

   On empty tables the seed creates 2,500 rows in `fixture_metrics` and
   100,000 in `fixture_heavy`. Seeding each table independently preserves
   existing nonempty tables. Check any unexpected counts before continuing.

2. Supply the bootstrap password at the prompt. The host calls the API on
   loopback. The API and worker reach the source over the Compose network.

   **PowerShell**

   ```powershell
   $env:AIND_SMOKE_IN_CLUSTER = '1'
   $env:AIND_SMOKE_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Admin password' -AsSecureString)).Password
   try {
       uv run --project backend --frozen python scripts/smoke_core.py --demo --sql "SELECT country, COUNT(*) AS n FROM fixture_metrics GROUP BY country ORDER BY country"
   } finally {
       Remove-Item Env:AIND_SMOKE_PASSWORD, Env:AIND_SMOKE_IN_CLUSTER
   }
   ```

   **Bash**

   ```bash
   (
     read -rsp 'Admin password: ' AIND_SMOKE_PASSWORD && echo || exit 1
     export AIND_SMOKE_PASSWORD AIND_SMOKE_IN_CLUSTER=1
     uv run --project backend --frozen python scripts/smoke_core.py --demo \
       --sql "SELECT country, COUNT(*) AS n FROM fixture_metrics GROUP BY country ORDER BY country"
   )
   ```

3. Check for `smoke-core: all checks passed`. In the [SQL workspace](http://127.0.0.1:3000/sql),
   select `source-postgres` and run the same query. The expected rows are
   `DE 1667` and `US 833`. These counts follow from the generator in
   [seed_sources.py](../scripts/seed_sources.py). To restore the private source port after
   seeding, run `docker compose -f compose.yaml --profile core up -d --wait source-postgres`
   while no queries are running.

### Full profile and demo data

Start with a migrated, bootstrapped installation. Run `make doctor-full` or
`.\scripts\dev.ps1 doctor-full` for the stricter resource check before bringing
up the full stack. Start [DataHub separately](#21-datahub-stack-and-metadata-pipeline-m3m4)
and wait for GMS. Set `AIND_DATAHUB_ENABLED=1` in `.env`. The host-side loaders
need the ports from `compose.dev.yaml`. That override also relaxes the API login
rate limit for local tests.

```sh
docker compose -f compose.yaml -f compose.dev.yaml --profile full up -d --build
uv run --project backend --frozen python scripts/demo_generate.py --scenario ecpm_drop
uv run --project backend --frozen python scripts/demo_verify.py --run-dir runtime/demo/ecpm_drop-small-seed42-asof2026-09-13
uv run --project backend --frozen python scripts/demo_load.py --run-dir runtime/demo/ecpm_drop-small-seed42-asof2026-09-13
```

Wait for the engines and Doris initialization before loading. The loader
requires empty demo tables. `make seed-sources` also populates MySQL and Doris
with older connector fixtures, which conflict with this load. The
[recovery section](#4-recovery) documents the destructive reset separately.
Register the sources and grant access before requesting metadata sync.
Keep `ground_truth.json` out of agent and metadata inputs.

### Optional model access

For deterministic runs set `AIND_LLM_PROVIDER=fake` in `.env` before starting
services. The generated template selects `openai-compatible` with a placeholder
key. The app records a fallback warning until it finds a usable credential.
Keep the placeholder for offline use.

To enable an external provider, set `AIND_LLM_PROVIDER=openai-compatible`,
`AIND_LLM_BASE_URL` and `AIND_LLM_MODEL` explicitly. Replace the placeholder
line in `infra/local-secrets/llm_api_key` with the key. Keep this file private.
An `AIND_LLM_API_KEY` process secret, if injected into the container, takes
precedence. The default `json_object` mode validates structured output locally.
Use `json_schema` only with a compatible endpoint.

The first command contacts the configured provider for its model list.
The second requests a structured completion and **can incur charges**. Set
`AIND_LLM_MODEL` to the desired ID and replace `VERIFIED_MODEL_ID` with the same
ID before running it.

```sh
docker compose run --rm --no-deps backend python -m app.cli llm-check --list-models
docker compose run --rm --no-deps backend python -m app.cli llm-check --expect-model VERIFIED_MODEL_ID
```

The exact check compares the response ID with the expected one. Listing models
or passing a host diagnostic does not test the running worker. Recreate the app
services with the same profile and Compose files after configuration changes.
For core, rerun `up-core`. The separate `make eval-agent` harness loads scenarios
and can submit multiple requests. Reserve it for a disposable full stack with an
explicit model budget.

## 2. Everyday operations

| Task | Command |
|---|---|
| Start / update the stack | `make up-core` |
| Stop containers, keep volumes | `make down` |
| Status | `make ps` |
| Logs | `make logs` |
| Apply migrations after an update | `make migrate` |
| Re-run bootstrap (idempotent) | `make bootstrap` |
| Export OpenAPI / regenerate frontend types | `make api-spec types` |
| Health | `curl http://127.0.0.1:8000/health/live`, `curl http://127.0.0.1:8000/api/v1/health/ready` |
| Regenerate the demo dataset | [Generate and verify](#full-profile-and-demo-data) before loading. See [recovery](#4-recovery) for destructive resets. |
| Publish declared demo lineage | `make demo-lineage` (runs the DataHub SDK inside the ingestion image) |
| Publish the builtin skills | `docker compose run --rm --no-deps backend python -m app.cli load-skills` after the first bootstrap |

Data is kept in named volumes (`control_pgdata`, `source_pgdata`, `results`,
`ingestion_work`, `source_mysqldata`, `doris_*`, `datahub_*`). `make down` never
deletes them.

### 2.1 DataHub stack and metadata pipeline (M3/M4)

Use a separate Compose project for the pinned DataHub stack. In Bash run
`docker compose --project-name datahub --env-file .env -f infra/datahub/compose.pinned.yaml -f infra/datahub/compose.ainative.yaml --profile quickstart up -d`.
In Windows PowerShell set `HOME` for the pinned file as follows.

```powershell
$env:HOME=$env:USERPROFILE
docker compose --project-name datahub --env-file .env `
  -f infra/datahub/compose.pinned.yaml -f infra/datahub/compose.ainative.yaml `
  --profile quickstart up -d
```

After [starting the business stack and loading data](#full-profile-and-demo-data),
register and grant the sources. Supply the admin password via
`AIND_SMOKE_PASSWORD` for the following commands and clear it afterwards.

```powershell
uv run --project backend --frozen python scripts/metadata_sync.py
uv run --project backend --frozen python scripts/verify_metadata.py
```

Facts to remember:

- GMS/UI/MySQL/OpenSearch/Kafka are loopback-published at 18080 / 9002 /
  13306 / 19200 / 19092; the quickstart runs with GMS authentication disabled
  (`scripts/datahub_token.py --check` documents this).
- The ingestion container mounts the same control DB and secret files as the
  backend; `make metadata-sync` submits jobs for enabled registered sources and polls
  their status.
- Verify the platform sees real lineage: `GET /datasets/{id}/lineage` should
  return `available` for `demo.ads_revenue_by_country` (view -> table, label
  `extracted`) and for `demo.revenue_daily_total` (declared demo pipeline).

### 2.2 The conversational Ask module

The conversation workspace (sessions, turns, skills) is gated by
`AIND_CONVERSATIONAL_ASK_ENABLED` (default **off**). To enable it, add
`AIND_CONVERSATIONAL_ASK_ENABLED=1` to `.env` and recreate the app containers
using the same profile and Compose files. With it off, `POST /sessions/{id}/turns` answers 503
`CONVERSATIONAL_DISABLED` and the Ask screen falls back to the one-shot
analysis form. Supply the metric and both half-open date ranges. Switching the
flag off preserves previously stored conversations.

Operating notes:

- Builtin skills live in `metadata/skills/` and are published by
  `docker compose run --rm --no-deps backend python -m app.cli load-skills`.
  Run this after the first bootstrap. Bootstrap only syncs skills when the
  administrator already exists at the start of the command. Builtins are
  read-only. The `/skills` screen lists builtins and your own uploads.
- Uploaded skills are private. In `manual` mode the owner can choose an
  enabled version for one turn. Save the selection to pin the version to
  the session. In `auto` mode the candidate pool includes pinned personal
  versions and builtins. Use `off` to disable skill loading.
- A turn's budget (UTC deadline, tokens, model calls) is persisted; the analysis
  it creates runs on the remainder. If a worker dies mid-turn, the reconciler
  requeues the stale claim and the turn resumes without re-running the analysis.
- Session events stream at `GET /sessions/{id}/events` with `Last-Event-ID`
  resume; the UI also polls, so a dead stream is not a stuck screen.

### 2.3 Registering a datasource and granting access by hand

As an administrator, complete these steps before running
`scripts/metadata_sync.py`. The sync script expects registered sources.

1. put the source credentials in `infra/local-secrets/<name>.json`
   (`{"username": ..., "password": ...}`) - the file is mounted read-only and a
   password is never accepted as a request field;
2. `POST /api/v1/datasources` with
   `{name, kind: "postgres", connection_config, secret_ref}`;
3. `POST /api/v1/datasources/{id}/test` -> expect `HEALTHY`;
4. `POST /api/v1/admin/datasources/{id}/catalog-refresh` with all schemas to
   keep active, for example `{"schemas": ["public", "demo"]}`
   (base tables with sensitive-looking columns are skipped, views require explicit
   confirmation);
5. `POST /api/v1/admin/grants` for the roles that should see the data.

`scripts/smoke_core.py --demo` refreshes one schema and grants demo access.
On multi-schema sources a partial refresh can deactivate tables outside the
requested schema. Use the manual path with the full list on those sources.

## 3. Running the test suites

Unit / security / contract tests need no services:

```bash
uv run --project backend --frozen pytest backend/tests/unit backend/tests/security backend/tests/contract -m "not integration" -q
uv run --project backend --frozen pytest client/tests -q
```

For the frontend, use Node.js `^20.19.0 || >=22.12.0` per the
[Vite lock entry](../frontend/package-lock.json) and run these commands
in `frontend/`. Mocked tests start their own Vite server
on loopback port 3018. They use installed Edge on Windows or a Playwright
Chromium installation (`npx playwright install chromium`).

```sh
npm ci
npm run test:unit
npm run typecheck
npm run build
npm run test:regression
```

**Use dedicated disposable databases for all database integration and load
tests.** The fixtures truncate control tables and can reseed source tables.
The default targets use connection details from the local environment, which
can point at your working installation. Run one batch at a time per control
database. Stop both workers in the disposable stack before testing, and
restart them even if pytest fails.

```bash
(
  docker compose --profile core stop query-worker agent-worker || exit 1
  trap 'docker compose --profile core start query-worker agent-worker' EXIT
  make test-integration
)
```

`make test-core` runs all three suites in order.

The full matrix (`make test-full`) needs MySQL and Doris up. The M3 DataHub
integration tests additionally need the DataHub stack reachable and the
deployed platform API; the M4 SQL acceptance tests need the demo data loaded
(`make demo-load`). When a dependency is missing those tests **skip**, never
pass silently — the recorded numbers are in `docs/acceptance.md`.

Browser E2E (Playwright) needs the full core stack plus admin credentials:

```powershell
$env:E2E_BASE_URL = 'http://127.0.0.1:3000'
$env:E2E_ADMIN_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Admin password' -AsSecureString)).Password
Push-Location frontend
try { npx.cmd playwright test } finally {
    Pop-Location
    Remove-Item Env:E2E_ADMIN_PASSWORD, Env:E2E_BASE_URL
}
```

## 4. Recovery

| Situation | What happens / what to do |
|---|---|
| Worker killed mid-query | Lease expires -> reconciler marks it `SUSPECT`, then `LOST` after the source deadline + margin. The next worker cannot double-publish: stale publishes fail the fencing check. The source query self-terminates via `statement_timeout`. |
| API restarted | Sessions live in PostgreSQL; clients keep working. SSE reconnects with `Last-Event-ID`; if the cursor is older than retention the client gets `EVENT_CURSOR_EXPIRED` and should re-fetch the resource. |
| Control DB restored from backup | Queries in `RUNNING` with expired leases are reconciled to `LOST`; results whose files exist stay readable until `expires_at`. |
| Result file missing/corrupt | `GET /queries/{id}/results` returns `RESULT_UNAVAILABLE` (410). The platform never fabricates an empty result. |
| Datasource unreachable | Connection tests return sanitized errors; queued jobs fail with `DATASOURCE_UNAVAILABLE` (retryable) without crashing the worker loop. |
| Disk full while writing results | Publication failure is fenced into `FAILED / STORAGE_UNAVAILABLE`, releases the lease/queue capacity, and records audit/event evidence without a result row. If cancellation committed first, it resolves to `CANCELLED` with the storage failure retained as a cause. |
| Need a clean slate | `docker compose run --rm --no-deps backend alembic downgrade base && make migrate && make bootstrap` (destructive: deletes control state), or remove the volumes deliberately. |
| Reset demo data | `make reset-demo CONFIRM=demo` (drops/recreates the `demo` tables and truncates the demo-owned config tables, then reloads the newest generated run). Reloading a non-empty run without the flag is refused. |
| DataHub stack down (all quickstart containers exited) | Usually the WSL2 VM restarted under memory pressure. `docker compose --project-name datahub --env-file .env -f infra/datahub/compose.pinned.yaml -f infra/datahub/compose.ainative.yaml --profile quickstart up -d`, wait for GMS `healthy`, then re-run `scripts/metadata_sync.py` if mappings look stale. |
| Declared demo lineage missing after a reload | The publisher resolves URNs from the control DB; run `make metadata-sync` (queues ingestion) and then `make demo-lineage`, and allow a minute for the search index to catch up. |

## 5. Troubleshooting

- `docker compose up` fails with "network datahub-net declared as external":
  run `make network-up` (or `docker network create datahub-net`). The network is
  shared with the DataHub stack in M3.
- Port already in use: `scripts/doctor.py` lists the ports it checks. The dev
  override reads `CONTROL_DB_PORT` and `SOURCE_DB_PORT` from `.env`. The
  template sets 55432 and 55433 respectively. Older installations may use
  55430 for the control DB. The preflight checks fixed ports.
- Login fails after running integration tests on a shared DB: the test suite
  truncates the control DB. Re-run `make bootstrap` to recreate roles/users and the
  capacity rows.
- npm scripts fail in PowerShell with an execution-policy error: run them via
  `cmd /c "npx ..."` (the dev shim does this) or set the policy for the current user.
- `make` is not available on the Windows host: use `.\scripts\dev.ps1`. The Makefile
  is the entry point under WSL2/Linux.
- Full stack restarts the WSL2 VM (Docker Desktop memory ceiling): raise the
  memory in `%UserProfile%\.wslconfig` or start DataHub and the business stack in
  layers, accepting `METADATA_UNAVAILABLE` degradation until GMS is back.
- `make demo-load` fails with `stream load ... failed: There is no 100-continue
  header` or an HTTP 307: the loader talks to the BE directly (host port 18040 in
  the dev override); check that `--doris-be-http-port` matches your `.env`.
- Result queries that decompose a full partition return fewer rows than expected:
  the platform paginates results (default page 100). Follow `next_cursor` or set a
  higher page `limit` (max 500 per request).

## Blank-volume start (A18, verified 2026-09-23)

**Historical acceptance only.** This sequence deletes volumes, replaces demo
rows and runs model evaluations. Use the [current startup guide](#1-from-a-blank-environment)
for a new installation. The commands below assume a disposable stack and
`AIND_SMOKE_PASSWORD` set in the environment.

```bash
docker compose -f compose.yaml --profile full down -v --remove-orphans
docker compose -f compose.yaml -f compose.dev.yaml --profile full up -d --build
docker compose -f compose.yaml run --rm --no-deps backend alembic upgrade head
docker compose -f compose.yaml run --rm --no-deps backend python -m app.cli bootstrap
make seed-sources          # PostgreSQL fixtures + MySQL (incl. m2_heavy) + Doris demo tables
AIND_SMOKE_IN_CLUSTER=1 uv run --project backend --frozen python scripts/smoke_core.py --demo
make demo-generate && make reset-demo CONFIRM=demo && make demo-verify
make verify-a12 && make verify-a15 && make eval-agent
```

`seed-sources` fills `demo.*` with the small M2 connector fixture; the M4 dataset
replaces it, which is why the first `demo-load` after seeding needs the explicit
reset. The DataHub stack is a separate compose project and is not part of this run.

### DataHub part of the flow (pinned v1.7.0.1)

```bash
# Git Bash on Windows: MSYS_NO_PATHCONV=1 for every command with a container path
export HOME="$USERPROFILE"            # Git Bash on Windows
docker compose --project-name datahub --env-file .env   -f infra/datahub/compose.pinned.yaml -f infra/datahub/compose.ainative.yaml   --profile quickstart up -d
AIND_DATAHUB_ENABLED=1 docker compose --profile full up -d backend query-worker agent-worker ingestion
make metadata-sync                    # three-source ingestion + URN mapping
uv run --project backend --frozen python scripts/verify_metadata.py   # context/lineage/metrics
make demo-lineage DEMO_RUN=ecpm_drop-small-seed42-asof2026-09-13
```

After `make demo-lineage`, give the DataHub search index a few minutes before
judging the lineage view (SDK-published edges took ~10 minutes here; the GraphQL
`searchAcrossLineage` query from the source side shows them earlier). Integration
tests re-point datasources at the host's loopback ports, so a live run needs
`ensure_datasource` (scripts/eval_agent.py) or the admin screen to put the
platform's own view back.

### Running the browser journeys repeatedly

`npx playwright test` signs in once per run and reuses the stored session
(`tests/e2e/.auth/admin.json`); the capability-gate journey additionally signs in
as its viewer. The local dev override raises the login rate limit to 50 attempts
per 5 minutes so back-to-back runs work; without the override the platform's
default of 5 applies and a third run inside the same window will be rate
limited. If the frontend answers 502 after rebuilding the backend, it is the
nginx upstream cache: the shipped config re-resolves via Docker DNS, so rebuild
the frontend image once to pick that up.

### After any integration run: `make align-sources`

The integration suite registers datasources with the host's loopback ports (it
runs the app in-process, where that is correct). The control database is shared
with the deployed stack, so the platform's own ingestion, analyses and the
browser journeys then cannot reach the sources until the connection config is put
back to the compose service names:

```bash
make align-sources          # re-points postgres/mysql/doris, refreshes catalogs, grants admin
```

This is also the state the E2E journeys and `make eval-agent` expect, so run it
after `make test-integration`/`make test-full` and before a demo or acceptance
session.

### Access requests: what the states mean

`REQUESTED` - filed by a user, nobody has decided yet; it grants nothing.
`APPROVED` - an administrator approved it *and* the real grant was created (the
policy revision is bumped, so live queries re-check); the requester can query.
`MOCK_APPROVED` - a demo label only: it never creates a grant, which is why the
Permissions screen prints "Mock 标记，未授权" next to it.
`REJECTED` - declined, no grant created.

Approving needs the role and the action (`discover`/`query`); granting `query`
implies `discover` (spec 12.1). The requester sees their own requests through
`GET /permission-requests`, never anybody else's and never the admin queue.

## Spark / Hive shared Metastore preview

This path expects two **existing** services: a Spark Thrift Server on port
10000 and the Hive Metastore Thrift API on port 9083. Configure Spark with
`hive-site.xml` pointing to that exact Metastore; verify a table created by
Hive is visible through Spark before registering it. Spark without this file
can create its own local metastore and would produce a different catalog.

1. Add both service hosts to `AIND_SOURCE_HOST_ALLOWLIST`. Supply a source
   identity restricted to read-only table access in
   `infra/local-secrets/<ref>.json` as `username` and `password`. The first
   adapter supports `NOSASL`, verified TLS and `PLAIN` over verified TLS. Set
   `use_ssl=true` and optional `ca_cert` (mounted path on every API/query worker;
   blank uses system trust). Certificates and hostnames are always verified.
   `auth_mechanism=PLAIN` requires TLS and a server configured with a real
   authenticator. Real PLAIN login/rejection and authenticated cancellation are
   verified with the custom test authenticator in `infra/spark-preview/README.md`;
   accept your production identity service and authorizer separately.
   Finite scalar query parameters use validated AST literals, never string
   interpolation. Keep Thrift endpoints on a private network.
2. Configure Spark Thrift Server with
   `spark.sql.thriftServer.queryTimeout=120s` and
   `spark.sql.thriftServer.interruptOnCancel=true`, and verify the runtime
   recognizes those settings. This is the server backstop for the platform's
   120-second maximum. Platform-side cancellation is asynchronous, but the
   outcome is not: the adapter translates the states Impyla cannot name, so a
   cancelled query ends `CANCELLED` and one the server stops at its own timeout
   ends `TIMED_OUT` (verified live 2026-09-29, see `docs/acceptance.md`). Keep
   the server value at or above the platform ceiling - at exactly 120s either
   timer may win, and both outcomes are now correct.
3. In `/admin/datasources`, register kind `spark` with `host`/`port` for Spark
   Thrift Server, `database` as the initial Hive database, and
   `metastore_host`/`metastore_port` for the *same* shared Metastore. Example
   non-secret config:

   ```json
   {"host":"spark-thrift","port":10000,"database":"demo","metastore_host":"hive-metastore","metastore_port":9083,"connect_timeout_seconds":5}
   ```

4. Test the connection, refresh the intended Hive database, explicitly grant
   `discover` and `query` for each table, then sync metadata. The DataHub
   recipe uses `hive-metastore` in Thrift mode and maps the resulting `hive`
   URN back to the single registered table. Confirm the ingestion task reports
   `mapped == expected`, then check catalog search and a bounded SELECT in the
   SQL workspace. Finite scalar named parameters use exact-round-trip AST
   binding; missing/extra/anonymous, nested and nonfinite values are rejected.
5. For Spark **job** lineage, install DataHub's Spark listener on the job's
   Spark runtime. Set `spark.datahub.metadata.dataset.platformInstance` to
   the datasource's `ainative-<first eight UUID characters>`, set
   `spark.datahub.metadata.dataset.env` to the platform environment (`PROD`
   unless configured otherwise), and keep the Hive platform alias as `hive`.
   Configure the GMS URL and token through Spark's secret injection. The
   [DataHub Spark listener guide](https://docs.datahub.com/docs/metadata-integration/java/acryl-spark-lineage)
   lists the listener artifact and configuration. Verify emitted dataset URNs
   match the ingested HMS URNs exactly before relying on the lineage panel.

The pinned ingestion image exposed the `hive-metastore` plugin and accepted
the recipe configuration in an isolated dry-run. The connection has since been
verified against a real stack: `infra/spark-preview/` (Hive 3.1.3 + Spark
3.5.3) was registered, catalog-refreshed, granted and queried, and a DataHub
sync mapped every table to one `hive` URN (`mapped 3/3`) - see
`docs/acceptance.md` (2026-09-28/29). Still outstanding before treating the
integration as accepted: a view edge and a Spark job edge (the listener above),
read-only source authorization, and shared-HMS browser E2E. Standalone TLS browser
execution and PLAIN identity/cancellation acceptance are recorded separately;
neither proves source authorization or listener lineage. A separate HiveServer2
execution connector is not part of this preview: Hive and Spark tables in the
shared Metastore appear once as assets, and SQL currently runs through Spark
Thrift Server.

### 2026-10-15 execution and request safeguards

The backend image disables proxy-header rewriting. For a native API process,
include `--no-proxy-headers` when launching Uvicorn; client addresses are direct
peers, so one reverse proxy shares a login-limit peer key. The limiter is bounded
and prunes expired keys; a full key store refuses new keys until expiry.

HTTP request bodies default to 4 MiB (`AIND_REQUEST_BODY_MAX_BYTES`); SQL retains
its independent 64 KiB limit. Multipart skill uploads still apply their package
limits after the body cap. Oversized bodies return `REQUEST_TOO_LARGE` (413)
before route dependencies or writes. Bound maps reject excess entries/JSON size
with validation errors. Configure both upload and global limits if raising the
skill upload allowance.

MySQL/Doris sockets bound read/write stalls to the query timeout plus five
seconds. Cancellation is retried at least one second apart until execution exits;
heartbeats retain their separate configured cadence. PostgreSQL uses the exact
registered TLS mode. Live metadata-lock and TLS-engine acceptance were not run
for this change; the 2026-10-15 record in `docs/acceptance.md` lists executed tests.

## Account preferences upgrade

Apply `uv run --frozen alembic upgrade head` from `backend` before restarting the
API/workers with this revision. Migration `d2e6a9f18c40` preserves existing users
and defaults new fields to an empty display name, browser locale/timezone and
settings version 1. `/settings` edits only the signed-in account. A 409 on save
means another tab/device changed its version; inspect the retained form, then
choose Reload settings to discard it and fetch the latest version. Password
rotation is available in Settings with current-password verification; the CLI
`python -m app.cli set-password` remains available to operators. Self-service
rotation signs out all existing sessions and deletes the current cookies. The
user must sign in with the new password. Login/session issuance uses the same
user lock as rotation, preventing a racing old-password login from escaping it.

Spark cancellation uses a separate bounded HS2 connection for CancelOperation.
Both execution and control transports must reach the same Thrift server. A cancel
request is not a stop confirmation; terminal state still comes from execution
monitoring. The 2026-10-16 acceptance record contains the real RPC race regression.

### Local replicated API and bounded operational acceptance (2026-10-16)

Apply `alembic upgrade head` (f6a12c83d095) before updated API/worker startup.
Same-host API workers must use the same control DB, results directory, secret
mounts and cursor/cookie settings. Uvicorn `--workers 2 --no-proxy-headers` is the native launch configuration.
Authentication failure windows and task events live in PostgreSQL; SSE does not
need an in-memory fan-out bus. Set the frontend origin in AIND_CORS_ORIGINS;
otherwise browser CSRF rejects unsafe requests even when direct API reads work.
This does not provide multi-host HA or a shared object store.

Use dedicated disposable control AND source databases for `make test-load`;
clean_db truncates test tables and source fixtures reseed their own database.
Stop workers that could consume those test queues. `SOAK_SECONDS` defaults to 120
and can be extended (the test accepts at most 3600); AIND_TEST_LOAD_SESSIONS defaults
to 8 per wave (2..32). The test uses 3 analysis, 2 query and 4 extraction workers,
two authors sharing a team, real source queries and a deterministic model. It
checks terminal success, empty live queues/leases and cross-author paraphrase
convergence. LOAD_ACCEPTANCE contains actual durations; it is not a production SLO.

For old reports, use the analysis page's rerun control or
POST /analyses/{id}/rerun with CSRF and Idempotency-Key. It reuses the original
question/windows/filters, current metric contracts and current permissions, writes
a new parent-linked report, and resets completeness to unknown. Restore an archived
conversation first; in-flight analyses must settle before rerun. Do not bulk-rewrite
historical artifacts or assume an old complete window is still verified.

### DataHub authentication-enabled acceptance

The pinned quickstart defaults to `METADATA_SERVICE_AUTH_ENABLED=false`.
After enabling authentication on your deployed GMS and provisioning a PAT, use a
private file rather than placing the token in process arguments:

```bash
uv run --project backend --frozen python scripts/datahub_token.py \
  --gms-url http://127.0.0.1:18080 --verify-auth \
  --token-file infra/local-secrets/datahub.json
```

This mode writes nothing. It requires anonymous and random-invalid bearer calls
to return HTTP 401/403, then requires the valid token to return HTTP 200 and the
expected GraphQL dataset field (an explicit null is a valid missing dataset).
Timeouts, redirects, other HTTP statuses and malformed/error envelopes fail;
an unreachable endpoint does not establish that authentication is enabled.
The normal verify/store mode accepts `--token-file` or `DATAHUB_TOKEN` and
atomically replaces the secret with a private file while preserving extra JSON
fields. `--token` remains a compatibility option. Without explicit input,
`--verify-auth` uses the existing `--secrets-dir/datahub.json`.

For actual GMS integration set `AIND_TEST_DATAHUB_AUTH_URL` and
`AIND_TEST_DATAHUB_AUTH_TOKEN_FILE`, then run
`backend/tests/integration/test_datahub_authentication.py` with the normal test
control DB settings. It checks the three auth paths and the platform's actual
pinned search document/adapter. An unset URL skips; an explicitly configured but
unhealthy endpoint, absent token or failed GraphQL request fails. This independent
case does not require Doris, but does not replace ingestion/lineage acceptance.

For source-side Spark read-only acceptance see the dedicated namespace verifier
in `infra/spark-preview/README.md`. Authentication-only fixtures must fail that
gate; passing a mocked policy does not establish source authorization.

### Resource limits before full-stack bring-up

Use `make doctor-full` or `.\scripts\dev.ps1 doctor-full` for strict full-profile
preflight. The direct command is:

```bash
uv run --project backend --frozen python scripts/doctor.py --profile full --strict --json
```

The report separates physical memory, effective process capacity and Docker daemon
memory (important for Docker Desktop/WSL2). Linux cgroup v1/v2 visible limits and
usage/peak/OOM counters are read without changing limits. Full selects the existing
conservative 32 GiB RAM / 60 GiB repository free-disk estimate; default doctor keeps
the core budget and non-strict behavior. Missing/busy ports, secrets and Docker
checks still apply. Existing services can therefore produce busy-port findings.

This command starts nothing. Passing is only a prerequisite check, not source
acceptance, overnight load proof or evidence for a 16 GiB full deployment. Repo
free space does not measure a remote Docker VM's image-storage disk; verify that
separately before large pulls. Process-group peak usage includes other workloads.

### Continuous learning and warm-recall load

`make test-load SOAK_SECONDS=600` extends the bounded fixture to ten minutes;
PowerShell uses `$env:AIND_TEST_SOAK_SECONDS="600"` then
`.\scripts\dev.ps1 test-load`. Use dedicated disposable control and source DBs
and stop workers on those test queues: the fixtures truncate/reseed them.

Each wave runs real queries with 3 analysis and 2 query workers across two team
members, then 4 concurrent memory extractors. The next wave must recall the
learned memory. Scripted planning/extraction exercises the model integration path
without an external model call. Every completed wave checks the queue/leases,
one deduplicated memory and exact agreement between warm analyses and reuse_count.
Linux progress snapshots report process RSS/high-water RSS, threads and open FDs;
other operating systems report no invented process sample. These observations
are bounded local evidence, not overnight endurance or a production SLO.
