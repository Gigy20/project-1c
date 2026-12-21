"""Only aggregate counters leave the worker. Never open its exclusive mail journal externally."""

import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from sources import ROOT


def month(now: int) -> str:
    return datetime.fromtimestamp(now, UTC).strftime("%Y-%m")


def usage(data: dict, folder: Path = ROOT) -> None:
    cost = data.get("cost") if isinstance(data, dict) else None
    valid = isinstance(cost, (float, int)) and not isinstance(cost, bool) and 0 <= cost <= 10000
    amount = round(Decimal(str(cost)) * 1000000) if valid else 0
    with closing(sqlite3.connect(folder / "usage.db")) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS totals(month TEXT PRIMARY KEY,calls INTEGER,cost INTEGER,missing INTEGER)"
        )
        db.execute(
            """INSERT INTO totals VALUES(?,1,?,?) ON CONFLICT(month) DO UPDATE SET
          calls=calls+1, cost=cost+excluded.cost,missing=missing+excluded.missing""",
            (month(int(time.time())), amount, int(not valid)),
        )


def queue(journal) -> None:
    if not os.getenv("METRAZH_NODE") or journal is None:
        return
    try:
        path = journal.path.parent / "counters.json"
        if path.exists() and 0 <= time.time() - path.stat().st_mtime < 30:
            return
        counts = dict(journal.db.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
        tmp = journal.path.parent / "counters.tmp"
        tmp.write_text(
            json.dumps(
                dict(
                    at=int(time.time()),
                    sent=counts.get("sent", 0),
                    review=counts.get("review", 0),
                    pending=counts.get("queued", 0) + counts.get("sending", 0),
                )
            )
        )
        tmp.replace(tmp.with_suffix(".json"))
    except (OSError, sqlite3.Error):
        print("Не удалось обновить счётчики узла.")


def report(folder: Path, now: int) -> dict:
    path = folder / "counters.json"
    values = json.loads(path.read_text()) if path.exists() else dict(sent=0, review=0, pending=0)
    at = values.pop("at", 0)
    totals = None
    if (folder / "usage.db").exists():
        with closing(sqlite3.connect(folder / "usage.db")) as db:
            totals = db.execute(
                "SELECT calls,cost,missing FROM totals WHERE month=?", (month(now),)
            ).fetchone()
    calls, cost, missing = totals or (0, 0, 0)
    return dict(
        **values,
        mail=("ok" if now - at < 180 else "stale") if at else "off",
        month=month(now),
        calls=calls,
        cost_micro=cost,
        unpriced=missing,
    )
