from __future__ import annotations

import csv
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from assetledger.web import create_server


class AssetLedgerWebTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "web_test.db"
        self.server = create_server(db_path=self.db_path, host="127.0.0.1", port=0)
        port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self._tmpdir.cleanup()

    def _request_json(
        self,
        method: str,
        path: str,
        body: dict | str | None = None,
        content_type: str = "application/json",
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        if isinstance(body, dict):
            data = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            data = body.encode("utf-8")
        else:
            data = None
        headers = {"Content-Type": content_type} if body is not None else {}
        if extra_headers:
            headers.update(extra_headers)
        req = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_index_and_health_served(self) -> None:
        with urlopen(f"{self.base_url}/") as resp:
            html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("AssetLedger", html)

        status, health = self._request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["journal_mode"], "wal")
        self.assertEqual(health["foreign_keys"], 1)

    def test_add_patch_label_bulk_and_delete(self) -> None:
        status, created = self._request_json(
            "POST",
            "/api/assets",
            {
                "serial_no": "WEB-001",
                "model": "PowerEdge R750",
                "category": "server",
                "status": "in_stock",
                "rack_name": "RACK-A1",
                "rack_location": "DC-East",
                "rack_u": 24,
                "hostname": "node-01",
                "ip_address": "10.0.0.11",
                "warranty_expires": "2020-01-01",
                "note": "Intake via UI",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["asset"]["warranty_expires"], "2020-01-01")

        # PATCH metadata
        patch_status, patched = self._request_json(
            "PATCH",
            "/api/assets/WEB-001",
            {"hostname": "prod-node-01", "notes": "Updated in place"},
        )
        self.assertEqual(patch_status, 200)
        self.assertEqual(patched["asset"]["hostname"], "prod-node-01")
        self.assertEqual(patched["asset"]["notes"], "Updated in place")

        # Printable label HTML
        with urlopen(f"{self.base_url}/api/assets/WEB-001/label") as resp:
            label_html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("WEB-001", label_html)
            self.assertIn("prod-node-01", label_html)

        # Warranty alert summary
        _, summary = self._request_json("GET", "/api/summary")
        self.assertEqual(summary["warranty_alerts"]["expired"], 1)

        # Bulk move
        bulk_status, bulk = self._request_json(
            "POST",
            "/api/assets/bulk-move",
            {"serial_numbers": ["WEB-001"], "to_rack_name": "RACK-B2", "status": "deployed"},
        )
        self.assertEqual(bulk_status, 200)
        self.assertEqual(bulk["updated"][0]["rack_name"], "RACK-B2")

        # Delete asset
        del_status, deleted = self._request_json("DELETE", "/api/assets/WEB-001")
        self.assertEqual(del_status, 200)
        self.assertEqual(deleted["deleted"]["serial_no"], "WEB-001")

    def test_import_export_csv_and_demo_seed(self) -> None:
        demo_status, demo = self._request_json("POST", "/api/demo")
        self.assertEqual(demo_status, 200)
        self.assertGreater(demo["seeded"], 0)

        csv_payload = "serial_no,model,category,status,rack_name,rack_u,hostname,ip_address,warranty_expires\nIMP-01,Catalyst 9200,switch,in_stock,RACK-C1,42,sw-01,10.0.1.2,2028-01-01\n"
        imp_status, imp = self._request_json("POST", "/api/import.csv", csv_payload, content_type="text/csv")
        self.assertEqual(imp_status, 200)
        self.assertEqual(imp["imported"], 1)

        with urlopen(f"{self.base_url}/api/export.csv?q=IMP-01") as resp:
            self.assertEqual(resp.status, 200)
            rows = list(csv.DictReader(io.StringIO(resp.read().decode("utf-8"))))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["warranty_expires"], "2028-01-01")

    def test_api_key_guard_on_mutations(self) -> None:
        guarded_db = Path(self._tmpdir.name) / "guarded.db"
        server = create_server(db_path=guarded_db, host="127.0.0.1", port=0, api_key="secret-token")
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            req_no_key = Request(
                f"http://127.0.0.1:{port}/api/demo",
                data=b"",
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                urlopen(req_no_key)
            self.assertEqual(ctx.exception.code, 401)

            req_with_key = Request(
                f"http://127.0.0.1:{port}/api/demo",
                data=b"",
                headers={"X-API-Key": "secret-token"},
                method="POST",
            )
            with urlopen(req_with_key) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
