"""Локальная очередь менеджера. Исходные письма и результаты расчёта неизменны."""

import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal, get_args

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from catalog import snapshot
from reservations import CONFIRM, Book, Line, digest, local_time, parse_date, stored_lines

BUYER = "buyer@example.test"
SALES = "sales@example.test"
Source = Literal["onec", "excel", "bitrix", "export"]
Stage = Literal["new", "working", "waiting", "closed"]
PAGE = 15


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS manager_cases(
        message TEXT PRIMARY KEY, stage TEXT NOT NULL DEFAULT 'new',
        draft TEXT, version INTEGER NOT NULL DEFAULT 0,
        reply TEXT UNIQUE, confirmation TEXT UNIQUE, requested INTEGER)""")


def link_reply(db, key, reply):
    """Только внутри транзакции приёма локального ответа отдела продаж."""
    _schema(db)
    if re.fullmatch(r"<[^<>\s]{1,198}>", reply):
        db.execute(
            """INSERT INTO manager_cases(message,reply) VALUES(?,?)
               ON CONFLICT(message) DO UPDATE SET reply=excluded.reply, version=version+1
               WHERE reply IS NULL""",
            (key, reply),
        )


def reply_id(db, key):
    _schema(db)
    row = db.execute("SELECT reply FROM manager_cases WHERE message=?", (key,)).fetchone()
    return row[0] if row else None


@contextmanager
def _connect(folder, *, write=False):
    with closing(sqlite3.connect(folder / "demo.db")) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.row_factory = sqlite3.Row
        _schema(db)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


SELECT = """SELECT m.rowid number, m.*, coalesce(c.stage,'new') stage, c.draft,
    coalesce(c.version,0) version, c.reply, c.confirmation, c.requested
    FROM messages m LEFT JOIN manager_cases c ON c.message=m.id"""


def _lines(result):
    rows = result["lines"]
    if not rows or any(r["qty"] != r["want"] or not r["qty"] for r in rows):
        return []
    return [
        Line(r["name"], r["qty"], r["price"], r["single"], r["unit"], r.get("sku")) for r in rows
    ]


def receive_confirmation(folder, msg, body):
    """Вызывается только после проверки локальной SMTP-пары в Mail.handle_DATA."""
    error = "550 Invalid confirmation"
    if any(
        len(msg.get_all(field, [])) != 1 for field in ("From", "To", "Message-ID", "In-Reply-To")
    ):
        return error
    key = str(msg["Message-ID"])
    parent = str(msg["In-Reply-To"])
    if (
        str(msg["From"]) != BUYER
        or str(msg["To"]) != SALES
        or key == parent
        or msg.get_all("Reply-To")
    ):
        return error
    match = CONFIRM.fullmatch(body.strip().casefold())
    if not match or match[1] or not re.fullmatch(r"<[^<>\s]{1,198}>", key):
        return error
    try:
        until = parse_date(match[2]) if match[2] else None
        if until is not None and until <= time.time():
            return error
        with _connect(folder, write=True) as db:
            row = db.execute(
                SELECT + " WHERE c.reply=? AND m.state='delivered'", (parent,)
            ).fetchone()
            if (
                not row
                or row["source"] not in get_args(Source)
                or not _lines(json.loads(row["result"]))
            ):
                return error
            if msg.get_all("X-Demo-Source", [row["source"]]) != [row["source"]]:
                return error
            if row["confirmation"] == key and row["requested"] == until:
                return "250 OK"
            if (
                row["confirmation"]
                or db.execute(
                    "SELECT 1 FROM messages WHERE id=? UNION SELECT 1 FROM manager_cases WHERE reply=?",
                    (key, key),
                ).fetchone()
            ):
                return error
            db.execute(
                """UPDATE manager_cases SET confirmation=?, requested=?, version=version+1,
                   stage='working' WHERE message=?""",
                (key, until, row["id"]),
            )
    except (ValueError, KeyError, OSError, OverflowError, sqlite3.IntegrityError):
        return error
    return "250 OK"


def _book(folder, source, approve=None):
    return Book(folder, SALES, source, lambda: snapshot(source, folder), approve=approve)


def _reservation(folder, row):
    path = folder / "reservations.db"
    if not row["confirmation"] or not path.is_file():
        return None
    scope = digest(SALES, row["source"])
    request = digest(digest(scope, BUYER), row["id"])
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        record = db.execute(
            "SELECT code, state, deadline FROM orders WHERE scope=? AND request=?", (scope, request)
        ).fetchone()
    if record:
        code, state, until = record
        if state == "held" and until <= time.time():
            state = "expired"
        return dict(code=code, state=state, deadline=local_time(until))


def _version(row):
    return digest(row["id"], row["version"])


def _get(db, number, version=None):
    if not 0 < number <= 2**63 - 1:
        raise HTTPException(404, "Заявка не найдена")
    row = db.execute(SELECT + " WHERE m.rowid=?", (number,)).fetchone()
    if not row:
        raise HTTPException(404, "Заявка не найдена")
    if version is not None and version != _version(row):
        raise HTTPException(409, "Заявка изменилась. Скопируйте нужный текст и обновите данные.")
    return row


def _summary(row):
    result = json.loads(row["result"])
    return dict(
        number=row["number"],
        body=row["body"][:120],
        created=row["created"],
        stage=row["stage"],
        source=row["source"],
        status=result["status"],
        total=result["total"],
        confirmed=bool(row["confirmation"]),
        delivery=row["state"],
    )


def _detail(db, folder, row):
    result = json.loads(row["result"])
    recent = db.execute(
        SELECT + " WHERE m.rowid != ? ORDER BY m.rowid DESC LIMIT 5", (row["number"],)
    )
    return _summary(row) | dict(
        body=row["body"],
        result=result,
        version=_version(row),
        buyer=BUYER,
        draft=row["draft"] if row["draft"] is not None else result["answer"],
        requested=local_time(row["requested"]) if row["requested"] else None,
        eligible=bool(row["reply"] and _lines(result)),
        reservation=_reservation(folder, row),
        history=[_summary(r) for r in recent],
    )


def _queue(db, query, stage, source, offset, confirmed):
    db.create_function("fold", 1, str.casefold)
    filters = " WHERE 1=1"
    values = []
    if query:
        filters += " AND (instr(fold(m.body), ?) OR cast(m.rowid AS TEXT)=?)"
        values.extend([query.casefold(), query.removeprefix("№")])
    if confirmed:
        filters += " AND c.confirmation IS NOT NULL"
    if source:
        filters += " AND m.source=?"
        values.append(source)
    counts = dict(
        db.execute("SELECT stage,count(*) FROM (" + SELECT + filters + ") GROUP BY stage", values)
    )
    if stage:
        filters += " AND coalesce(c.stage,'new')=?"
        values.append(stage)
    rows = db.execute(
        SELECT + filters + " ORDER BY m.rowid DESC LIMIT ? OFFSET ?", (*values, PAGE, offset)
    )
    return dict(items=[_summary(r) for r in rows], counts=counts, limit=PAGE)


def _gmail(folder):
    counts = dict(review=0, sending=0, read=0, unavailable=0)
    for path in folder.glob("mail-*.db"):
        if not re.fullmatch(r"mail-[0-9a-f]{64}\.db", path.name) or path.is_symlink():
            continue
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                result = db.execute(
                    "SELECT count(*) FILTER(WHERE state='review'),count(*) FILTER(WHERE state='sending') FROM jobs"
                ).fetchone()
                counts["review"] += result[0]
                counts["sending"] += result[1]
                counts["read"] += 1
        except sqlite3.Error:
            counts["unavailable"] += 1
    return counts


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(max_length=64)
    draft: str = Field(max_length=30000)
    stage: Stage


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(max_length=64)
    confirm: bool
    deadline: str | None = Field(default=None, max_length=16)


class Finish(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Source
    action: Literal["issued", "cancelled"]
    code: str = Field(pattern=r"^[a-f0-9]{16}$")
    confirm: bool


def _reserve(folder, row, data):
    if (
        not data.confirm
        or not row["confirmation"]
        or row["stage"] == "closed"
        or row["state"] != "delivered"
    ):
        raise HTTPException(
            409, "Нужны открытая заявка, согласие покупателя и одобрение менеджера."
        )
    requested = row["requested"]
    try:
        deadline = parse_date(data.deadline) if data.deadline else requested
        if not deadline or deadline <= time.time() or (requested and deadline != requested):
            raise ValueError
    except (ValueError, OverflowError, OSError) as exc:
        raise HTTPException(422, "Проверьте срок резерва и время поставщика.") from exc
    if _reservation(folder, row):
        raise HTTPException(409, "Резерв уже оформлялся. Обновите заявку.")
    book = _book(folder, row["source"], lambda *_: deadline)
    try:
        code, message = book.reserve(BUYER, row["id"], _lines(json.loads(row["result"])), requested)
    except (ValueError, OSError, sqlite3.Error) as exc:
        raise HTTPException(409, "Проверьте источник, актуальность склада и резервы.") from exc
    if not code:
        raise HTTPException(409, message)


def _active(folder):
    items = []
    for source in get_args(Source):
        for code, lines, deadline in _book(folder, source).active():
            items.append(
                dict(
                    code=code,
                    source=source,
                    lines=list(stored_lines(lines)),
                    deadline=local_time(deadline),
                    until=deadline,
                )
            )
    return sorted(items, key=lambda item: item["until"])


def install_manager(app: FastAPI, folder):
    folder = Path(folder).resolve()

    @app.get("/manager")
    def page():
        return FileResponse(Path(__file__).with_name("manager.html"))

    @app.get("/api/manager/requests")
    def queue(
        q: str = Query("", max_length=120),
        stage: Stage | None = None,
        source: Source | None = None,
        confirmed: bool = False,
        offset: int = Query(0, ge=0, le=1_000_000_000),
    ):
        with _connect(folder) as db:
            return _queue(db, q.strip(), stage, source, offset, confirmed)

    @app.get("/api/manager/requests/{number}")
    def detail(number: int):
        with _connect(folder) as db:
            return _detail(db, folder, _get(db, number))

    @app.post("/api/manager/requests/{number}")
    def save(number: int, data: Edit):
        with _connect(folder, write=True) as db:
            row = _get(db, number, data.version)
            db.execute(
                """INSERT INTO manager_cases(message,draft,stage,version) VALUES(?,?,?,1)
                ON CONFLICT(message) DO UPDATE SET draft=excluded.draft,stage=excluded.stage,version=version+1""",
                (row["id"], data.draft, data.stage),
            )
            return _detail(db, folder, _get(db, number))

    @app.post("/api/manager/requests/{number}/reserve")
    def reserve(number: int, data: Approval):
        with _connect(folder, write=True) as db:
            row = _get(db, number, data.version)
            _reserve(folder, row, data)
            db.execute("UPDATE manager_cases SET version=version+1 WHERE message=?", (row["id"],))
            return _detail(db, folder, _get(db, number))

    @app.get("/api/manager/reserves")
    def active():
        return _active(folder)

    @app.post("/api/manager/reserves")
    def finish(data: Finish):
        if not data.confirm:
            raise HTTPException(422, "Подтвердите действие с резервом.")
        success, message = _book(folder, data.source).finish(data.code, data.action)
        if not success:
            raise HTTPException(409, message)
        return dict(message=message)

    @app.get("/api/manager/review")
    def review():
        stats = _gmail(folder)
        if stand := getattr(app.state, "stand", None):
            return dict(stats, stand=stand.read())
        return stats
