from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any, TextIO

CSV_FIELDS = (
    "id",
    "serial_no",
    "model",
    "category",
    "status",
    "rack_name",
    "rack_u",
    "hostname",
    "ip_address",
    "warranty_expires",
    "notes",
    "created_at",
    "updated_at",
)


def export_assets_csv(
    assets: list[dict[str, Any]],
    output: TextIO | str | Path | None = None,
) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for asset in assets:
        row = {field: ("" if asset.get(field) is None else asset.get(field)) for field in CSV_FIELDS}
        writer.writerow(row)

    content = buf.getvalue()
    if isinstance(output, (str, Path)):
        Path(output).write_text(content, encoding="utf-8", newline="")
    elif output is not None:
        output.write(content)
    return content
