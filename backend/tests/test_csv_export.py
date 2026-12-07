"""The streamed CSV export helper: rows off an (async) iterator in batches
to a file on disk, cells made safe, the file removed once sent."""
import csv
import os
from datetime import date

from app.core.utils import csv_export


async def _rows(n):
    for i in range(n):
        yield [f"name {i}", i, date(2026, 1, 1) if i == 0 else None]


async def test_rows_go_to_disk_in_batches_with_a_bom_and_safe_cells():
    path = await csv_export.write_csv(_rows(7), headers=["name", "n", "day"], batch=3)
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        assert text.startswith("﻿")
        rows = list(csv.reader(text.lstrip("﻿").splitlines()))
        assert rows[0] == ["name", "n", "day"] and len(rows) == 8
        assert rows[1] == ["name 0", "0", "2026-01-01"] and rows[2][2] == ""
    finally:
        csv_export.remove(path)

    path = await csv_export.write_csv([["=SUM(A1)"]], headers=["x"], bom=False, cell=lambda v: v)
    with open(path, encoding="utf-8") as f:
        assert f.read().splitlines() == ["x", "'=SUM(A1)"]
    response = csv_export.csv_response(path, "x.csv", cache_control="no-store")
    assert response.headers["cache-control"] == "no-store" and 'filename="x.csv"' in response.headers["content-disposition"]
    await response.background()
    assert not os.path.exists(path)


async def test_a_failure_midway_leaves_no_file(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    async def broken():
        yield ["ok"]
        raise RuntimeError("cursor lost")

    try:
        await csv_export.write_csv(broken(), headers=["x"])
    except RuntimeError:
        pass
    assert list(tmp_path.iterdir()) == []
