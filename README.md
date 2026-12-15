# AssetLedger

Minimalist Python + SQLite hardware and rack inventory CLI with an integrated REST API and IT Operations Web Console—zero third-party dependencies.

Built by **syxherrya**.

## Features

- **SQLite with WAL mode & foreign keys** (`sql/schema.sql`): `racks`, `assets`, and immutable `audit_logs`
- **CLI** (`init [--seed]`, `add`, `list`, `move`, `delete`, `racks`, `summary`, `import`, `export --format csv`, `serve`)
- **REST API + IT Ops Console** served via Python's `ThreadingHTTPServer`:
  - `GET /` — Operations console with KPIs, Table & Rack Elevation views, Asset Inspector modal, live search, Dark Mode, and CSV Import/Export
  - `GET /api/health` — Database WAL and foreign-key status
  - `GET /api/assets` (`?q=&status=&category=&rack=`), `POST /api/assets`, `POST /api/assets/<serial>/move`, `POST /api/assets/bulk-move`, `DELETE /api/assets/<serial>`, `GET /api/assets/<serial>/logs`
  - `GET /api/racks`, `GET /api/summary`, `GET /api/audit-logs`, `POST /api/import.csv`, `GET /api/export.csv`, `POST /api/demo`

## Quickstart

```bash
pip install -e .
assetledger init --seed
assetledger serve --port 8000
```

Or with Make / Docker:

```bash
make demo
make docker
```

## CSV Import Format

Required columns: `serial_no`, `model`, `category`. Optional: `status`, `rack_name`, `rack_u`, `hostname`, `ip_address`, `note`.

```bash
assetledger import --file hardware.csv
```

## Run Tests

```bash
make test
```
