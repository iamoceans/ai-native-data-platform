# Architecture (M0-M6 implemented slice)

This document describes what is actually implemented. The authoritative long-term
design is the project specification; sections marked "planned" are not built yet.

## Cancellation, idempotency and result identity (2026-10-22)

Cancellation reloads QueryJob / AnalysisTask with `SELECT FOR UPDATE` and
`populate_existing=True`; row locks alone do not refresh entities already in the
SQLAlchemy identity map. Analyses lock the parent before enumerating/cancelling
children, matching workers that create queries and publish under that parent
lock. Terminal states remain unchanged; repeated cancellation does not restart
work or rewrite its terminal timestamp.

Idempotency lookup acquires a PostgreSQL transaction advisory lock scoped to a
structured user/route/key tuple before inspecting the row, including when no row
exists. The lock lasts through resource creation, key storage and commit/rollback.
A competing lookup then observes the committed key and checks its body hash;
rolled-back submissions leave no replayable resource. Hash collisions only
serialize unrelated keys. No process-local lock or new schema is required.

The SQL URL is the selected query's source of truth. A result component keyed by
query ID owns its pages, cursor and request controller. Navigation unmounts it and
aborts requests; late responses/errors cannot alter the next query. First-page
and pagination failures share error handling: explicit access/expiry failures
clear rows and cursor, while transient failures retain available rows and permit
retry. This governs client presentation; server-side authorization remains
required for every read.

The pinned DataHub compose removes implicit host AWS/SSO mounts from actions and
binds every published port to `127.0.0.1`. Cloud credential integration, when
needed, requires separate explicit configuration. See the dated acceptance record
for configuration checks versus live service validation.

## Processes and trust boundaries

The optional Spark path uses an existing Spark Thrift Server for SQL execution
and the same Hive Metastore's Thrift endpoint for DataHub ingestion. Both are
external services. One registered `spark` datasource owns each table and its
single DataHub `hive` URN. The API still only validates and enqueues user SQL;
the worker uses Impyla against Spark Thrift Server. Spark listener events must
use the same DataHub platform instance and environment to attach job lineage.
The current GraphQL lineage response exposes granted registered datasets only;
Spark DataJob nodes are not a separate UI entity yet. The connector path was
accepted live on 2026-09-28/29 (`docs/acceptance.md`). Standalone TLS browser
execution and real PLAIN identity checks against a custom test authenticator
are verified on 2026-10-16. Spark job lineage, read-only source authorization
and shared-HMS browser acceptance remain open.

```
Browser (React SPA, 127.0.0.1:3000)
   |  cookies + CSRF header, same-origin via nginx
   v
API process (FastAPI, 127.0.0.1:8000)  -- reads/writes -->  Control PostgreSQL
   |  validation, auth, DTOs                                 (business state,
   |  metadata introspection via provider                     task queue, audit)
   |
   +-- enqueue query job (same transaction as validation/audit/event)
                     |
                     v
           query-worker (same image, separate process)
             |  claim (SKIP LOCKED) + capacity + lease + fencing token
             |  provider connection (read-only role + read-only session)
             v
           Source PostgreSQL (separate server/volume/role)
             |
             +--> result files (Arrow IPC + JSON) under the results volume
             +--> terminal status + result row + audit + event (one transaction)

agent-worker (same image): runs the reconciler
   (queue timeouts, suspect/lost leases, TTL cleanup) and checkpointed analyses.

ingestion runner (ainative-ingestion = pinned official DataHub ingestion image
   + platform runner): claims QUEUED ingestion_tasks (SKIP LOCKED), runs
   `datahub ingest` with the recipe payload written by the API, waits for the
   assets to become searchable, maps the observed URNs back onto `datasets`,
   emits semantic custom properties and finalizes the task.

DataHub stack (pinned quickstart, shared `datahub-net`): authoritative catalog
for search/context/lineage. Ingestion runs inside the ingestion image; the API
only reads through the GraphQL adapter (search / dataset / lineage).

Deterministic analysis kernel (in-process library, no SQL): compare / change
contribution / impression x eCPM drivers / whitelisted cross-source joins over
already-aggregated query results, all Decimal arithmetic.

SSE: `task_events` rows are the source of truth; the API streams them and
supports Last-Event-ID replay.
```

Key rules enforced by the code:

- The API never executes user SQL against a source database. It validates SQL,
  performs controlled metadata introspection through provider methods, and creates
  queued jobs. Only workers open execution connections.
- The worker re-checks permissions and re-validates the exact SQL it is about to
  execute (schema/permission drift fails the job with `SCHEMA_CHANGED` or
  `PERMISSION_DENIED` instead of running stale SQL).
- The worker publishes files first (temp -> fsync -> rename). One database
  transaction then writes `query_results`, the terminal status, audit and event.
  If commit acknowledgment is lost, a fresh transaction waits on the job lock
  and checks result ownership. A confirmed rollback permits file cleanup.
  If verification is unavailable, a marker under `.pending/` defers cleanup
  until reconciliation checks terminal state and result ID.
- Query capacity uses row locks in global -> datasource -> user order. Claim
  and publication are separate transactions. The worker dispatches only after
  commit and verifies queue and active lease ownership before preparation.
- Authentication and routes share a function-scoped database session. It
  closes before the HTTP response starts. Streams poll in short transactions.
- Grants and approvals use a conditional upsert. Renewed permissions receive
  fresh IDs, and active grants retain their expiration. Approval locks the
  request before changing its status.

## Repository layout (implemented parts)

