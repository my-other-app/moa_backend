"""A CSV export written from a cursor to a file on disk, then sent from it.

The model is the guest export (app/api/events/registration/export.py): rows
come off a server-side cursor a batch at a time, go to a temp file on a worker
thread, and the file is sent with a FileResponse that removes it once sent.
Memory stays at one batch however big the list, and the database session is
done before the first byte goes out (a StreamingResponse straight off the
cursor would hold a connection for as long as the client takes to read).

Cells pass through csv_safe, so text that starts like a formula stays text.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
from datetime import date, datetime
from typing import Any, AsyncIterable, Iterable

from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from app.core.utils import csv_safe

BATCH = 2000
BOM = "﻿"  # Excel reads the file as UTF-8 only with it


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return "" if value is None else value


async def _rows(rows) -> AsyncIterable:
    if hasattr(rows, "__aiter__"):
        async for row in rows:
            yield row
    else:
        for row in rows:
            yield row


async def write_csv(
    rows: Iterable | AsyncIterable, *, headers: Iterable, prefix: str = "export-", batch: int = BATCH,
    bom: bool = True, cell=None,
) -> str:
    """The rows as a UTF-8 CSV (with a BOM unless `bom=False`) on disk;
    returns its path. `cell` turns each value into text (default: dates as
    ISO, None as empty). The caller sends it with `csv_response`, which
    removes it."""
    shape = cell or _plain
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".csv")
    f = os.fdopen(fd, "w", newline="", encoding="utf-8")
    try:
        w = csv_safe.writer(f)
        if bom:
            f.write(BOM)
        w.writerow(list(headers))
        chunk: list = []
        async for row in _rows(rows):
            chunk.append([shape(v) for v in row])
            if len(chunk) >= batch:
                await asyncio.to_thread(w.writerows, chunk)
                chunk = []
        if chunk:
            await asyncio.to_thread(w.writerows, chunk)
        f.close()
    except BaseException:
        f.close()
        remove(path)
        raise
    return path


def remove(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


def csv_response(path: str, filename: str, *, cache_control: str | None = None) -> FileResponse:
    """The file as a download, streamed from disk and removed once sent."""
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if cache_control:
        headers["Cache-Control"] = cache_control
    return FileResponse(path, media_type="text/csv; charset=utf-8", headers=headers, background=BackgroundTask(remove, path))


__all__ = ["BATCH", "write_csv", "csv_response", "remove"]
