from __future__ import annotations

import hmac
import html as html_lib
import json
import os
import sqlite3
from contextlib import closing
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from assetledger.db import DEFAULT_DB_PATH, get_connection, init_db
from assetledger.exporters import export_assets_csv
from assetledger.services import (
    _fetch_asset_by_serial,
    add_asset,
    bulk_move_assets,
    delete_asset,
    get_summary,
    import_assets_csv,
    list_assets,
    list_audit_logs,
    list_racks,
    move_asset,
    seed_demo_data,
    update_asset,
)

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"


def _render_label_html(asset: dict[str, Any]) -> str:
    esc = html_lib.escape
    serial = esc(str(asset["serial_no"]))
    model = esc(str(asset["model"]))
    category = esc(str(asset["category"]))
    rack = esc(str(asset.get("rack_name") or "UNASSIGNED"))
    rack_u = f"U{asset['rack_u']}" if asset.get("rack_u") else "-"
    host = esc(str(asset.get("hostname") or "-"))
    ip = esc(str(asset.get("ip_address") or "-"))
    warranty = esc(str(asset.get("warranty_expires") or "-"))

    # Deterministic visual barcode stripes from serial bytes
    bars = []
    x = 0
    for ch in str(asset["serial_no"]):
        code = ord(ch)
        for bit in range(5):
            w = 3 if (code >> bit) & 1 else 1
            if bit % 2 == 0:
                bars.append(f'<rect x="{x}" y="0" width="{w}" height="34" fill="#0f172a"/>')
            x += w + 2

    svg_width = max(x, 80)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Asset Tag — {serial}</title>
  <style>
    body {{ font-family: ui-monospace, Menlo, Consolas, monospace; margin: 24px; color: #0f172a; }}
    .label {{
      width: 360px;
      border: 2px solid #0f172a;
      border-radius: 6px;
      padding: 14px;
      display: grid;
      gap: 8px;
    }}
    .top {{ display: flex; justify-content: space-between; align-items: baseline; border-bottom: 1px solid #cbd5e1; padding-bottom: 6px; }}
    .serial {{ font-size: 1.2rem; font-weight: 800; }}
    .cat {{ font-size: 0.72rem; text-transform: uppercase; border: 1px solid #0f172a; padding: 1px 6px; border-radius: 3px; }}
    .meta {{ display: grid; grid-template-columns: 1fr 1fr; gap: 4px 10px; font-size: 0.75rem; }}
    .actions {{ margin-top: 16px; }}
    @media print {{ .actions {{ display: none; }} body {{ margin: 0; }} }}
  </style>
</head>
<body>
  <div class="label">
    <div class="top">
      <span class="serial">{serial}</span>
      <span class="cat">{category}</span>
    </div>
    <div style="font-size:0.85rem;font-weight:700;">{model}</div>
    <div class="meta">
      <div>RACK: {rack} / {rack_u}</div>
      <div>WARRANTY: {warranty}</div>
      <div>HOST: {host}</div>
      <div>IP: {ip}</div>
    </div>
    <svg width="{svg_width}" height="34" viewBox="0 0 {svg_width} 34" aria-hidden="true">{''.join(bars)}</svg>
  </div>
  <div class="actions">
    <button onclick="window.print()">Print Label</button>
  </div>
</body>
</html>"""


class AssetLedgerHandler(BaseHTTPRequestHandler):
    def __init__(self, *args: Any, db_path: Path, api_key: str | None = None, **kwargs: Any) -> None:
        self.db_path = db_path
        self.api_key = api_key
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _is_authorized(self) -> bool:
        if not self.api_key:
            return True
        header_key = self.headers.get("X-API-Key", "")
        if not header_key:
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                header_key = auth[len("Bearer ") :].strip()
        return hmac.compare_digest(header_key, self.api_key)

    def _send_json(self, status: HTTPStatus, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text(
        self,
        status: HTTPStatus,
        content_type: str,
        text: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_raw_body(self) -> str:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return ""
        return self.rfile.read(length).decode("utf-8")

    def _read_json_body(self) -> dict[str, Any]:
        raw = self._read_raw_body()
        if not raw:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/":
            html = STATIC_INDEX.read_text(encoding="utf-8")
            self._send_text(HTTPStatus.OK, "text/html; charset=utf-8", html)
            return

        with closing(get_connection(self.db_path)) as conn:
            if path == "/api/health":
                journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "journal_mode": str(journal_mode).lower(),
                        "foreign_keys": int(foreign_keys),
                        "auth_required": bool(self.api_key),
                    },
                )
            elif path == "/api/racks":
                self._send_json(HTTPStatus.OK, {"racks": list_racks(conn)})
            elif path == "/api/assets":
                assets = list_assets(
                    conn,
                    status=params.get("status", [None])[0],
                    category=params.get("category", [None])[0],
                    rack_name=params.get("rack", [None])[0],
                    search=params.get("q", [None])[0],
                )
                self._send_json(HTTPStatus.OK, {"assets": assets})
            elif path.startswith("/api/assets/") and path.endswith("/logs"):
                serial_no = unquote(path[len("/api/assets/") : -len("/logs")].strip("/"))
                self._send_json(HTTPStatus.OK, {"logs": list_audit_logs(conn, limit=100, serial_no=serial_no)})
            elif path.startswith("/api/assets/") and path.endswith("/label"):
                serial_no = unquote(path[len("/api/assets/") : -len("/label")].strip("/"))
                try:
                    asset = _fetch_asset_by_serial(conn, serial_no)
                    self._send_text(HTTPStatus.OK, "text/html; charset=utf-8", _render_label_html(asset))
                except ValueError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            elif path == "/api/summary":
                self._send_json(HTTPStatus.OK, get_summary(conn))
            elif path == "/api/audit-logs":
                limit_raw = params.get("limit", ["50"])[0]
                limit = max(1, min(200, int(limit_raw)))
                self._send_json(HTTPStatus.OK, {"logs": list_audit_logs(conn, limit=limit)})
            elif path == "/api/export.csv":
                assets = list_assets(
                    conn,
                    status=params.get("status", [None])[0],
                    category=params.get("category", [None])[0],
                    rack_name=params.get("rack", [None])[0],
                    search=params.get("q", [None])[0],
                )
                csv_text = export_assets_csv(assets)
                self._send_text(
                    HTTPStatus.OK,
                    "text/csv; charset=utf-8",
                    csv_text,
                    {"Content-Disposition": 'attachment; filename="assetledger.csv"'},
                )
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        if not self._is_authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid or missing API key."})
            return

        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/import.csv":
            try:
                csv_text = self._read_raw_body()
                with closing(get_connection(self.db_path)) as conn:
                    result = import_assets_csv(conn, csv_text)
                self._send_json(HTTPStatus.OK, result)
            except (ValueError, UnicodeDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path == "/api/demo":
            with closing(get_connection(self.db_path)) as conn:
                seeded = seed_demo_data(conn)
            self._send_json(HTTPStatus.OK, {"seeded": seeded})
            return

        try:
            payload = self._read_json_body()
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
            return

        with closing(get_connection(self.db_path)) as conn:
            try:
                if path == "/api/assets":
                    rack_u_val = payload.get("rack_u")
                    rack_u = int(rack_u_val) if rack_u_val not in (None, "") else None
                    asset = add_asset(
                        conn,
                        serial_no=str(payload.get("serial_no", "")),
                        model=str(payload.get("model", "")),
                        category=str(payload.get("category", "")),
                        status=str(payload.get("status") or "in_stock"),
                        rack_name=payload.get("rack_name") or None,
                        note=str(payload.get("note") or ""),
                        rack_location=str(payload.get("rack_location") or ""),
                        rack_u=rack_u,
                        hostname=str(payload.get("hostname") or ""),
                        ip_address=str(payload.get("ip_address") or ""),
                        warranty_expires=str(payload.get("warranty_expires") or ""),
                        notes=str(payload.get("notes") or ""),
                    )
                    self._send_json(HTTPStatus.CREATED, {"asset": asset})
                    return

                if path == "/api/assets/bulk-move":
                    serials = payload.get("serial_numbers") or []
                    if not isinstance(serials, list):
                        raise ValueError("serial_numbers must be a list.")
                    updated = bulk_move_assets(
                        conn,
                        serial_numbers=[str(s) for s in serials],
                        to_rack_name=payload.get("to_rack_name") or None,
                        status=payload.get("status") or None,
                        note=str(payload.get("note") or ""),
                    )
                    self._send_json(HTTPStatus.OK, {"updated": updated})
                    return

                if path.startswith("/api/assets/") and path.endswith("/move"):
                    serial_no = unquote(path[len("/api/assets/") : -len("/move")].strip("/"))
                    rack_u_val = payload.get("rack_u")
                    rack_u = int(rack_u_val) if rack_u_val not in (None, "") else None
                    asset = move_asset(
                        conn,
                        serial_no=serial_no,
                        to_rack_name=payload.get("to_rack_name") or None,
                        status=payload.get("status") or None,
                        note=str(payload.get("note") or ""),
                        rack_u=rack_u,
                    )
                    self._send_json(HTTPStatus.OK, {"asset": asset})
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            except ValueError as exc:
                status = HTTPStatus.NOT_FOUND if "not found" in str(exc).lower() else HTTPStatus.BAD_REQUEST
                self._send_json(status, {"error": str(exc)})
            except sqlite3.IntegrityError as exc:
                self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})

    def do_PATCH(self) -> None:
        if not self._is_authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid or missing API key."})
            return

        path = urlparse(self.path).path
        if not path.startswith("/api/assets/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        serial_no = unquote(path[len("/api/assets/") :].strip("/"))
        try:
            payload = self._read_json_body()
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
            return

        with closing(get_connection(self.db_path)) as conn:
            try:
                rack_u_raw = payload.get("rack_u")
                clear_u = "rack_u" in payload and rack_u_raw in (None, "")
                rack_u = int(rack_u_raw) if rack_u_raw not in (None, "") else None
                asset = update_asset(
                    conn,
                    serial_no,
                    model=payload.get("model"),
                    category=payload.get("category"),
                    rack_u=rack_u,
                    clear_rack_u=clear_u,
                    hostname=payload.get("hostname"),
                    ip_address=payload.get("ip_address"),
                    warranty_expires=payload.get("warranty_expires"),
                    notes=payload.get("notes"),
                )
                self._send_json(HTTPStatus.OK, {"asset": asset})
            except ValueError as exc:
                status = HTTPStatus.NOT_FOUND if "not found" in str(exc).lower() else HTTPStatus.BAD_REQUEST
                self._send_json(status, {"error": str(exc)})

    def do_DELETE(self) -> None:
        if not self._is_authorized():
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid or missing API key."})
            return

        path = urlparse(self.path).path
        if not path.startswith("/api/assets/"):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        serial_no = unquote(path[len("/api/assets/") :].strip("/"))
        with closing(get_connection(self.db_path)) as conn:
            try:
                removed = delete_asset(conn, serial_no)
                self._send_json(HTTPStatus.OK, {"deleted": removed})
            except ValueError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})


def create_server(
    db_path: str | Path = DEFAULT_DB_PATH,
    host: str = "127.0.0.1",
    port: int = 8000,
    api_key: str | None = None,
) -> ThreadingHTTPServer:
    resolved_db = Path(db_path)
    init_db(resolved_db)
    resolved_key = api_key if api_key is not None else (os.environ.get("ASSETLEDGER_API_KEY") or None)
    handler = partial(AssetLedgerHandler, db_path=resolved_db, api_key=resolved_key)
    return ThreadingHTTPServer((host, port), handler)


def serve(
    db_path: str | Path = DEFAULT_DB_PATH,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    server = create_server(db_path=db_path, host=host, port=port)
    actual_host, actual_port = server.server_address[:2]
    print(f"AssetLedger web UI running at http://{actual_host}:{actual_port} (db: {db_path})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
