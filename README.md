# Oceanus

English · [简体中文](README.zh-CN.md) · [Try the example](#try-the-example) · [Run locally](#run-locally) · [Python client](client/README.md) · [Architecture](docs/architecture.md)

Oceanus is a single-machine data platform for **read-only SQL and evidence-backed analysis**. Analysts can query approved datasets across PostgreSQL, MySQL and Apache Doris, ask about a change in a metric, and trace the answer back to the SQL and calculations.

**Why did ad revenue fall 10%?** In the six-row example, revenue fell from $10,000 to $9,000. US / AppLovin accounted for $670 of the $1,000 decline. Impressions in that group stayed at 100,000, while revenue per thousand impressions (eCPM) fell from $25.00 to $18.30.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/oceanus-en.png">
  <img src="docs/images/oceanus-en.gif" alt="Oceanus switches between the chart and table. US / AppLovin accounts for 67% of the decline, DE / AdMob 30%, and JP / Unity 3%.">
</picture>

*Recorded in the Oceanus frontend with a mocked API serving the example data. [Static view](docs/images/oceanus-en.png)*

## Try the example

From the repository root, run these commands in PowerShell or Bash with [uv](https://docs.astral.sh/uv/) and Python 3.11. The example uses local files and the analysis library. It needs no database, Docker or model key. The first run may download Python and locked dependencies.

```sh
uv run --project backend --frozen python scripts/demo_generate.py --scenario canonical_67 --output-dir runtime/quickstart
uv run --project backend --frozen python scripts/demo_verify.py --output-dir runtime/quickstart
```

Look for `net decline share is 0.67` and `demo-verify: all checks passed`. The verifier recomputes the totals and group changes from CSV. Divide the US / AppLovin change (−670) by the total change (−1,000) to get **67%**. The [kernel tests](backend/tests/unit/test_analysis_kernel.py) also check the share and eCPM effect directly. To repeat the check, run just the second command.

## Run locally

For a new installation, add Docker with Compose v2 and use the WSL2 backend on Windows. The core preflight checks for 6 GiB RAM and 20 GiB free disk. Docker builds the frontend, so a host Node.js installation is optional.

**Windows PowerShell**

```powershell
.\scripts\dev.ps1 setup-secrets
.\scripts\dev.ps1 doctor
.\scripts\dev.ps1 up-core
.\scripts\dev.ps1 migrate
.\scripts\dev.ps1 bootstrap
```

**Linux or WSL2**

```bash
make setup-secrets && make doctor
make up-core && make migrate && make bootstrap
```

1. Run `setup-secrets` directly on a fresh checkout. Copying `.env.example` first preserves literal password placeholders. Review the `doctor` output before starting services.
2. Save the initial `admin` password printed by `bootstrap`. Sign in at [127.0.0.1:3000](http://127.0.0.1:3000). [API docs](http://127.0.0.1:8000/api/v1/docs) and [readiness](http://127.0.0.1:8000/api/v1/health/ready) are on port 8000.
3. **An empty catalog is expected.** [Run the first PostgreSQL query](docs/runbook.md#first-postgresql-query) to seed two fixture tables, register the source and grant demo access. The expected counts are 1,667 rows for DE and 833 for US. This SQL exercise uses different data from the six-row example.

For an existing installation, apply migrations before restarting updated services. [Operations and upgrades](docs/runbook.md#2-everyday-operations)

## How it works

| Task | What Oceanus does |
| --- | --- |
| Find a dataset | Filter the catalog by source, namespace or business domain. Optional DataHub integration adds context and lineage. Even administrators need dataset grants. |
| Run SQL | The API validates and queues a single `SELECT` or `UNION`. A worker checks permissions and SQL again, runs the query with limits, and records audit events. Queries can be cancelled. |
| Investigate a metric | [Metric definitions](metadata/metrics) specify formulas and allowed dimensions. The model can select bounded analysis actions. The platform compiles SQL and computes changes, contributions and drivers using decimal arithmetic. |
| Check the evidence | Open an analysis to inspect its queries and calculation records. Query result files expire after seven days by default. A rerun creates a child report using current permissions. |
| Automate a workflow | The [Python SDK and CLI](client/README.md) use the same HTTP API. List datasets, inspect lineage, read results or preview a batch operation with `--dry-run`. |

### Optional features

- **Ask and skills.** The initial configuration uses one-shot analysis. To enable conversations and versioned skills, set `AIND_CONVERSATIONAL_ASK_ENABLED=1` in `.env` and recreate the app services. [Publish built-in skills after the first bootstrap](docs/runbook.md#22-the-conversational-ask-module). Change the interface language under **Personal settings**.
- **Model access.** The [environment template](.env.example) selects `openai-compatible`. A placeholder key triggers the deterministic fallback with a warning. Set `AIND_LLM_PROVIDER=fake` before startup to explicitly disable model calls. [Model setup and diagnostics](docs/runbook.md#optional-model-access)
- **More engines.** Core includes two separate PostgreSQL services. [The full profile](docs/runbook.md#full-profile-and-demo-data) adds MySQL and Doris. DataHub runs as a separate stack. [Spark/Hive](docs/runbook.md#spark--hive-shared-metastore-preview) requires an external deployment.

## Verification

```sh
uv run --project backend --frozen pytest backend/tests/unit backend/tests/security backend/tests/contract -m "not integration" -q
uv run --project backend --frozen pytest client/tests -q
```

The client suite uses a local HTTP stub. A separate live check covers SQL and task selection. [Frontend checks and database test precautions](docs/runbook.md#3-running-the-test-suites) · [Recorded results](docs/acceptance.md#2027-01-02-review-fixes) · [Review checklist](docs/todo.md#2027-01-02-repository-review)

## Known limitations

- A query can return a truncated preview. Analysis stops on truncated inputs. Narrow the scope and rerun. Driver analysis preserves the original filters. Recompute older affected reports before relying on them. A contribution alone cannot establish causality.
- Deployment targets a single host on loopback. Source-side Spark authorization and authenticated DataHub remain open. The [acceptance log](docs/acceptance.md) distinguishes historical model evaluations from current coverage.
- Database integration and load tests **truncate control tables**. Use disposable databases only.

[Architecture](docs/architecture.md) · [Security model](docs/security.md) · [Compatibility](docs/compatibility.md) · [Runbook](docs/runbook.md) · [Backlog](docs/todo.md)

## License

Copyright (c) 2026 Oceanus contributors.

Unless otherwise noted, the project's original material is licensed under
[APACHE2.0NC-1.0](LICENSE), a custom Apache-style license with an exclusion for
Anthropic, PBC and related parties. It is source-available, not an OSI-approved
open source license. Previously granted Apache-2.0 rights for earlier versions
are unaffected. The license text comes from
[tacticodotai/apache2.0nc](https://github.com/tacticodotai/apache2.0nc).

Third-party components (PostgreSQL, MySQL, Doris, DataHub, and the dependencies
pinned in `backend/uv.lock` and `frontend/package-lock.json`) keep their own
licenses. In particular, the Apache-licensed
[`infra/doris/docker-compose.official.yaml`](infra/doris/docker-compose.official.yaml)
retains its original notice; a copy of Apache-2.0 is in
[`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt).
