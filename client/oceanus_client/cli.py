"""Command line interface: 'oceanus <command>'.

Covers the six workflows this client promises:

    oceanus sql "select ..." --datasource pg_demo     # query data
    oceanus jobs scheduling                            # queue / scheduling view
    oceanus jobs rerun <id>                            # rerun one task
    oceanus tables                                     # what tables exist
    oceanus lineage ads_revenue_daily                  # table lineage
    oceanus jobs modify --since ... --until ... --action rerun|cancel
"""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import __version__
from .client import DEFAULT_BASE_URL, OceanusClient
from .credentials import (
    ENV_BASE_URL,
    ENV_CSRF_TOKEN,
    ENV_PASSWORD,
    ENV_SESSION_TOKEN,
    ENV_USERNAME,
    CredentialStore,
    StoredCredential,
)
from .errors import (
    ApiError,
    ConfigError,
    OceanusError,
    QueryFailed,
    TableNotFound,
    TransportError,
    WaitTimeout,
)
from .formatting import dump_json, render_table
from .timeutil import humanize_age, iso, short
from .transport import split_base_url

EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_NOT_FOUND = 4


# ---------------------------------------------------------------------------
# argument plumbing
# ---------------------------------------------------------------------------
def _option_parser() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--url", default=argparse.SUPPRESS, help="API base URL")
    parent.add_argument("--config", default=argparse.SUPPRESS, help="credential file path")
    parent.add_argument("--timeout", type=float, default=argparse.SUPPRESS, help="HTTP timeout (s)")
    parent.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print JSON")
    return parent


def _opt(args: argparse.Namespace, name: str, default: Any = None) -> Any:
    return getattr(args, name, default)


def _context(args: argparse.Namespace) -> Tuple[OceanusClient, CredentialStore]:
    config_path = _opt(args, "config")
    store = CredentialStore(Path(config_path).expanduser() if config_path else None)
    base = _opt(args, "url") or os.environ.get(ENV_BASE_URL) or store.default_base_url()
    base = base or DEFAULT_BASE_URL
    normalized, _ = split_base_url(base)
    stored = store.get(normalized)
    token = os.environ.get(ENV_SESSION_TOKEN) or (stored.session_token if stored else None)
    csrf = os.environ.get(ENV_CSRF_TOKEN) or (stored.csrf_token if stored else None)
    client = OceanusClient(
        normalized,
        timeout=float(_opt(args, "timeout", 30.0)),
        session_token=token,
        csrf_token=csrf,
    )
    return client, store


def _emit(args: argparse.Namespace, data: Any, render) -> None:
    if _opt(args, "json", False):
        print(dump_json(data))
    else:
        text = render(data)
        if text:
            print(text)


