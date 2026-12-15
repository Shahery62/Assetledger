from __future__ import annotations

import csv
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path

from assetledger import cli
from assetledger.db import get_connection, init_db
from assetledger.exporters import export_assets_csv
from assetledger.services import add_asset, get_summary, list_assets, move_asset


class AssetLedgerServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "test_inventory.db"
        init_db(self.db_path)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_wal_and_foreign_keys_enabled(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        self.assertEqual(journal_mode.lower(), "wal")
        self.assertEqual(foreign_keys, 1)

    def test_add_asset_creates_rack_and_audit_log(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            asset = add_asset(
                conn,
                serial_no="SRV-001",
                model="PowerEdge R750",
                category="server",
                status="deployed",
                rack_name="RACK-A1",
                note="Initial rack mount",
            )
            logs = conn.execute(
                "SELECT action, from_rack_id, to_rack_id, note FROM audit_logs WHERE asset_id = ?;",
                (asset["id"],),
            ).fetchall()

        self.assertEqual(asset["serial_no"], "SRV-001")
        self.assertEqual(asset["rack_name"], "RACK-A1")
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["action"], "created")
        self.assertIsNone(logs[0]["from_rack_id"])
        self.assertEqual(logs[0]["to_rack_id"], asset["rack_id"])
        self.assertEqual(logs[0]["note"], "Initial rack mount")

    def test_duplicate_serial_raises_integrity_error(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            add_asset(conn, "SW-100", "Catalyst 9300", "switch")
            with self.assertRaises(sqlite3.IntegrityError):
                add_asset(conn, "SW-100", "Catalyst 9300", "switch")

    def test_list_assets_filters(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            add_asset(conn, "SRV-001", "R750", "server", "deployed", "RACK-A1")
            add_asset(conn, "SW-001", "C9300", "switch", "in_stock", None)
            add_asset(conn, "SRV-002", "R650", "server", "maintenance", "RACK-B2")

            servers = list_assets(conn, category="server")
            rack_a1 = list_assets(conn, rack_name="RACK-A1")
            in_stock = list_assets(conn, status="in_stock")

        self.assertEqual([a["serial_no"] for a in servers], ["SRV-001", "SRV-002"])
        self.assertEqual([a["serial_no"] for a in rack_a1], ["SRV-001"])
        self.assertEqual([a["serial_no"] for a in in_stock], ["SW-001"])

    def test_move_asset_updates_rack_status_and_audit_log(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            created = add_asset(conn, "SRV-010", "DL380", "server", "in_stock", "RACK-A1")
            moved = move_asset(
                conn,
                serial_no="SRV-010",
                to_rack_name="RACK-B2",
                status="deployed",
                note="Moved to production rack",
            )
            logs = conn.execute(
                "SELECT action, from_rack_id, to_rack_id, note FROM audit_logs WHERE asset_id = ? ORDER BY id ASC;",
                (created["id"],),
            ).fetchall()

        self.assertEqual(moved["rack_name"], "RACK-B2")
        self.assertEqual(moved["status"], "deployed")
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[1]["action"], "moved")
        self.assertEqual(logs[1]["from_rack_id"], created["rack_id"])
        self.assertEqual(logs[1]["to_rack_id"], moved["rack_id"])

    def test_move_missing_asset_raises_value_error(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            with self.assertRaises(ValueError):
                move_asset(conn, "DOES-NOT-EXIST", "RACK-A1")

    def test_summary_counts(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            add_asset(conn, "A1", "R750", "server", "deployed", "RACK-1")
            add_asset(conn, "A2", "R750", "server", "in_stock", None)
            add_asset(conn, "A3", "C9300", "switch", "deployed", "RACK-1")
            summary = get_summary(conn)

        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_status"], {"deployed": 2, "in_stock": 1})
        self.assertEqual(summary["by_category"], {"server": 2, "switch": 1})
        self.assertEqual(summary["by_rack"], {"RACK-1": 2, "(unassigned)": 1})

    def test_export_csv(self) -> None:
        with closing(get_connection(self.db_path)) as conn:
            add_asset(conn, "A1", "R750", "server", "deployed", "RACK-1")
            assets = list_assets(conn)

        csv_text = export_assets_csv(assets)
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["serial_no"], "A1")
        self.assertEqual(rows[0]["rack_name"], "RACK-1")

    def test_cli_end_to_end(self) -> None:
        cli_db = Path(self._tmpdir.name) / "cli.db"
        self.assertEqual(cli.main(["--db", str(cli_db), "init"]), 0)
        self.assertEqual(
            cli.main(
                [
                    "--db",
                    str(cli_db),
                    "add",
                    "--serial",
                    "CLI-01",
                    "--model",
                    "ThinkSystem SR650",
                    "--category",
                    "server",
                    "--rack",
                    "RACK-C1",
                ]
            ),
            0,
        )
        self.assertEqual(
            cli.main(
                [
                    "--db",
                    str(cli_db),
                    "move",
                    "--serial",
                    "CLI-01",
                    "--rack",
                    "RACK-C2",
                    "--status",
                    "deployed",
                ]
            ),
            0,
        )

        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--db", str(cli_db), "export", "--format", "csv"])
        self.assertEqual(code, 0)
        rows = list(csv.DictReader(io.StringIO(out.getvalue())))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rack_name"], "RACK-C2")
        self.assertEqual(rows[0]["status"], "deployed")


if __name__ == "__main__":
    unittest.main()
