"""One-way interchange into the same validated, indexed catalog as the mail worker."""

import json
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field

import catalog as index
from sources import MAX_BYTES, MAX_ROWS, SnapshotAgeError

from .schema import Profile, Strict


class Snapshot(Strict):
    company: str
    warehouse: str
    currency: Literal["RUB"]
    price_type: Literal["public_vat_included"]
    complete: bool = Field(strict=True)
    as_of: datetime
    count: int = Field(strict=True, ge=1, le=MAX_ROWS)
    rows: list[dict] = Field(max_length=MAX_ROWS)


def publish(folder: Path, p: Profile, content: bytes, now: int) -> None:
    if len(content) > MAX_BYTES:
        raise ValueError
    obj = Snapshot.model_validate_json(content)
    if (
        not obj.complete
        or obj.company != p.code
        or obj.warehouse != p.warehouse
        or obj.as_of.tzinfo is None
        or len(obj.rows) != obj.count
        or any("unit" not in row for row in obj.rows)
    ):
        raise ValueError
    at = int(obj.as_of.timestamp())
    target = folder / "onec.json"
    if not 0 <= now - at <= 86400 or (target.exists() and at < int(target.stat().st_mtime)):
        raise ValueError
    data = json.dumps(obj.rows, ensure_ascii=False, separators=(",", ":")).encode()
    if (
        target.exists()
        and at == int(target.stat().st_mtime)
        and target.stat().st_size == len(data)
        and target.read_bytes() == data
    ):
        return
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
        tmp = Path(stream.name)
        stream.write(data)
    try:
        os.utime(tmp, (at, at))
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


def source(profile: Profile) -> str:
    return "excel" if profile.source == "excel" else "export"


def load(profile: Profile, folder: Path) -> index.Catalog:
    result = index.snapshot(source(profile), folder)
    if not isinstance(result, index.Catalog):
        raise SnapshotAgeError
    return result


def status(profile: Profile, folder: Path) -> dict:
    try:
        view = load(profile, folder)
        stamp = int((folder / index.FILES[view.source]).stat().st_mtime)
        view.check()
        return dict(catalog_ok=True, products=view.size, synced=stamp)
    except (ValueError, sqlite3.Error, OSError):
        return dict(catalog_ok=False, products=0, synced=0)