def _parse_params(pairs: Optional[Sequence[str]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for pair in pairs or []:
        if "=" not in pair:
            raise ConfigError(f"--param expects KEY=VALUE, got {pair!r}")
        key, raw = pair.split("=", 1)
        key = key.strip()
        if not key:
            raise ConfigError("--param needs a non-empty key")
        try:
            result[key] = json.loads(raw)
        except json.JSONDecodeError:
            result[key] = raw
    return result


def _datasource_names(client: OceanusClient) -> Dict[str, str]:
    try:
        return {str(item.get("id")): str(item.get("name")) for item in client.catalog.datasources()}
    except OceanusError:
        return {}


# ---------------------------------------------------------------------------
# auth commands
# ---------------------------------------------------------------------------
def cmd_login(args: argparse.Namespace) -> int:
    store = CredentialStore(Path(args.config).expanduser() if _opt(args, "config") else None)
    base = _opt(args, "url") or os.environ.get(ENV_BASE_URL) or store.default_base_url()
    base = base or DEFAULT_BASE_URL
    client = OceanusClient(base, timeout=float(_opt(args, "timeout", 30.0)))
    username = args.username or os.environ.get(ENV_USERNAME)
    if not username:
        raise ConfigError("--username (or OCEANUS_USERNAME) is required")
    password = _read_password(args)
    profile = client.login(username, password)
    token = client.session_token()
    if not token:
        raise ConfigError("login succeeded but the platform returned no session cookie")
    store.put(
        StoredCredential(
            base_url=client.base_url,
            username=profile.username,
            session_token=token,
            csrf_token=client.csrf_token or "",
        )
    )
    data = {
        "base_url": client.base_url,
        "username": profile.username,
        "roles": profile.roles,
        "capabilities": profile.capabilities,
        "csrf_token": "stored",
    }
    _emit(
        args,
        data,
        lambda payload: (
            f"logged in to {payload['base_url']} as {payload['username']} "
            f"(roles: {', '.join(payload['roles']) or 'none'})"
        ),
    )
    return EXIT_OK


def _read_password(args: argparse.Namespace) -> str:
    if args.password:
        return args.password
    env_name = args.password_env or ENV_PASSWORD
    if os.environ.get(env_name):
        return os.environ[env_name]
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    if not sys.stdin.isatty():
        raise ConfigError("no password available: set OCEANUS_PASSWORD or pass --password-stdin")
    return getpass.getpass("Password: ")


def cmd_logout(args: argparse.Namespace) -> int:
    client, store = _context(args)
    try:
        client.logout()
    except ApiError as exc:
        if not exc.is_auth_error:
            raise
    removed = store.drop(client.base_url)
    _emit(args, {"base_url": client.base_url, "removed": removed}, lambda payload: (
        f"logged out of {payload['base_url']}" if payload["removed"] else f"no stored session for {payload['base_url']}"
    ))
    return EXIT_OK


def cmd_whoami(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    profile = client.me(refresh=True)
    data = {
        "base_url": client.base_url,
        "username": profile.username,
        "display_name": profile.display_name,
        "roles": profile.roles,
        "capabilities": profile.capabilities,
        "locale": profile.locale,
        "timezone": profile.timezone,
    }

    def render(payload: Dict[str, Any]) -> str:
        lines = [
            f"username: {payload['username']}",
            f"roles: {', '.join(payload['roles']) or 'none'}",
            f"capabilities: {', '.join(payload['capabilities']) or 'none'}",
        ]
        if payload.get("timezone"):
            lines.append(f"timezone: {payload['timezone']}")
        return "\n".join(lines)

    _emit(args, data, render)
    return EXIT_OK


# ---------------------------------------------------------------------------
# catalog commands
# ---------------------------------------------------------------------------
def cmd_datasources(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    items = client.catalog.datasources()
    data = items

    def render(rows: List[Dict[str, Any]]) -> str:
        table = render_table(
            ["NAME", "KIND", "ENABLED", "HEALTH", "ID"],
            [
                [
                    item.get("name"),
                    item.get("kind"),
                    item.get("enabled"),
                    item.get("health_status"),
                    str(item.get("id", ""))[:8],
                ]
                for item in rows
            ],
        )
        return f"{table}\n({len(rows)} datasource(s))"

    _emit(args, data, render)
    return EXIT_OK


def cmd_tables(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    max_items = None if args.all else args.limit
    tables = client.tables(
        q=args.q,
        datasource=args.datasource,
        schema=args.schema,
        domain=args.domain,
        max_items=max_items,
    )
    names = _datasource_names(client)
    data = [
        {
            "id": table.id,
            "table": table.qualified_name,
            "schema": table.schema_name,
            "datasource": names.get(table.datasource_id, table.datasource_id),
            "domain": table.domain,
            "object_type": table.object_type,
            "sync_status": table.sync_status,
            "active": table.active,
        }
        for table in tables
    ]

    def render(rows: List[Dict[str, Any]]) -> str:
        table = render_table(
            ["TABLE", "SCHEMA", "DATASOURCE", "DOMAIN", "TYPE", "SYNC"],
            [
                [
                    row["table"],
                    row["schema"] or "-",
                    row["datasource"],
                    row["domain"] or "-",
                    row["object_type"],
                    row["sync_status"],
                ]
                for row in rows
            ],
        )
        return f"{table}\n({len(rows)} table(s) listed; use --all to keep paging)"

    _emit(args, data, render)
    return EXIT_OK


def cmd_lineage(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    table = client.catalog.resolve(args.table, datasource=args.datasource, schema=args.schema)
    lineage = client.catalog.lineage(table.id, direction=args.direction, depth=args.depth)
    data = {
        "table": {
            "id": table.id,
            "name": table.qualified_name,
            "datasource_id": table.datasource_id,
        },
        "lineage": lineage.payload,
    }

    def render(payload: Dict[str, Any]) -> str:
        info = payload["table"]
        body = payload["lineage"]
        lines = [
            f"table: {info['name']} (dataset {info['id']})",
            f"status: {body.get('status')}  direction: {body.get('direction')}  "
            f"depth: {body.get('depth')}  filtered: {body.get('filtered_nodes', 0)}",
        ]
        if body.get("message"):
            lines.append(f"message: {body['message']}")
        edges = body.get("edges") or []
        nodes = body.get("nodes") or []
        names = {node.get("urn"): node for node in nodes}
        if edges:
            lines.append("edges:")
            for edge in edges:
                source = names.get(edge.get("source"), {})
                target = names.get(edge.get("target"), {})
                lines.append(
                    f"  {_display(source, edge.get('source'))} -> "
                    f"{_display(target, edge.get('target'))}  [{edge.get('label')}]"
                )
        if nodes:
            lines.append("nodes:")
            for node in nodes:
                lines.append(
                    f"  {_display(node, node.get('urn'))}  label={node.get('label')}  "
                    f"degree={node.get('degree')}  mapped={'yes' if node.get('mapped') else 'no'}"
                )
        evidence = body.get("analysis_evidence") or []
        if evidence:
            lines.append("analysis evidence:")
            for item in evidence:
                lines.append(
                    f"  {item.get('query_id')}  {item.get('status')}  {item.get('created_at') or ''}"
                )
        return "\n".join(lines)

    _emit(args, data, render)
    return EXIT_OK


def _display(node: Mapping[str, Any], fallback: Any) -> str:
    if not isinstance(node, Mapping):
        return str(fallback)
    name = str(node.get("name") or "")
    namespace = str(node.get("namespace") or "")
    if not name:
        return str(fallback)
    return f"{namespace}.{name}" if namespace else name


# ---------------------------------------------------------------------------
# query data
# ---------------------------------------------------------------------------
def cmd_sql(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    sql_text = sys.stdin.read() if args.sql == "-" else args.sql
    if not str(sql_text).strip():
        raise ConfigError("sql is empty")
    parameters = _parse_params(args.param)
    limits: Dict[str, Any] = {}
    if args.max_rows:
        limits["max_rows"] = int(args.max_rows)
    if args.query_timeout:
        limits["timeout_seconds"] = int(args.query_timeout)

    result = client.queries.run(
        sql_text,
        datasource=args.datasource,
        parameters=parameters,
        limits=limits or None,
        purpose=args.purpose,
        timeout=float(args.wait),
        max_rows=int(args.max_rows) if args.max_rows else None,
    )

    if args.format == "json":
        payload = {
            "query_id": result.query_id,
            "status": result.status,
            "columns": [{"name": column.name, "type": column.type} for column in result.columns],
            "rows": result.rows,
            "row_count": result.row_count,
            "truncated": result.truncated,
            "warnings": result.warnings,
            "expires_at": iso(result.expires_at) if result.expires_at else None,
        }
        text = dump_json(payload)
        if args.out:
            Path(args.out).write_text(text + "\n", encoding="utf-8")
            print(f"wrote {len(result)} row(s) to {args.out}")
        else:
            print(text)
        return EXIT_OK

    if args.format == "csv":
        if args.out:
            written = result.to_csv(args.out)
            print(f"wrote {written} row(s) to {args.out}")
        else:
            writer = csv.writer(sys.stdout)
            writer.writerow(result.names)
            writer.writerows([["" if value is None else value for value in row] for row in result.rows])
        _print_warnings(result.warnings)
        return EXIT_OK

    table_text = render_table(result.names, result.rows)
    footer = (
        f"({len(result)} row(s) shown, query reports {result.row_count}; "
        f"pages={result.pages}; truncated={'yes' if result.truncated else 'no'})"
    )
    text = f"{table_text}\n{footer}"
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"wrote {len(result)} row(s) to {args.out}")
    else:
        print(text)
    _print_warnings(result.warnings)
    return EXIT_OK


def _print_warnings(warnings: Sequence[str]) -> None:
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------
def cmd_jobs_list(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    tasks = client.tasks.list(
        kind=args.kind,
        status=args.status,
        since=args.since,
        until=args.until,
        limit=args.limit,
        scan=args.scan,
    )
    data = [task.as_dict() for task in tasks]

    def render(rows: List[Dict[str, Any]]) -> str:
        table = render_table(
            ["KIND", "ID", "STATUS", "CREATED(UTC)", "AGE", "ATT", "TITLE"],
            [
                [
                    row["kind"],
                    row["id"][:8],
                    row["status"],
                    short(_parse(row["created_at"])),
                    humanize_age(_age(row["created_at"])),
                    row["attempt"],
                    row["title"],
                ]
                for row in rows
            ],
        )
        return f"{table}\n({len(rows)} task(s))"

    _emit(args, data, render)
    return EXIT_OK


def _parse(value: str):
    from .timeutil import parse_when

    return parse_when(value)


def _age(value: str) -> int:
    from .timeutil import age_seconds

    return age_seconds(_parse(value))


def cmd_jobs_scheduling(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    snapshot = client.tasks.scheduling(kind=args.kind, scan=args.scan)
    data = snapshot.as_dict()

    def render(payload: Dict[str, Any]) -> str:
        server = payload.get("server") or {}
        checks = server.get("checks") or {}
        lines = [
            f"server: {server.get('status')}",
        ]
        for key in ("control_db", "queries_running", "queries_queued"):
            if key in checks:
                lines.append(f"  {key}: {checks[key]}")
        if server.get("error"):
            lines.append(f"  error: {server['error']}")
        lines.append(f"my queued: {len(payload.get('queued') or [])}  "
                     f"my running: {len(payload.get('running') or [])}  "
                     f"my waiting: {len(payload.get('waiting') or [])}  "
                     f"scanned: {payload.get('scanned')}")
        sections = (
            ("QUEUED", payload.get("queued") or []),
            ("RUNNING", payload.get("running") or []),
            ("WAITING FOR INPUT", payload.get("waiting") or []),
        )
        for title, rows in sections:
            if not rows:
                continue
            lines.append(title.lower() + ":")
            table = render_table(
                ["POS", "KIND", "ID", "STATUS", "AGE", "TITLE"],
                [
                    [
                        slot["position"],
                        slot["task"]["kind"],
                        slot["task"]["id"][:8],
                        slot["task"]["status"],
                        humanize_age(slot["age_seconds"]),
                        slot["task"]["title"],
                    ]
                    for slot in rows
                ],
            )
            lines.append(table)
        counts = payload.get("counts") or {}
        for kind in ("query", "analysis"):
            bucket = counts.get(kind) or {}
            if bucket:
                summary = "  ".join(f"{status}={count}" for status, count in sorted(bucket.items()))
                lines.append(f"{kind} statuses: {summary}")
        for note in payload.get("notes") or []:
            lines.append(f"note: {note}")
        return "\n".join(lines)

    _emit(args, data, render)
    return EXIT_OK


def cmd_jobs_show(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    task = client.tasks.get(args.id, args.kind)
    data = {"kind": task.kind, "task": task.payload}

    def render(payload: Dict[str, Any]) -> str:
        body = payload["task"]
        kind = payload["kind"]
        lines = [
            f"kind: {kind}",
            f"id: {body.get('id')}",
            f"status: {body.get('status')}",
            f"created_at: {body.get('created_at')}",
            f"started_at: {body.get('started_at') or '-'}",
            f"finished_at: {body.get('finished_at') or '-'}",
        ]
        if kind == "query":
            lines.extend(
                [
                    f"datasource_id: {body.get('datasource_id')}",
                    f"purpose: {body.get('purpose')}",
                    f"attempt: {body.get('attempt')}",
                    f"limits: {json.dumps(body.get('limits') or {}, sort_keys=True)}",
                    f"parameters: {json.dumps(body.get('parameters') or {}, sort_keys=True)}",
                    f"sql: {' '.join(str(body.get('sql') or '').split())}",
                ]
            )
            result = body.get("result") or {}
            if result:
                lines.append(
                    f"result: rows={result.get('row_count')} bytes={result.get('byte_count')} "
                    f"truncated={result.get('truncated')} expires={result.get('expires_at')}"
                )
        else:
            lines.extend(
                [
                    f"session_id: {body.get('session_id')}",
                    f"parent_id: {body.get('parent_id') or '-'}",
                    f"question: {body.get('question')}",
                    f"context: {json.dumps(body.get('context') or {}, sort_keys=True, ensure_ascii=False)}",
                ]
            )
            report = body.get("final_report")
            lines.append(f"final_report: {'present' if report else 'none'}")
            if body.get("status") in {"FAILED", "PARTIAL"}:
                lines.append(
                    "note: this task detail carries no error object; open the session "
                    "diagnostics in the UI for the failure text"
                )
        if body.get("error"):
            lines.append(f"error: {json.dumps(body['error'], ensure_ascii=False)}")
        return "\n".join(lines)

    _emit(args, data, render)
    return EXIT_OK


def cmd_jobs_rerun(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    parameters = _parse_params(args.param)
    task = client.tasks.rerun(args.id, parameters=parameters or None)
    if args.wait:
        task = client.tasks.wait(task, timeout=float(args.wait))
    _emit(args, task.as_dict(), lambda payload: (
        f"rerun submitted: {payload['kind']} {payload['id']} ({payload['status']})"
        + ("" if args.wait else " - follow with 'oceanus jobs show " + payload["id"] + "'")
    ))
    return EXIT_OK


def cmd_jobs_cancel(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    task = client.tasks.cancel(args.id)
    _emit(args, task.as_dict(), lambda payload: (
        f"cancel requested: {payload['kind']} {payload['id']} ({payload['status']})"
    ))
    return EXIT_OK


def cmd_jobs_modify(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    if not args.dry_run and not args.yes:
        if sys.stdin.isatty():
            try:
                answer = input(f"{args.action} every task in {args.since} .. {args.until}? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in {"y", "yes"}:
                raise ConfigError("refusing to mutate without --yes (use --dry-run to preview)")
        else:
            raise ConfigError("refusing to mutate without --yes (use --dry-run to preview)")
    parameters = _parse_params(args.param)
    report = client.tasks.modify_window(
        args.since,
        args.until,
        action=args.action,
        kind=args.kind,
        status=args.status,
        dry_run=args.dry_run,
        limit=args.limit,
        scan=args.scan,
        parameters=parameters or None,
    )
    data = report.as_dict()

    def render(payload: Dict[str, Any]) -> str:
        table = render_table(
            ["KIND", "ID", "STATUS", "OUTCOME", "DETAIL", "NEW"],
            [
                [
                    item["task"]["kind"],
                    item["task"]["id"][:8],
                    item["task"]["status"],
                    item["outcome"],
                    item["detail"] or "",
                    (item["new_task_id"] or "")[:8],
                ]
                for item in payload["items"]
            ],
        )
        header = f"{payload['action']} window {payload['since']} .. {payload['until']}"
        if payload["dry_run"]:
            header += " (dry-run)"
        footer = (
            f"matched={payload['matched']} applied={payload['applied']} "
            f"skipped={payload['skipped']} failed={payload['failed']} "
            f"scanned={payload['scanned']}"
        )
        if payload.get("truncated"):
            footer += (
                "\nPARTIAL: the --scan budget stopped the batch before the window was "
                "covered; raise --scan or narrow the window"
            )
        if payload.get("limit_reached"):
            footer += (
                f"\nLIMITED: --limit stopped after {payload['matched']} task(s); the window "
                "may contain more (deliberate cap, not a failure)"
            )
        return f"{header}\n{table}\n{footer}"

    _emit(args, data, render)
    return EXIT_FAILURE if (report.failed or report.truncated) else EXIT_OK


def cmd_jobs_retime(args: argparse.Namespace) -> int:
    client, _ = _context(args)
    completeness = args.completeness
    task = client.tasks.retime(
        args.id,
        current_start=args.current_start,
        current_end=args.current_end,
        baseline_start=args.baseline_start,
        baseline_end=args.baseline_end,
        question=args.question,
        completeness=completeness,
        data_complete=True if completeness == "complete" else None,
    )
    if args.wait:
        task = client.tasks.wait(task, timeout=float(args.wait))
    _emit(args, task.as_dict(), lambda payload: (
        f"retimed analysis submitted: {payload['id']} ({payload['status']})"
    ))
    return EXIT_OK


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    options = _option_parser()
    parser = argparse.ArgumentParser(
        prog="oceanus",
        description="Client for the Oceanus governed data platform",
        parents=[options],
    )
    parser.add_argument("--version", action="version", version=f"oceanus-client {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", parents=[options], help="authenticate and store the session")
    login.add_argument("--username")
    login.add_argument("--password")
    login.add_argument("--password-stdin", action="store_true")
    login.add_argument("--password-env", default=ENV_PASSWORD)
    login.set_defaults(handler=cmd_login)

    logout = sub.add_parser("logout", parents=[options], help="revoke and forget the session")
    logout.set_defaults(handler=cmd_logout)

    whoami = sub.add_parser("whoami", parents=[options], help="show the current identity")
    whoami.set_defaults(handler=cmd_whoami)

    datasources = sub.add_parser("datasources", parents=[options], help="list datasources")
    datasources.set_defaults(handler=cmd_datasources)

    tables = sub.add_parser("tables", parents=[options], help="list catalog tables")
    tables.add_argument("--q", help="substring filter")
    tables.add_argument("--datasource")
    tables.add_argument("--schema")
    tables.add_argument("--domain")
    tables.add_argument("--limit", type=int, default=50)
    tables.add_argument("--all", action="store_true", help="page through the whole catalog")
    tables.set_defaults(handler=cmd_tables)

    lineage = sub.add_parser("lineage", parents=[options], help="show a table's lineage")
    lineage.add_argument("table")
    lineage.add_argument("--direction", choices=["upstream", "downstream"], default="upstream")
    lineage.add_argument("--depth", type=int, default=1)
    lineage.add_argument("--datasource")
    lineage.add_argument("--schema")
    lineage.set_defaults(handler=cmd_lineage)

    sql = sub.add_parser("sql", parents=[options], help="run a read-only SQL query")
    sql.add_argument("sql", help="SQL text, or - to read stdin")
    sql.add_argument("--datasource", required=True)
    sql.add_argument("--param", action="append", metavar="KEY=VALUE")
    sql.add_argument("--max-rows", type=int)
    sql.add_argument("--query-timeout", type=int, help="server-side seconds")
    sql.add_argument("--wait", type=float, default=180.0, help="client wait budget (s)")
    sql.add_argument("--purpose", choices=["query", "explain"], default="query")
    sql.add_argument("--format", choices=["table", "csv", "json"], default="table")
    sql.add_argument("--out")
    sql.set_defaults(handler=cmd_sql)

    jobs = sub.add_parser("jobs", parents=[options], help="inspect and mutate tasks")
    jobs_sub = jobs.add_subparsers(dest="jobs_command", required=True)

    listing = jobs_sub.add_parser("list", parents=[options], help="list query/analysis tasks")
    listing.add_argument("--kind", choices=["query", "analysis", "all"], default="all")
    listing.add_argument("--status")
    listing.add_argument("--since")
    listing.add_argument("--until")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--scan", type=int, default=1000)
    listing.set_defaults(handler=cmd_jobs_list)

    scheduling = jobs_sub.add_parser(
        "scheduling", parents=[options], help="queue and worker view derived from the live API"
    )
    scheduling.add_argument("--kind", choices=["query", "analysis", "all"], default="all")
    scheduling.add_argument("--scan", type=int, default=200)
    scheduling.set_defaults(handler=cmd_jobs_scheduling)

    show = jobs_sub.add_parser("show", parents=[options], help="show one task")
    show.add_argument("id")
    show.add_argument("--kind", choices=["query", "analysis", "auto"], default="auto")
    show.set_defaults(handler=cmd_jobs_show)

    rerun = jobs_sub.add_parser("rerun", parents=[options], help="rerun a settled task")
    rerun.add_argument("id")
    rerun.add_argument("--param", action="append", metavar="KEY=VALUE")
    rerun.add_argument("--wait", type=float, help="poll until settled (seconds)")
    rerun.set_defaults(handler=cmd_jobs_rerun)

    cancel = jobs_sub.add_parser("cancel", parents=[options], help="cancel a live task")
    cancel.add_argument("id")
    cancel.set_defaults(handler=cmd_jobs_cancel)

    modify = jobs_sub.add_parser(
        "modify", parents=[options], help="mutate every task created inside a time window"
    )
    modify.add_argument("--since", required=True)
    modify.add_argument("--until", required=True)
    modify.add_argument("--action", choices=["cancel", "rerun"], default="cancel")
    modify.add_argument("--kind", choices=["query", "analysis", "all"], default="all")
    modify.add_argument("--status")
    modify.add_argument("--limit", type=int)
    modify.add_argument("--scan", type=int, default=1000)
    modify.add_argument("--param", action="append", metavar="KEY=VALUE")
    modify.add_argument("--dry-run", action="store_true")
    modify.add_argument("--yes", action="store_true")
    modify.set_defaults(handler=cmd_jobs_modify)

    retime = jobs_sub.add_parser(
        "retime", parents=[options], help="rewrite an analysis date window and submit it"
    )
    retime.add_argument("id")
    retime.add_argument("--current-start", required=True)
    retime.add_argument("--current-end", required=True)
    retime.add_argument("--baseline-start")
    retime.add_argument("--baseline-end")
    retime.add_argument("--question")
    retime.add_argument("--completeness", choices=["unknown", "complete", "incomplete"])
    retime.add_argument("--wait", type=float)
    retime.set_defaults(handler=cmd_jobs_retime)

    return parser


def _normalize_argv(argv: List[str]) -> List[str]:
    """Accept '--since -2h' (argparse would read -2h as an option)."""

    merged: List[str] = []
    index = 0
    value_flags = {"--since", "--until"}
    while index < len(argv):
        token = argv[index]
        if (
            token in value_flags
            and index + 1 < len(argv)
            and argv[index + 1].startswith("-")
            and not argv[index + 1].startswith("--")
        ):
            merged.append(f"{token}={argv[index + 1]}")
            index += 2
            continue
        merged.append(token)
        index += 1
    return merged


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    parser = build_parser()
    args = parser.parse_args(_normalize_argv(list(argv) if argv is not None else sys.argv[1:]))
    try:
        return int(args.handler(args))
    except ApiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_AUTH if exc.is_auth_error else (EXIT_NOT_FOUND if exc.is_not_found else EXIT_FAILURE)
    except QueryFailed as exc:
        print(f"query failed: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    except TableNotFound as exc:
        print(f"not found: {exc}", file=sys.stderr)
        return EXIT_NOT_FOUND
    except WaitTimeout as exc:
        print(f"timeout: {exc}; run 'oceanus jobs show {exc.task_id}' to continue watching", file=sys.stderr)
        return EXIT_FAILURE
    except ConfigError as exc:
        print(f"usage: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except TransportError as exc:
        print(f"network: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    except OceanusError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAILURE
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