```
backend/
  app/
    api/routes/        auth, datasources, datasets, queries (incl. SSE), saved
                       queries, sessions/conversations (incl. session SSE), skills,
                       admin, health - DTOs in api/dto.py
    auth/              Argon2id, sessions/CSRF, RBAC capabilities, rate limit
    datasource/        registry service, secret resolver, host policy
    providers/         base protocol, registry, postgres/mysql/doris/spark providers
    metadata/          DataHub adapter + GraphQL documents, ingestion tasks,
                       recipes, semantic registry, context/lineage service
    metrics/           versioned metric contracts (registry) + compiler
    analysis/          compare, contribution, drivers, bounded join, relations
    query/             gateway, validator, resolver, limits, scheduler, executor
    results/           value serialization, signed cursors, atomic file store
    events/, audit/    task_events and audit_logs helpers
    repositories/      SQLAlchemy persistence per aggregate
    workers/           query_worker, agent_worker (reconciler + analyses +
                       conversation turns + learning), shared runtime
    agent/conversation/  session scope merge, intent decision, skill loading,
                       turn budget, explanation, turn orchestrator
    skills/            SKILL.md/ZIP parsing, strict front matter, versions
    models/orm.py      control schema (33 tables including teams and auth_rate_limits)
  migrations/          Alembic (baseline 4f36847b8351 through f6a12c83d095)
  tests/               unit, security, contract, integration, fixtures/datahub
frontend/              React SPA + generated OpenAPI types + Playwright journeys
client/                dependency-free Python client + CLI over the public API
                       (client/oceanus_client, socket-level stub tests)
demo/                  M4 generator, scenarios, schemas, loaders
ingestion/             runner.py (ingestion worker) + publish_lineage.py (SDK)
metadata/
  recipes/, semantic/, metrics/, relations/   versioned metadata contracts
  skills/              builtin skill packages (SKILL.md + references)
infra/                 versions.env, secrets example, DataHub pinned compose
scripts/               doctor, setup_secrets, smoke_core, verify_schema,
                       seed_sources, metadata_sync, verify_metadata,
                       demo_generate, demo_load, demo_verify,
                       capture_datahub_fixtures, datahub_token, dev.ps1
```

`runtime/` (gitignored) holds generated demo runs, ingestion payloads and the
evaluation ground truth; it is never mounted into the agent's metadata context.

`client/` is a separate deliverable, not part of the API image: it speaks only the
public HTTP API (session cookie + `X-CSRF-Token`), so it crosses the same
authorization boundary as the SPA and never opens a database connection. Its
scheduling view and time-window mutations are composed from the existing list,
rerun and cancel endpoints; the platform exposes no cron scheduler, so "scheduling"
means the `task_queue` state of the caller's visible tasks plus the readiness
counters from `/health/ready`.

## Query lifecycle (M1)

1. `POST /api/v1/queries` validates request size, resolves the datasource, computes
   effective limits and (optionally) resolves the idempotency key.
2. The gateway parses the SQL with SQLGlot: exactly one statement, SELECT/UNION
   only, node denylist (writes/DDL/session/locking/`INTO`), function allowlist,
   join policy, subquery depth and relation budget.
3. Before resolving names, one SQL statement filters active datasets for
   both current `query` and `discover` grants across roles. Hidden/unknown names get one
   generic refusal. Table references are resolved through SQLGlot scope analysis (CTEs are not
   physical tables), rewritten to fully qualified registered names, then `qualify`
   expands `*` and validates every column against the latest schema snapshot.
4. The outer `LIMIT` is rewritten to `max_rows + 1` (the extra row exists only to
   detect truncation; it is dropped before publication).
5. `query` and `discover` permissions are re-checked for every referenced dataset.
6. `query_jobs` + `task_queue` + `query_dependencies` + audit + `query.queued`
   event are written in one transaction.
7. A worker locks the resource before its queue (`FOR UPDATE SKIP LOCKED`), locks capacity
   rows, creates an execution lease with a fencing token and commits.
8. The monitor thread heartbeats (5 s), polls the cancel flag, and cancels the
   source query at the deadline. The executor streams batches from a server-side
   cursor, counts rows and encoded bytes, detects truncation with the N+1 rule and
   closes the cursor.
9. Success: result files are published atomically; then a single transaction stores
   the result row, sets `SUCCEEDED`, releases the lease, marks the queue item done
   and appends the `query.finished` event and audit record.
10. Failure/cancel/timeout/lost: the same publish path with the corresponding
    terminal state; stale workers are rejected by the fencing token. File-publication
    errors also use this terminal path. A cancellation committed during publication
    is resolved under the job lock, with failure details preserved as a cause.

## State machines

Query: `QUEUED -> RUNNING -> {SUCCEEDED, FAILED, CANCEL_REQUESTED, TIMED_OUT, LOST}`;
`QUEUED -> {CANCELLED, FAILED}`; `CANCEL_REQUESTED -> {CANCELLED, TIMED_OUT, LOST}`.
Transitions are enforced by an explicit allow-table (`app/repositories/queries.py`),
never by ad-hoc status writes.

Lease: `ACTIVE -> SUSPECT -> RELEASED`; the reconciler marks suspect after the lease
expires and reaps to `LOST` only after the source-side hard deadline
(`statement_timeout`) plus a margin has passed, because PostgreSQL self-terminates
the query in that window.

## Catalog substrate (M3)

The platform registry is filled by controlled introspection of the registered
source (`POST /admin/datasources/{id}/catalog-refresh`): `information_schema`
reads through the provider, schema hash per dataset, sensitive column policy
(base tables with matching columns are skipped), views only after an
administrator confirms them as secure (definition hash recorded). Dataset
metadata snapshots have a 15-minute TTL.

DataHub is the authoritative catalog for search, context and lineage:

