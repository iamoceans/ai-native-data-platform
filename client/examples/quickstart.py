"""Run the six client workflows against a live stack.

    export OCEANUS_BASE_URL=http://127.0.0.1:8000
    export OCEANUS_USERNAME=admin
    export OCEANUS_PASSWORD=...
    PYTHONPATH=client python client/examples/quickstart.py --datasource pg_demo

The script is read-only unless --mutate is passed (then it only previews a window
mutation with dry_run=True; nothing is changed).
"""

from __future__ import annotations

import argparse
import os

from oceanus_client import OceanusClient


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--datasource", default=os.environ.get("OCEANUS_DATASOURCE", "pg_demo"))
    parser.add_argument("--table", default=os.environ.get("OCEANUS_TABLE", "ads_revenue_daily"))
    parser.add_argument("--mutate", action="store_true", help="also print a dry-run window plan")
    args = parser.parse_args()

    base = os.environ.get("OCEANUS_BASE_URL", "http://127.0.0.1:8000")
    username = os.environ.get("OCEANUS_USERNAME")
    password = os.environ.get("OCEANUS_PASSWORD")
    if not username or not password:
        raise SystemExit("set OCEANUS_USERNAME and OCEANUS_PASSWORD")

    with OceanusClient(base) as client:
        profile = client.login(username, password)
        print(f"# signed in as {profile.username} ({', '.join(profile.roles)})")

        tables = client.tables(limit=10)
        print(f"# tables visible: {len(tables)} (first page)")
        for table in tables[:5]:
            print(f"  {table.qualified_name}  [{table.object_type}]")

        table = client.catalog.resolve(args.table)
        lineage = client.catalog.lineage(table.id, depth=2)
        print(f"# lineage of {table.qualified_name}: {lineage.status}")
        for edge in lineage.edges:
            print(f"  {lineage.name_by_urn(edge['source'])} -> {lineage.name_by_urn(edge['target'])}")

        result = client.sql(
            f"select * from {table.object_name} limit 5", datasource=args.datasource
        )
        print(f"# query {result.query_id}: {len(result)} row(s), {result.pages} page(s)")
        print("  " + "  ".join(result.names))
        for row in result.rows:
            print("  " + "  ".join("" if value is None else str(value) for value in row))

        snapshot = client.tasks.scheduling()
        print(
            f"# server {snapshot.server.get('status')}, queued={len(snapshot.queued)}, "
            f"running={len(snapshot.running)}"
        )

        if args.mutate:
            report = client.tasks.modify_window("-24h", "now", action="cancel", dry_run=True)
            planned = sum(1 for item in report.items if item.outcome == "planned")
            print(f"# dry-run: matched={report.matched} planned={planned}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
