from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Sequence

from assetledger.db import DEFAULT_DB_PATH, get_connection, init_db
from assetledger.exporters import export_assets_csv
from assetledger.services import (
    VALID_STATUSES,
    add_asset,
    delete_asset,
    get_summary,
    import_assets_csv,
    list_assets,
    list_racks,
    move_asset,
    seed_demo_data,
)
from assetledger.web import serve


def _format_table(rows: list[dict]) -> str:
    if not rows:
        return "No assets found."

    headers = ("SERIAL", "MODEL", "CATEGORY", "STATUS", "RACK")
    data = [
        (
            str(r["serial_no"]),
            str(r["model"]),
            str(r["category"]),
            str(r["status"]),
            str(r["rack_name"] or "-"),
        )
        for r in rows
    ]
    widths = [
        max(len(headers[i]), *(len(row[i]) for row in data))
        for i in range(len(headers))
    ]

    def fmt_row(vals: tuple[str, ...]) -> str:
        return "  ".join(val.ljust(widths[i]) for i, val in enumerate(vals))

    lines = [fmt_row(headers), "  ".join("-" * w for w in widths)]
    lines.extend(fmt_row(row) for row in data)
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="assetledger",
        description="Minimalist SQLite hardware and asset inventory CLI.",
    )
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help=f"Path to SQLite database (default: {DEFAULT_DB_PATH})",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    init_p = subparsers.add_parser("init", help="Initialize the SQLite database schema.")
    init_p.add_argument("--seed", action="store_true", help="Populate sample datacenter assets if empty.")

    add_p = subparsers.add_parser("add", help="Add a new hardware asset.")
    add_p.add_argument("--serial", required=True, help="Unique asset serial number.")
    add_p.add_argument("--model", required=True, help="Hardware model name.")
    add_p.add_argument("--category", required=True, help="Asset category (e.g. server, switch).")
    add_p.add_argument(
        "--status",
        default="in_stock",
        choices=VALID_STATUSES,
        help="Initial asset status.",
    )
    add_p.add_argument("--rack", default=None, help="Optional rack name.")
    add_p.add_argument("--location", default="", help="Optional rack location.")
    add_p.add_argument("--note", default="", help="Optional audit log note.")

    list_p = subparsers.add_parser("list", help="List assets with optional filters.")
    list_p.add_argument("--status", choices=VALID_STATUSES, help="Filter by status.")
    list_p.add_argument("--category", help="Filter by category.")
    list_p.add_argument("--rack", help="Filter by rack name.")
    list_p.add_argument("--search", help="Search by serial or model.")

    move_p = subparsers.add_parser("move", help="Move an asset to a rack or unassign it.")
    move_p.add_argument("--serial", required=True, help="Asset serial number.")
    rack_group = move_p.add_mutually_exclusive_group(required=True)
    rack_group.add_argument("--rack", help="Target rack name.")
    rack_group.add_argument("--unassign", action="store_true", help="Remove asset from its rack.")
    move_p.add_argument("--status", choices=VALID_STATUSES, help="Optional new status.")
    move_p.add_argument("--note", default="", help="Optional audit log note.")

    del_p = subparsers.add_parser("delete", help="Delete an asset by serial number.")
    del_p.add_argument("--serial", required=True, help="Asset serial number.")

    subparsers.add_parser("racks", help="List racks and asset counts.")
    subparsers.add_parser("summary", help="Show inventory counts by status, category, and rack.")

    export_p = subparsers.add_parser("export", help="Export inventory records.")
    export_p.add_argument("--format", required=True, choices=["csv"], help="Export format.")
    export_p.add_argument("--out", default=None, help="Output file path (defaults to stdout).")
    export_p.add_argument("--status", choices=VALID_STATUSES, help="Filter by status.")
    export_p.add_argument("--category", help="Filter by category.")
    export_p.add_argument("--rack", help="Filter by rack name.")

    import_p = subparsers.add_parser("import", help="Bulk import assets from a CSV file.")
    import_p.add_argument("--file", required=True, help="Path to CSV file.")

    serve_p = subparsers.add_parser("serve", help="Start the REST API and Web UI server.")
    serve_p.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1).")
    serve_p.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000).")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            init_db(args.db)
            print(f"Initialized database at {args.db}")
            if args.seed:
                with closing(get_connection(args.db)) as conn:
                    count = seed_demo_data(conn)
                print(f"Seeded {count} demo assets.")
            return 0

        if args.command == "serve":
            serve(db_path=args.db, host=args.host, port=args.port)
            return 0

        with closing(get_connection(args.db)) as conn:
            if args.command == "add":
                asset = add_asset(
                    conn,
                    serial_no=args.serial,
                    model=args.model,
                    category=args.category,
                    status=args.status,
                    rack_name=args.rack,
                    note=args.note,
                    rack_location=args.location,
                )
                print(
                    f"Added {asset['serial_no']} ({asset['model']}) "
                    f"[{asset['status']}] rack={asset['rack_name'] or '-'}"
                )
            elif args.command == "list":
                assets = list_assets(
                    conn,
                    status=args.status,
                    category=args.category,
                    rack_name=args.rack,
                    search=args.search,
                )
                print(_format_table(assets))
            elif args.command == "move":
                target_rack = None if args.unassign else args.rack
                asset = move_asset(
                    conn,
                    serial_no=args.serial,
                    to_rack_name=target_rack,
                    status=args.status,
                    note=args.note,
                )
                print(
                    f"Moved {asset['serial_no']} -> rack={asset['rack_name'] or '-'} "
                    f"[{asset['status']}]"
                )
            elif args.command == "delete":
                removed = delete_asset(conn, args.serial)
                print(f"Deleted {removed['serial_no']} ({removed['model']})")
            elif args.command == "racks":
                racks = list_racks(conn)
                if not racks:
                    print("No racks found.")
                else:
                    for r in racks:
                        loc = f" ({r['location']})" if r["location"] else ""
                        print(f"{r['name']}{loc}: {r['asset_count']} assets")
            elif args.command == "summary":
                summary = get_summary(conn)
                print(f"Total assets: {summary['total']}")
                for label, key in (
                    ("By status", "by_status"),
                    ("By category", "by_category"),
                    ("By rack", "by_rack"),
                ):
                    print(f"\n{label}:")
                    if not summary[key]:
                        print("  (none)")
                    else:
                        for name, count in summary[key].items():
                            print(f"  {name}: {count}")
            elif args.command == "export":
                assets = list_assets(
                    conn,
                    status=args.status,
                    category=args.category,
                    rack_name=args.rack,
                )
                if args.out:
                    export_assets_csv(assets, args.out)
                    print(f"Exported {len(assets)} assets to {args.out}")
                else:
                    sys.stdout.write(export_assets_csv(assets))
            elif args.command == "import":
                csv_text = Path(args.file).read_text(encoding="utf-8")
                result = import_assets_csv(conn, csv_text)
                print(f"Imported {result['imported']} assets (skipped {len(result['skipped'])})")
        return 0
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