1. `POST /datasources/{id}/sync` builds an ingestion recipe from the registry
   (exact-match table allowlist, `platform_instance`, fabric env, stateful
   ingestion, top-level `pipeline_name`) and writes a payload into the shared
   ingestion volume plus an `ingestion_tasks` row and queue item in one
   transaction. Only one active ingestion per datasource is allowed (409).
2. The ingestion runner claims the task, executes `datahub ingest`, then waits
   for the assets to be searchable. Candidate URNs are accepted only after a
   direct lookup verifies the entity exists and the name matches; the observed
   URNs are written back to `datasets` (failed syncs keep the previous mapping).
3. Semantic entries from `metadata/semantic/*.yaml` are published as
   `ainative.*` custom properties, including `ainative.domain`, the declared
   business domain the Catalog filters on; the context service reads them back,
   so the searchable catalog and the executable contract stay aligned.
4. `GET /datasets` is the permission-filtered catalog search. Besides `q` and
   `datasource_id` it accepts `schema` (the namespace: the schema, or the catalog
   for engines without one, matching `dataset_qualifier`) and `domain` (the
   declared business domain; the reserved value `none` selects the datasets with
   no declaration). `total` counts the rows matching the filters, not the page.
   `GET /datasets/facets` returns the filter options with counts (datasources,
   namespaces, domains, undeclared) over everything the caller may discover; the
   facets deliberately ignore the active filters so a selected option never
   disappears from its own dropdown.
5. `GET /datasets/{id}` builds the context from the live schema snapshot plus
   DataHub (description, owners, custom properties) and falls back to the
   platform registry when DataHub is unavailable (serving only within-TTL
   snapshots, marked `metadata_stale`). The cache key includes the DataHub URN so
   a completed sync invalidates the pre-sync context. The DataHub UI deep link is
   returned to administrators only.
6. `GET /datasets/{id}/lineage` walks the DataHub graph (BFS with exact edges),
   filters every node by platform authorization, distinguishes
   `not_ingested` / `no_upstream` / `permission_filtered` / `unavailable`, and
   labels edges with the publisher's declared type (`declared_by_demo_pipeline`)
   or `extracted` from the connector. Platform-side execution history is kept
   separately as `analysis_evidence`.

The GraphQL documents live in `app/metadata/graphql/` and are pinned by contract
tests replaying real captured responses (`tests/fixtures/datahub/`, regenerate
with `scripts/capture_datahub_fixtures.py`).

## Deterministic analysis kernel (M4)

**Input limits.** A truncated query fails analysis before the observer can
publish totals, claims or charts. The SQL job itself can still succeed with
a truncation warning. Driver queries preserve the original filters and add
the selected group keys for both periods. A conflicting or unsupported filter
skips the optional driver step. Direct submissions, reruns and drilldowns
initialize budgets from deployment settings. Conversation children retain
their remaining allowances. Query and tool caps also apply to SQL repairs.

- `demo/` generates the synthetic dataset (spec 26): deterministic per
  (seed, as_of, days, scale, scenario, generator version), Decimal arithmetic,
  CSV + Parquet, manifest/schema/pipeline-lineage and an evaluation-only
  `ground_truth.json`. Scenario injections (ecpm_drop, traffic_drop,
  mixed_offset, no_change, incomplete_day, schema_drift, config_duplicate,
  canonical_67) are explicit single-cell edits.
- `demo/loaders.py` loads the run: Doris through the BE Stream Load HTTP API,
  the PostgreSQL/MySQL configuration tables with parameterized inserts, and the
  derived `demo.revenue_daily_total` from the SQL recorded in
  `pipeline_lineage.json` (whose hash the loader executes verbatim).
- `app/metrics/compiler.py` compiles a versioned metric definition into
  canonical SQL (date range mandatory, named parameters, closed formula grammar
  - components, numbers, `+ - * /`, `nullif/coalesce/abs/round`; anything else
  is refused). Multi-dataset metrics compile one aggregate per dataset plus a
  composition formula; nothing joins fine-grained facts. The runner evaluates
  that closed formula in Decimal over named component aggregates (including
  SQL NULL semantics). Nonadditive breakdowns also compile a separate period
  aggregate with the same filters and windows but without breakdown dimensions.
  Nonadditive/nonlinear formulas do not produce additive contribution charts.
  Every compiled query also selects `COUNT(*)` under a collision-safe alias;
  the query descriptor persists that alias. The observer uses period-total
  queries where present, otherwise the primary grouped aggregates, to record
  per-period/per-source counts with query IDs. These are row-presence evidence
  only. Full coverage of every day requires separate evidence. No extra query or query budget is
  needed. If any required source has zero rows in either period, the comparison
  and missing period values are NULL, contribution/driver extension is skipped,
  and synthesis emits PARTIAL with dated limitations, no numeric claims,
  hypotheses or charts, even with completeness set to complete. Populated zeros
  retain their existing comparison behavior. Coverage is stored in the
  period-comparison artifact; calculation checkpoints are now version 3.
  Older incompatible in-flight calculation checkpoints require resubmission;
  previously completed reports remain historical artifacts.
- `app/analysis/` implements the specification's arithmetic exactly:
  `compare_totals` (`change_pct`, baseline-zero handling), `decompose_contribution`
  (net/gross shares, contribution_pp, NULL bucket, OTHER merge, additivity
  check), `decompose_revenue` (symmetric impression x eCPM split, tolerance
  1e-6), and `join_results` (whitelisted relations, cardinality refusal,
  `[valid_from, valid_to)` as-of matching, amount preservation).
- Relations are registered in `metadata/relations/*.yaml`; a model can only
  choose a `relation_id`, never a join expression.
