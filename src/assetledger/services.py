from __future__ import annotations

import csv
import io
import sqlite3
from datetime import date, timedelta
from typing import Any

VALID_STATUSES = ("in_stock", "deployed", "maintenance", "retired")


def ensure_rack(
    conn: sqlite3.Connection,
    rack_name: str,
    location: str = "",
) -> int:
    name = rack_name.strip()
    if not name:
        raise ValueError("Rack name cannot be empty.")

    row = conn.execute(
        "SELECT id, location FROM racks WHERE name = ?;",
        (name,),
    ).fetchone()
    if row is not None:
        if location.strip() and not row["location"]:
            conn.execute(
                "UPDATE racks SET location = ? WHERE id = ?;",
                (location.strip(), int(row["id"])),
            )
        return int(row["id"])

    cur = conn.execute(
        "INSERT INTO racks (name, location) VALUES (?, ?);",
        (name, location.strip()),
    )
    return int(cur.lastrowid)


def list_racks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT r.id, r.name, r.location, r.created_at, COUNT(a.id) AS asset_count
        FROM racks r
        LEFT JOIN assets a ON a.rack_id = r.id
        GROUP BY r.id
        ORDER BY r.name ASC;
        """
    ).fetchall()
    return [dict(row) for row in rows]


def _validate_iso_date(value: str) -> str:
    clean = value.strip()
    if not clean:
        return ""
    date.fromisoformat(clean)
    return clean


def _fetch_asset_by_serial(conn: sqlite3.Connection, serial_no: str) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT
            a.id,
            a.serial_no,
            a.model,
            a.category,
            a.status,
            a.rack_id,
            r.name AS rack_name,
            r.location AS rack_location,
            a.rack_u,
            a.hostname,
            a.ip_address,
            a.warranty_expires,
            a.notes,
            a.created_at,
            a.updated_at
        FROM assets a
        LEFT JOIN racks r ON r.id = a.rack_id
        WHERE a.serial_no = ?;
        """,
        (serial_no,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Asset not found: {serial_no}")
    return dict(row)


def add_asset(
    conn: sqlite3.Connection,
    serial_no: str,
    model: str,
    category: str,
    status: str = "in_stock",
    rack_name: str | None = None,
    note: str = "",
    rack_location: str = "",
    rack_u: int | None = None,
    hostname: str = "",
    ip_address: str = "",
    warranty_expires: str = "",
    notes: str = "",
) -> dict[str, Any]:
    serial = serial_no.strip()
    if not serial:
        raise ValueError("Serial number cannot be empty.")
    if not model.strip():
        raise ValueError("Model cannot be empty.")
    if not category.strip():
        raise ValueError("Category cannot be empty.")
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Expected one of: {', '.join(VALID_STATUSES)}")
    if rack_u is not None and (rack_u < 1 or rack_u > 60):
        raise ValueError("rack_u must be between 1 and 60.")
    warranty = _validate_iso_date(warranty_expires)

    with conn:
        rack_id = ensure_rack(conn, rack_name, location=rack_location) if rack_name else None
        cur = conn.execute(
            """
            INSERT INTO assets (
                serial_no, model, category, status, rack_id, rack_u,
                hostname, ip_address, warranty_expires, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                serial,
                model.strip(),
                category.strip(),
                status,
                rack_id,
                rack_u,
                hostname.strip(),
                ip_address.strip(),
                warranty,
                notes.strip(),
            ),
        )
        asset_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO audit_logs (asset_id, action, from_rack_id, to_rack_id, note)
            VALUES (?, ?, ?, ?, ?);
            """,
            (asset_id, "created", None, rack_id, note.strip()),
        )

    return _fetch_asset_by_serial(conn, serial)


def update_asset(
    conn: sqlite3.Connection,
    serial_no: str,
    *,
    model: str | None = None,
    category: str | None = None,
    rack_u: int | None = None,
    clear_rack_u: bool = False,
    hostname: str | None = None,
    ip_address: str | None = None,
    warranty_expires: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    serial = serial_no.strip()
    current = _fetch_asset_by_serial(conn, serial)

    next_model = model.strip() if model is not None else current["model"]
    next_category = category.strip() if category is not None else current["category"]
    if not next_model:
        raise ValueError("Model cannot be empty.")
    if not next_category:
        raise ValueError("Category cannot be empty.")

    if clear_rack_u:
        next_u = None
    elif rack_u is not None:
        if rack_u < 1 or rack_u > 60:
            raise ValueError("rack_u must be between 1 and 60.")
        next_u = rack_u
    else:
        next_u = current["rack_u"]

    next_host = hostname.strip() if hostname is not None else current["hostname"]
    next_ip = ip_address.strip() if ip_address is not None else current["ip_address"]
    next_warranty = _validate_iso_date(warranty_expires) if warranty_expires is not None else current["warranty_expires"]
    next_notes = notes.strip() if notes is not None else current["notes"]

    with conn:
        conn.execute(
            """
            UPDATE assets
            SET
                model = ?,
                category = ?,
                rack_u = ?,
                hostname = ?,
                ip_address = ?,
                warranty_expires = ?,
                notes = ?,
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE id = ?;
            """,
            (
                next_model,
                next_category,
                next_u,
                next_host,
                next_ip,
                next_warranty,
                next_notes,
                current["id"],
            ),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (asset_id, action, from_rack_id, to_rack_id, note)
            VALUES (?, ?, ?, ?, ?);
            """,
            (current["id"], "updated", current["rack_id"], current["rack_id"], "Metadata updated"),
        )

    return _fetch_asset_by_serial(conn, serial)


def list_assets(
    conn: sqlite3.Connection,
    status: str | None = None,
    category: str | None = None,
    rack_name: str | None = None,
    search: str | None = None,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []

    if status:
        clauses.append("a.status = ?")
        params.append(status)
    if category:
        clauses.append("a.category = ?")
        params.append(category)
    if rack_name:
        clauses.append("r.name = ?")
        params.append(rack_name)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        clauses.append("(a.serial_no LIKE ? OR a.model LIKE ? OR a.hostname LIKE ? OR a.ip_address LIKE ?)")
        params.extend([pattern, pattern, pattern, pattern])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = f"""
        SELECT
            a.id,
            a.serial_no,
            a.model,
            a.category,
            a.status,
            a.rack_id,
            r.name AS rack_name,
            r.location AS rack_location,
            a.rack_u,
            a.hostname,
            a.ip_address,
            a.warranty_expires,
            a.notes,
            a.created_at,
            a.updated_at
        FROM assets a
        LEFT JOIN racks r ON r.id = a.rack_id
        {where_sql}
        ORDER BY a.id ASC;
    """
    rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def move_asset(
    conn: sqlite3.Connection,
    serial_no: str,
    to_rack_name: str | None,
    status: str | None = None,
    note: str = "",
    rack_u: int | None = None,
) -> dict[str, Any]:
    serial = serial_no.strip()
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Expected one of: {', '.join(VALID_STATUSES)}")
    if rack_u is not None and (rack_u < 1 or rack_u > 60):
        raise ValueError("rack_u must be between 1 and 60.")

    current = _fetch_asset_by_serial(conn, serial)
    from_rack_id = current["rack_id"]

    with conn:
        to_rack_id = ensure_rack(conn, to_rack_name) if to_rack_name else None
        next_u = rack_u if to_rack_id is not None else None
        conn.execute(
            """
            UPDATE assets
            SET
                rack_id = ?,
                rack_u = COALESCE(?, CASE WHEN ? IS NULL THEN NULL ELSE rack_u END),
                status = COALESCE(?, status),
                updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            WHERE id = ?;
            """,
            (to_rack_id, next_u, to_rack_id, status, current["id"]),
        )
        conn.execute(
            """
            INSERT INTO audit_logs (asset_id, action, from_rack_id, to_rack_id, note)
            VALUES (?, ?, ?, ?, ?);
            """,
            (current["id"], "moved", from_rack_id, to_rack_id, note.strip()),
        )

    return _fetch_asset_by_serial(conn, serial)


def bulk_move_assets(
    conn: sqlite3.Connection,
    serial_numbers: list[str],
    to_rack_name: str | None,
    status: str | None = None,
    note: str = "",
) -> list[dict[str, Any]]:
    if not serial_numbers:
        raise ValueError("No serial numbers provided.")
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Expected one of: {', '.join(VALID_STATUSES)}")

    updated: list[dict[str, Any]] = []
    with conn:
        to_rack_id = ensure_rack(conn, to_rack_name) if to_rack_name else None
        for serial in serial_numbers:
            current = _fetch_asset_by_serial(conn, serial.strip())
            conn.execute(
                """
                UPDATE assets
                SET
                    rack_id = ?,
                    status = COALESCE(?, status),
                    updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                WHERE id = ?;
                """,
                (to_rack_id, status, current["id"]),
            )
            conn.execute(
                """
                INSERT INTO audit_logs (asset_id, action, from_rack_id, to_rack_id, note)
                VALUES (?, ?, ?, ?, ?);
                """,
                (current["id"], "bulk_moved", current["rack_id"], to_rack_id, note.strip()),
            )
            updated.append(_fetch_asset_by_serial(conn, current["serial_no"]))
    return updated


def delete_asset(conn: sqlite3.Connection, serial_no: str) -> dict[str, Any]:
    serial = serial_no.strip()
    current = _fetch_asset_by_serial(conn, serial)
    with conn:
        conn.execute("DELETE FROM assets WHERE id = ?;", (current["id"],))
    return current


def list_audit_logs(
    conn: sqlite3.Connection,
    limit: int = 50,
    serial_no: str | None = None,
) -> list[dict[str, Any]]:
    if serial_no:
        rows = conn.execute(
            """
            SELECT
                l.id,
                a.serial_no,
                l.action,
                fr.name AS from_rack_name,
                tr.name AS to_rack_name,
                l.note,
                l.created_at
            FROM audit_logs l
            JOIN assets a ON a.id = l.asset_id
            LEFT JOIN racks fr ON fr.id = l.from_rack_id
            LEFT JOIN racks tr ON tr.id = l.to_rack_id
            WHERE a.serial_no = ?
            ORDER BY l.id DESC
            LIMIT ?;
            """,
            (serial_no.strip(), limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT
                l.id,
                a.serial_no,
                l.action,
                fr.name AS from_rack_name,
                tr.name AS to_rack_name,
                l.note,
                l.created_at
            FROM audit_logs l
            JOIN assets a ON a.id = l.asset_id
            LEFT JOIN racks fr ON fr.id = l.from_rack_id
            LEFT JOIN racks tr ON tr.id = l.to_rack_id
            ORDER BY l.id DESC
            LIMIT ?;
            """,
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def import_assets_csv(conn: sqlite3.Connection, csv_text: str) -> dict[str, Any]:
    reader = csv.DictReader(io.StringIO(csv_text))
    if not reader.fieldnames:
        raise ValueError("CSV is empty or missing a header row.")

    required = {"serial_no", "model", "category"}
    missing = required - {f.strip() for f in reader.fieldnames if f}
    if missing:
        raise ValueError(f"CSV missing required columns: {', '.join(sorted(missing))}")

    imported = 0
    skipped: list[dict[str, str]] = []

    for idx, raw in enumerate(reader, start=2):
        serial = (raw.get("serial_no") or "").strip()
        model = (raw.get("model") or "").strip()
        category = (raw.get("category") or "").strip()
        status = (raw.get("status") or "in_stock").strip() or "in_stock"
        rack_name = (raw.get("rack_name") or "").strip() or None
        rack_u_raw = (raw.get("rack_u") or "").strip()
        hostname = (raw.get("hostname") or "").strip()
        ip_address = (raw.get("ip_address") or "").strip()
        warranty_expires = (raw.get("warranty_expires") or "").strip()
        notes = (raw.get("notes") or "").strip()
        note = (raw.get("note") or "Imported via CSV").strip()

        try:
            rack_u = int(rack_u_raw) if rack_u_raw else None
            add_asset(
                conn,
                serial_no=serial,
                model=model,
                category=category,
                status=status,
                rack_name=rack_name,
                note=note,
                rack_u=rack_u,
                hostname=hostname,
                ip_address=ip_address,
                warranty_expires=warranty_expires,
                notes=notes,
            )
            imported += 1
        except (ValueError, sqlite3.IntegrityError) as exc:
            skipped.append({"row": str(idx), "serial_no": serial, "reason": str(exc)})

    return {"imported": imported, "skipped": skipped}


def seed_demo_data(conn: sqlite3.Connection) -> int:
    existing = conn.execute("SELECT COUNT(*) FROM assets;").fetchone()[0]
    if existing > 0:
        return 0

    today = date.today()
    expiring = (today + timedelta(days=30)).isoformat()
    expired = (today - timedelta(days=15)).isoformat()
    healthy = (today + timedelta(days=420)).isoformat()

    samples = [
        ("SRV-101", "Dell PowerEdge R750", "server", "deployed", "RACK-A1", "DC-Core Row 1", 24, "k8s-worker-01", "10.20.1.11", healthy, "Primary compute node"),
        ("SRV-102", "Dell PowerEdge R750", "server", "deployed", "RACK-A1", "DC-Core Row 1", 22, "k8s-worker-02", "10.20.1.12", healthy, "Secondary compute node"),
        ("SW-201", "Cisco Catalyst 9300-48P", "switch", "deployed", "RACK-A1", "DC-Core Row 1", 42, "tor-sw-a1", "10.20.0.10", expiring, "Top-of-rack switch"),
        ("FW-301", "Fortinet FortiGate 200F", "firewall", "deployed", "RACK-B1", "DC-Edge Row 2", 40, "fw-edge-01", "10.20.0.1", healthy, "Perimeter HA primary"),
        ("SRV-103", "HPE ProLiant DL380 Gen11", "server", "maintenance", "RACK-B1", "DC-Edge Row 2", 18, "db-replica-02", "10.20.2.15", expired, "NVMe backplane swap"),
        ("PDU-401", "APC AP8959EU3", "pdu", "deployed", "RACK-A2", "DC-Core Row 1", 1, "pdu-a2-left", "10.20.0.51", healthy, "Dual-feed metered PDU"),
        ("SRV-104", "Lenovo ThinkSystem SR650", "server", "in_stock", None, "", None, "", "", healthy, "Burn-in complete"),
        ("SW-202", "Arista 7050SX3-48YC8", "switch", "in_stock", None, "", None, "", "", expiring, "Cold spare"),
    ]
    for serial, model, category, status, rack, loc, u_pos, host, ip, war, note in samples:
        add_asset(
            conn,
            serial_no=serial,
            model=model,
            category=category,
            status=status,
            rack_name=rack,
            note=note,
            rack_location=loc,
            rack_u=u_pos,
            hostname=host,
            ip_address=ip,
            warranty_expires=war,
            notes=note,
        )
    move_asset(conn, "SRV-103", "RACK-B1", status="maintenance", note="Flagged for drive bay check")
    return len(samples)


def get_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    total_row = conn.execute("SELECT COUNT(*) AS total FROM assets;").fetchone()
    by_status = conn.execute(
        "SELECT status, COUNT(*) AS count FROM assets GROUP BY status ORDER BY count DESC, status ASC;"
    ).fetchall()
    by_category = conn.execute(
        "SELECT category, COUNT(*) AS count FROM assets GROUP BY category ORDER BY count DESC, category ASC;"
    ).fetchall()
    by_rack = conn.execute(
        """
        SELECT COALESCE(r.name, '(unassigned)') AS rack_name, COUNT(*) AS count
        FROM assets a
        LEFT JOIN racks r ON r.id = a.rack_id
        GROUP BY r.name
        ORDER BY count DESC, rack_name ASC;
        """
    ).fetchall()

    today_str = date.today().isoformat()
    soon_str = (date.today() + timedelta(days=90)).isoformat()
    expired_count = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE warranty_expires != '' AND warranty_expires < ?;",
        (today_str,),
    ).fetchone()[0]
    expiring_soon_count = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE warranty_expires != '' AND warranty_expires >= ? AND warranty_expires <= ?;",
        (today_str, soon_str),
    ).fetchone()[0]

    return {
        "total": int(total_row["total"]),
        "by_status": {row["status"]: int(row["count"]) for row in by_status},
        "by_category": {row["category"]: int(row["count"]) for row in by_category},
        "by_rack": {row["rack_name"]: int(row["count"]) for row in by_rack},
        "warranty_alerts": {
            "expired": int(expired_count),
            "expiring_soon": int(expiring_soon_count),
        },
    }