- Metric coverage is declared per table in `metadata/metrics/*.yaml`, and a
  table without a declaration is deliberately not analysable: the Ask screen
  says so (with the table's grain and measure columns) instead of guessing an
  aggregation. `campaign_spend` and `campaign_attributed_revenue` over
  `demo.campaign_cohort_daily` and `cohort_size` over `demo.retention_daily` are
  declared; their `freshness.date_column` is `cohort_date`, not `dt`. The cohort
  *rates* (D1/D7 retention, ROI_D1) stay undeclared until cohort maturity and a
  day-0 cost rule are enforced in the compiler - `SUM(d1_users)/SUM(cohort_size)`
  would mix immature cohorts and read as a plausible wrong number, and the
  generator writes a cost row per observation day rather than one acquisition
  cost per cohort.

## Business memory (learned business knowledge)

The platform learns from its own analyses: ask more, and the planner knows more
about the business. `app/agent/memory.py` and `business_memory` (a table beyond
the specification's frozen DDL list) implement the loop in three steps.

1. **Learn.** When an analysis reaches COMPLETED or PARTIAL, the agent worker
   builds a digest of the *governed record only* - question, metric contract,
   the kernel's ranked segments with a direction and support flag, the kernel's
   own limitations - and asks the configured model for at most three durable
   statements. Validation is what makes prose safe: a statement may not contain
   a percentage, an amount, or any figure that does not appear verbatim in that
   record (a version id such as `4.2.1` is a value the analysis actually
   grouped by; "down 67%" is refused). Every stored row links to its analysis
   and its comparison artifact.
2. **Recall.** Planning reads at most 1000 authorized metric candidates in the
   active user's team or personal scope. A single SQL query checks every source
   dependency's current discover/query grants before applying LIMIT, then
   ranks local bilingual domain concept vectors by cosine similarity to the
   question. Word/character features handle vocabulary outside the concept map;
   reuse/recency order breaks ties. The best eight enter the prompt as labelled
   untrusted data, and reuse is counted. This bounded-domain encoder requires no
   network credential and is not a general pretrained semantic model.
3. **Curate.** A fresh row is `proposed`: already used as a hint, labelled as
   such in the UI, and confirmable or rejectable by an administrator
   (`POST /memory/{id}/confirm|reject`, audited). A rejected statement is never
   used again, and re-learning it later bumps the counter instead of resurrecting
   it.

Failures here can never change an analysis outcome: extraction runs after the
analysis is published, in its own transaction, and records a loud
`analysis.memory.skipped` event when the model endpoint is not configured. A
catch-up pass in the worker loop picks up analyses whose extraction never ran,
so learning is self-healing rather than best-effort. The visible surfaces are
the 业务记忆 panel on the Ask screen (scoped to the selected metric, with
curation) and `GET /analyses/{id}/memory` on the analysis screen (what this run
read and what it produced).

Memory scope: each user has zero or one team, managed by administrators through
`GET/POST /admin/teams` and `PUT /admin/users/{id}/team` (CSRF, capability checked,
audited). No team means private memories. Migration e4b8a1c79d20 backfills existing
memories to their source owner, never to a global default. Team changes do not
reassign historical memories. List/count/curation/prompt injection and historical
analysis-memory reads all recheck scope and source grants. Extraction snapshots
the planning team and refuses a changed team; per-scope PostgreSQL transaction
locks serialize near-duplicate checks. Model extraction already has durable
claims/leases and fenced apply. Bounded cross-author load/paraphrase verification
is recorded under Operational completion; broader scale remains unverified.

## Conversational Ask and skills

Ask is a persistent conversation, not a form: `app/agent/conversation/` and the
`conversation_turns` table implement the design dated 2026-10-13.

- **Sessions keep a confirmed scope.** A session stores `resolved_context`
  (metric, baseline/current windows, dimensions, filters and a three-state
  completeness value) with a `context_version`. Each turn's model call may
  propose a scope patch (`set` and `clear`); the server merges it (explicit UI
  values beat model values, which beat inheritance). A clarification stores
  a merged draft in `pending_clarification`. The next turn starts from this
  snapshot, leaving confirmed scope intact until successful completion.
  A dimensions-only patch uses the effective metric. Invalid or excessive
  dimensions trigger clarification unless the user overrides them in the UI.
  Retries preserve the original message timestamp. Each metric in the intent
  prompt carries its timezone and local receipt date. The server resolves
  today, yesterday, last week (Monday start) and last month into half-open
  windows when the model selects those relative periods.
  The UI stores only user field overrides over the latest confirmed scope;
  untouched fields follow asynchronous updates. Filters retain their raw input
  until validation rather than being parsed on every keystroke.
- **One decision per turn, on the same terms as the analysis loop.** The intent
  call (`clarify` / `analyze` / `explain` / `help` / `unsupported`) runs outside
  any transaction, may only choose allowlisted dimensions and skill version ids,
  and never supplies SQL, tools or URLs. `explain` resolves references against
  the session's own analyses and their current grants and quotes stored evidence
  - it starts no query.
- **Turn lifecycle**: prepare (short transaction: message + turn row + queue
  entry) -> decide (model call, no locks held) -> apply (short transaction with a
  late-reply guard). At most one active turn per session is enforced by a partial
  unique index; `WAITING_INPUT` is terminal for the turn. A crashed worker
  recovers by requeueing stale turn claims; budgets are persisted, so recovery
  neither resets nor doubles the allowance.
  New turns, legacy analysis submissions, chart drilldowns and session
  configuration/archive writes use the same session row lock and busy check.
  A nonterminal legacy analysis also makes the session busy. Idempotent replays
  are resolved before the busy check; a title-only rename remains allowed.
- **Evidence is checked again when read.** Details, lists and cancellation
  responses preserve lifecycle metadata but hide reports, state, plans, context
  and step results after a dataset's discover or query grant is revoked. Reports,
  evidence and chart reads use the same grant check. Transcript explanations
  check every quoted analysis, including ownership and missing references;
  model history and recent-analysis context use the same current grants.
  Ask immediately hides charts, skill details and diagnostics on a revoked
  transcript/analysis. Shared analysis data is sanitized; in-flight chart and
  paginated-chart requests are cancelled and their caches removed, together with
  analysis memory. The full report rechecks terminal analyses every 15 seconds
  while visible; revoked reports hide evidence and memory and discard manually
  loaded SQL. Restored grants fetch fresh chart pages rather than reusing them.
  History is the latest twelve messages, presented in chronological order.
  The disabled-feature Ask fallback uses one submitted scope snapshot and one
  idempotency key; errors do not trigger a render-driven retry.
  Model memory retrieval checks the source analysis's registered dependency IDs
  against the requesting user's current grants; a memory without traceable
  dependencies is not injected. The shared knowledge list and curator workflow
  keep their existing authenticated-reader contract.
- **Skills are versioned advisory text.** `app/skills/` parses `SKILL.md` and ZIP
  packages under strict limits (closed front matter, safe YAML, path and size
  caps, deterministic content hash), stores immutable versions in `skills` /
  `skill_versions`, and never executes or imports anything from a package. A
  turn loads at most three versions in `off`/`manual`/`auto` mode, layered as
  candidate -> body -> declared references with a 24 KiB per-turn content cap,
  and records exactly what loaded or why it was skipped. The loaded text is
  injected as labelled untrusted data: any structured proposal it inspires still
  passes the same allowlist gates as model output.
  The picker includes enabled personal uploads. Manual selections may use an
  owned version for that turn without a prior session binding; an explicit empty
  selection loads nothing. Saving the selection pins exact version IDs with an
  expected context version. Auto mode considers explicitly bound personal
  versions before builtin candidates; a new upload never replaces a pinned
  version. Within those tiers, question/description lexical similarity, metric and
  dimension relevance rank candidates. Selection is restricted to offered IDs
  and revalidated against final scope. Required inputs are unioned; missing
  fields and incompatible metric constraints clarify rather than silently
  replacing explicit scope. Archived or foreign versions cannot load.
- **Budgets**: a turn has a UTC `deadline_at`, token and model-call allowances;
  the analysis it creates runs on the *remaining* sub-budget, never a fresh one.
  Child analyses persist a UTC deadline no later than the parent's. Queue waits
  and restarts cannot renew it; legacy standalone tasks derive it from creation
  time. Every phase checks it, as do query submission and report publication;
  model HTTP timeouts use the remaining absolute time. Physical model calls
  have their own cap/counter, independent of SQL/tool calls. Analysis attempts
  durably reserve up to two available physical calls and settle actual usage
  once; a last available call can succeed but cannot perform format repair.
  Legacy child budgets without that cap retain their old max_tool_calls ceiling
  as the model ceiling when resumed.
  Each model format attempt checks cumulative actual usage plus the next request
  on an isolated budget copy. Temporary adapter checks cannot accumulate on a
  mutable turn budget; the orchestrator's durable reservations stay intact until
  the caller settles aggregate usage once.
  Settlement checks actual token/call caps before mutation. Child limits are
  exact positive remainders; exhausted tokens/calls or an expired deadline cannot
  create a minimum allowance. Exhaustion during apply rolls back tentative
  submission and closes the turn as FAILED without repeating the intent call.
  Each intent preparation snapshots its own budget and advances the turn's
  checkpoint. Persisted reservations include both tokens and physical requests
  (at most two for format repair). A restarted attempt first charges unknown
  prior work conservatively; later success cannot erase it. Only the local
  current-attempt reservation is released before the adapter runs. Offline
  intent resolution reserves no model allowance.
  Worker calls carry their queue claim through prepare/apply/failure. Each short
  transaction locks the turn before validating the current unexpired queue fence;
  preparation extends the lease for two configured model timeouts plus margin.
  Apply and failure also check the preparation checkpoint and current state, so
  superseded workers cannot publish, fail or change the replacement attempt.
- **Live updates**: `GET /sessions/{id}/events` streams persisted, monotonic
  events (message/turn/analysis state, skill loads, revocations) with
  `Last-Event-ID` resume; the UI also polls, so a dropped stream degrades to
  polling instead of a stuck composer.
- The whole module sits behind `AIND_CONVERSATIONAL_ASK_ENABLED` (default off);
  with it off the turn write API answers 503 `CONVERSATIONAL_DISABLED` and the
  UI falls back to the one-shot analysis path.

Relative-date proposals validate ISO/range bounds before date arithmetic.
Invalid model dates clear only the proposed pending scope, forcing clarification
instead of reusing older dates; explicit valid UI values retain precedence.
Model failures expose exception class and optional HTTP status, without arbitrary
provider messages. Budget refusals retain their own type.

The Ask frontend omits unedited skill selections, including the first question
that creates a session, so account/session defaults apply. Explicit skill edits
still override inheritance. Unresolved retry keys are opaque UUIDs in tab-local
`sessionStorage`, scoped by account, session and original turn. They survive
failures, session navigation and reload; no question/scope/credential is stored.
A confirmed success removes that operation's key for a subsequent explicit retry
action. Invalid saved values are replaced; unavailable browser storage falls back
to in-memory recovery, which cannot survive reload. Retry waits for an identified
account so an anonymous storage namespace cannot be reused after login.

## Interface localization

`frontend/src/i18n/` owns the Chinese (`zh-CN`) and English (`en`) interface
catalog and the shared locale store. Components subscribe with `useLocale()` and
resolve labels with `t()`; stateful notices store message keys and parameters so
an already-visible notice changes language too. Interpolation is a single pass
and React renders its output as text. No HTML is injected by translations.

Interface language is chosen on `/settings` and nowhere else: the sign-in screen,
the unauthenticated gate and the top bar carry no language control, so an
unauthenticated visitor follows the stored guest preference or the browser.
Signed-out preference order is a supported `ainative.locale`
value in localStorage, then the browser language. Authenticated preference comes
from the user row; null means the browser language, without inheriting the guest
storage choice. Authenticated changes persist to the account, and storage events
notify same-account tabs to refetch authoritative preferences. Storage failures do
not prevent server persistence. Locale changes update document language/title and
rerender subscribed components without remounting routes, clearing the query
cache, resubmitting work or resetting drafts. Date/time formatting uses the
selected locale and the account's timezone (browser timezone when unset); chart display formatting uses Intl,
with exact audited Decimal strings retained in table values and tooltips.

API requests and multipart uploads include `Accept-Language`. Existing backend
contracts, error codes and stored records are unchanged. `ErrorMessage` provides
localized guidance for the backend's stable error codes and exposes the original
diagnostic with a keyboard- and touch-accessible button. Unknown error codes
fall back to their original message. SQL, identifiers, result cells, catalog
metadata, user/model prose and stored report/evidence quotations retain their
source text; automatic content translation and model response-language control
are outside this interface change. No database migration is needed.

Observed verification is recorded in `docs/acceptance.md` under the 2026-10-15
Chinese/English interface entry.

## Not built

- The shared/dashboard screens are not part of the V1 specification and were
  not invented.
- The production phases of the specification (sections 31-32): Kyuubi/Spark batch
  provider, Flink streaming jobs, MCP egress and enterprise semantics. See the
  roadmap row in `docs/todo.md`.

### 2026-10-15 concurrency and resource bounds

Query resource locking is job -> queue -> lease for claim, publication and
reconciliation; capacity locks retain global -> datasource -> user ordering.
Analysis and turn claims lock the resource before its queue and skip locked
resources. Ingestion locks the task before its queue and renews its lease
every third of the lease interval using a separate connection. It checks
ownership, token and lease expiry before publishing local URNs, task status
and queue completion in one transaction. External DataHub writes remain
outside that transaction. Analysis planning reserves its model budget and a bounded lease
in a short transaction, closes the session for the network call, then locks task
and queue again to validate owner, fencing token, lease, checkpoint and terminal
state before applying. Lost calls retain their reservation; replacement calls
reserve again. Late replies cannot publish queries or overwrite cancellation.
Memory extraction uses the same session-free network pattern with a bounded
per-analysis claim token/expiry, at most three attempts and fenced post-call writes.
Task-queue state changes use an explicit allow-table.

Optional driver plans compile both periods before enqueuing, submit inside one
savepoint and skip `AnalysisError` without leaving a half-plan. Deterministic
driver errors become report limitations; NULL eCPM breakdown cells remain NULL
and do not enter Decimal conversion.

The API buffers HTTP bodies only to its configured bound before routing; bounded
JSON mappings cannot be persisted without validation. Query result/SSE grants
include discover and query; datasource list topology is administrative only.
Frontend SSE closes on terminal stream control events; session streams restart
for a new active turn. Idle tabs poll session/transcript at 15 seconds to detect
cross-tab activity, and terminal historical analyses stop their own 3-second polls.

### Dataset deep links (2026-10-16)

The catalog links to `/datasets/:id`; the route renders the same governed detail
surface and uses the URL as its selected dataset. Reload and browser history
retain that selection. Dataset-specific form state is remounted on ID changes,
so request reasons, mutation errors and success notices do not cross datasets.
The detail GET uses the existing discover grant check; schema and lineage reads
start only after context is available. Missing or denied context renders an error
and hides the request form; secondary read failures render their own errors.
IDs are encoded as path segments in links and API reads. No API contract or
database migration changed.

### Conversation history and retry (2026-10-16)

`GET /sessions/{id}/messages?direction=backward&limit=40` returns the newest
window in chronological order. Its signed cursor binds session and direction
and pages by immutable sequence, so appending messages cannot shift old pages.
The existing forward reader remains supported. Message rows include turn status.
`POST /sessions/{id}/turns/{turn_id}/retry` requires an idempotency key and an
owned FAILED/CANCELLED origin. It freezes the original resolved scope, clears,
question, parent and loaded skill versions in a new turn; the original stays
unchanged. The normal feature/capability/busy checks still apply. The UI retains
unsent drafts, pages older history, offers retry and reads authorized analysis
diagnostics inline. On narrow screens the scope panel is a native modal dialog.

The model adapter accepts a redacted `AIND_LLM_API_KEY` injected by the cloud
secret proxy, taking precedence over the existing mounted key file. Datasource
credentials still resolve exclusively through their mounted secret references.
The management CLI can discover model IDs through authenticated `/models` and
require an exact endpoint-reported ID on a structured completion. The adapter
retains `reported_model_id` separately from the configured fallback used by older
responses; the fallback cannot satisfy identity verification. Diagnostics print
exception classes without arbitrary transport/server exception text. Cloud draft
bindings and domain rules do not apply until saved and published.

### Account preferences and session-list pagination (2026-10-16)

Migration `d2e6a9f18c40` adds `display_name`, nullable locale/timezone and
`settings_version` to users. GET `/auth/me` and login responses include these
fields. PATCH `/auth/me` is authenticated and CSRF-protected, addresses only the
current user, accepts a closed field set and requires `expected_settings_version`.
The repository locks/refreshes that user before comparing versions and applying
only provided fields. Names are bounded/trimmed; locale is en/zh-CN/null and
timezone is a ZoneInfo-validated IANA name/null. An audit records changed field
names. It cannot alter identity, roles, capabilities or passwords. Null resets
language/timezone to browser defaults; a stale save returns 409 with no write.

The settings form preserves dirty fields and their base version across background
refreshes; an explicit reload discards them. Locale and timezone notify subscribers
even when only timezone changes. Account language never overwrites guest browser
preference storage; logout and 401 reset it. Login/logout broadcasts cause other
workspace tabs to clear caches and reload. The conversation rail now follows
GET `/sessions` cursors with an infinite query, deduplicates by session ID and
exposes loading, error/retry and load-more states. Existing backend offset cursor
semantics and updated-at ordering remain unchanged.

### Spark cancellation transport isolation (2026-10-16)

A real Spark 3.5.3/Impyla 0.24.0 overlap reproduced a shared-client response swap:
CancelOperation consumed an in-flight GetOperationStatus response and the status
reader received a response with no operationState (`KeyError(None)`). Cancellation
now uses a fresh bounded connection and sends the pinned HS2 CancelOperation RPC
for the captured opaque handle; execution/status/fetch keep their own transport.
The control connection closes even on RPC failure. Cancellation before submission
stops launch; cancellation during handle publication is sent again once the handle
exists. It remains an asynchronous request, not confirmation that the server stopped.
The live regression checks CANCELED_STATE and a subsequent successful query. This
standalone NOSASL fixture does not verify shared HMS lineage or source authorization.

### Conversation management, saved SQL and password rotation (2026-10-16)

The conversation rail exposes rename and archive/restore actions to users with
analysis.create, supplies the current context version and keeps failed edits in
place. Include archived sessions changes the session-list query key/filter;
pagination and error handling apply independently to each filter. The current
archived transcript stays visible with its composer disabled and its unsent draft
retained. Restoring refetches the session and re-enables its composer; the server
continues to enforce owner, busy and version checks.

SQL workspace Saved queries is a lazy panel over the existing private CRUD API.
It names/saves the current SQL and datasource snapshot, pages/deduplicates saved
rows, loads them into the editor or deletes them. Loading clears previous result
selection and never submits a query. Missing/disabled source entries cannot load,
and loading is disabled while an execution is active. Actual query submission
continues through the same gateway/grant checks.

POST `/auth/password` accepts closed SecretStr current/new password fields,
requires authentication/CSRF, verifies the current password under a refreshed user
row lock, rejects reuse and enforces 12..1024 characters on the new password.
Failed verification is audited and bounded by the shared PostgreSQL limiter
in an account-specific bucket. Successful rotation atomically hashes the new
password, revokes all existing sessions and audits the revocation count. Response
cookies are deleted and the client clears state and returns to sign-in. Login now
locks/refreshes the user before verifying the hash and issuing a session, so a
racing old-password login either precedes rotation and is revoked, or verifies
the new hash. Passwords do not enter audit details, error responses or browser
storage. The logout route also returns the response carrying its cookie deletion.

Dedicated session SSE contract tests cover framing, JSON-safe multiline payloads,
monotonic replay, lost-owner closure and idle termination. An empty idle session
now emits stream.end immediately; the former last_sent condition incorrectly
kept it alive until max_duration if it had never published an event. Live API
regression covers that empty-session case. Quota tests reach the actual 50 owned
skills / 20 versions limits, verify SKILL_TOO_LARGE (HTTP 413) and confirm existing
content-hash replay remains idempotent at the limit.

### Closed model actions, explanations, memory scope and chart expansion (2026-10-16)

PlanningSelection chooses compare/breakdown (up to three allowlisted dimensions),
or requests consideration of the declared driver. Explicit user dimensions remain
binding. After primary query evidence is observed, ObservationSelection chooses
finish or driver_decomposition. Each stage runs prepare/reserve -> transaction-free
network -> fenced apply with checkpoint, cancellation and deadline guards. Driver
execution still needs materiality, a target, metric declaration, remaining query/
tool budgets and depth; the model cannot bypass these gates or provide arbitrary
SQL/tools/URLs/code. A refused driver emits an action-skipped event. The offline
rule path remains deterministic. This is bounded adaptive investigation, not a
general multi-tool agent. Current real-model A09 acceptance remains deferred.

The OpenAI-compatible adapter validates the closed schema locally and permits at
most one fresh format-repair request with the original prompt and same schema.
Invalid model output is never replayed as instructions. Aggregate usage and both
physical calls are counted; repair obeys remaining token/call/time limits. Analysis
planning durably reserves both possible attempts before network I/O, and lost
attempts keep their worst-case charge. Leases cover two bounded requests.

Explain resolves session ownership, current dataset grants and evidence expiry.
Templates copy baseline/current/change strings from the claim-bound calculation
artifact, never from model prose or unrelated state. Contributor and driver
templates explain the stored calculation's meaning and causal limitations. Missing
artifacts retain a nonnumeric explanation and the existing claim; unavailable or
expired references cannot supply numbers. Explanations start no new query.

ChartPanel defaults to ten groups ranked by absolute delta. Expand shows the
loaded window; load-more reads subsequent bounded pages with the existing owner/
permission checks and retryable errors. Table and bars use the same visible rows,
exact Decimal strings remain in titles, and hidden/stored-dropped counts stay
explicit. Admin datasource IDs use mono-id; result table wrapper/name classes have
styles; unused assistant message classes were removed.

### Operational completion (2026-10-16)

Migration f6a12c83d095 adds users.analysis_defaults and auth_rate_limits (33 control
tables). A closed AnalysisDefaults contract holds an active metric, at most three
unique allowed dimensions and off/auto skill mode. Version-checked profile PATCH
validates metric/dimension compatibility. New conversations snapshot these values
with account_preferences field origins; explicit skill_config wins. Existing
conversations, dates, filters and completeness are not rewritten.

POST /analyses/{id}/rerun reuses the governed creation path, requires a settled
owner-visible source report, CSRF and an idempotency key, links parent_id, and
resets completeness to unknown. Current metric compilation and worker permission/
schema checks still apply. Old reports stay immutable. Malformed old scopes fail
with a validation error rather than a server exception.

Login/password-change routes share fixed PostgreSQL failure windows. Key locks
precede user locks; first-use key allocation alone takes a capacity lock and purges
expired rows. Check, password verification, failure recording/reset and the denial
audit share a transaction, so new processes cannot reset the limit. The old local
limiter remains only for standalone callers/tests. SSE already polls persisted DB
events; no process-local fan-out was needed. Each stream now rechecks current auth
session and user, and query/analysis grants before replay. Revoked analysis events
are suppressed in session streams. This supports same-host API workers sharing
DB/results/secrets; it does not add multi-host HA.

Spark connection config admits NOSASL or PLAIN, optional TLS and CA path. PLAIN
requires TLS. Impyla receives verify_cert=True, which verifies CA and hostname;
there is no insecure toggle. Scalar parameters become SQLGlot literal AST nodes,
with exact parse round-trip equality before execution. Missing/extra/anonymous,
nested and nonfinite bindings fail closed. Unparameterized statements follow the
same check. The worker still revalidates the canonical governed statement; no
model or client adds arbitrary executable SQL through a parameter.

The standalone fixture now supports Hive CUSTOM authentication with SASL PLAIN
over verified TLS. The checked-in Scala provider compiles against the compiler
and Hive API in Spark 3.5.3, checks one random test identity with constant-time
username/salted-digest comparison and never grants a read-only policy. Generated
credentials and keystore/config files are private under ignored runtime/; existing
directories are not overwritten. Ten focused live Spark cases verify valid and
invalid credentials, TLS rejection, scalar execution and cancellation across an
independently authenticated transport. This embedded-metastore fixture does not
establish production identity-service, read-only authorization or HMS lineage.

Bounded real-service acceptance uses independent control/source databases and
3 analysis + 2 query workers. Distinct authors in one team concurrently extract
near-paraphrases through per-analysis claims and the scope transaction lock,
exercising the cross-author path rather than only one user's row lock. The
recorded two-minute sample completed 360 conversations/45 waves and 360 concurrent
extractions, leaving one memory and no active queue/lease leftovers. A separate
process test proves shared failure windows survive five fresh interpreter starts.
Overnight endurance, larger candidate sets and real-model throughput are not proven.

### External source security gates (2026-10-16)

The Spark read-only verifier uses direct authenticated TLS source connections,
independent of the platform SQL validator, to avoid mistaking gateway rejection
for source authorization. Its private owner/reader connection files must address
the same pre-created aind_authz_* namespace. Owner-seeded random tables isolate
write probes and cleanup from working data. Seven supported mutation forms must
receive recognized authorization errors, with original data/columns still readable
by both identities after every denial; missing objects, syntax errors, timeouts,
allowed writes and failed cleanup all fail the gate. The actual unprotected
PLAIN fixture correctly fails on its first INSERT and leaves no test tables.
Successful real-source authorization acceptance still requires an authorizer.

The DataHub HTTP adapter now rejects unexpected statuses, malformed GraphQL
objects, missing operation data and malformed search blocks as METADATA_UNAVAILABLE.
An explicit dataset:null remains not-found and a well-formed empty search remains
empty. Remote GraphQL/transport diagnostics are not reflected into user-facing
errors. The token helper applies the same fail-closed principle, accepts private
file/environment input and atomically replaces its private secret while preserving
extra fields. Its read-only --verify-auth mode requires explicit anonymous and
random-invalid-token HTTP denial followed by valid-token GraphQL. A separate
opt-in actual GMS integration also executes the adapter's pinned search document;
this is prepared, not proof of a deployed authenticated GMS.

### Resource preflight (2026-10-16)

The stdlib-only doctor preserves physical RAM in total_gib/total_bytes and adds
visible cgroup v1/v2 limits, current/peak usage and available v2 OOM counters.
It follows visible ancestors so an unlimited child cannot hide a tighter parent;
namespace-remapped mounts fall back to the visible mount root. Process capacity
is the minimum known physical/cgroup memory; Docker daemon memory is separately
reported and also constrains the preflight budget. Unsupported cgroup layouts
are reported unavailable, not inferred as a measured limit. Counters cover the
executor group and all its workloads, not just platform processes.

The default core budget is unchanged. --profile full selects the existing full
estimate (32 GiB RAM / 60 GiB free repository disk), and --strict returns failure
when required checks fail. make doctor-full and scripts/dev.ps1 doctor-full expose
that mode without starting services. These are conservative preflight estimates,
not proof that a deployed full stack fits a given ceiling or a measurement of the
Docker daemon's image-storage filesystem.

### Concurrent memory-use accounting (2026-10-17)

Memory reuse now increments in SQL rather than assigning a Python value read
before concurrent writers commit. Overlapping multi-memory updates take row locks
in ID order; duplicate IDs count once per invocation. Last-used timestamps never
move backward, and updates remain part of the analysis transaction, including
rollback. The warm-learning load fixture extracts after every wave and checks
that subsequent analyses actually quote the learned memory ID and that cumulative
reuse matches every warm analysis. This replaces the old extraction-only-at-end
load shape and exposes counter races that shape could not observe.
