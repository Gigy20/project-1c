import calendar
import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi import HTTPException

from . import reports
from .schema import Company, Payment

SCHEMA = (
    reports.TABLE
    + """
CREATE TABLE IF NOT EXISTS clients(
 code TEXT PRIMARY KEY, config TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
 digest TEXT, seen INTEGER, pulse TEXT, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS payments(
 ref TEXT PRIMARY KEY, code TEXT, period TEXT, rub INTEGER, next TEXT, received INTEGER,
 UNIQUE(code,period));
CREATE TABLE IF NOT EXISTS events(
 id INTEGER PRIMARY KEY, key TEXT UNIQUE, code TEXT, kind TEXT, message TEXT, created INTEGER,
 telegram INTEGER DEFAULT 0, crm INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS tg_queue ON events(telegram,id);
CREATE INDEX IF NOT EXISTS crm_queue ON events(crm,id);
CREATE TABLE IF NOT EXISTS faults(code TEXT, problem TEXT, PRIMARY KEY(code,problem));
"""
)


@contextmanager
def transaction(path: Path):
    with closing(sqlite3.connect(path, timeout=8)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        yield db


def token_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def client(db, code: str):
    row = db.execute("SELECT * FROM clients WHERE code=?", (code,)).fetchone()
    if not row:
        raise HTTPException(404, "Компания не найдена")
    return row


def emit(db, code, kind, message, now, key=None):
    db.execute(
        "INSERT OR IGNORE INTO events(key,code,kind,message,created) VALUES(?,?,?,?,?)",
        (key, code, kind, f"{code} · {message}", now),
    )


def save(db, c: Company, now: int, revision: int | None = None):
    if revision is None:
        try:
            db.execute(
                "INSERT INTO clients(code,config,created) VALUES(?,?,?)",
                (c.code, c.model_dump_json(), now),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Этот код уже занят") from None
    else:
        row = client(db, c.code)
        prev = Company.model_validate_json(row["config"])
        if row["revision"] != revision or c.due != prev.due:
            raise HTTPException(409, "Обновите страницу. Дата меняется при оплате.")
        if (prev.source, prev.warehouse) != (c.source, c.warehouse):
            raise HTTPException(409, "Для смены склада или источника создайте новый профиль.")
        db.execute(
            "UPDATE clients SET config=?,revision=revision+1 WHERE code=?",
            (c.model_dump_json(), c.code),
        )
    reports.record(db, c, now)
    emit(db, c.code, "profile", "Карточка обновлена" if revision else "Подключение создано", now)


def renew(db, p: Payment, now: int):
    prior = db.execute("SELECT * FROM payments WHERE ref=?", (p.ref,)).fetchone()
    if prior:
        if (prior["code"], prior["period"], prior["rub"]) != (p.code, str(p.period), p.rub):
            raise HTTPException(409, "Номер платежа уже использован")
        return {"due": prior["next"], "duplicate": True}
    c = Company.model_validate_json(client(db, p.code)["config"])
    if p.period != c.due or c.fee != p.rub or not c.active:
        raise HTTPException(409, "Сверьте период, статус и сумму с карточкой")
    d = max(c.due, datetime.fromtimestamp(now, UTC).date())
    year, month = d.year + d.month // 12, d.month % 12 + 1
    c.due = date(year, month, min(d.day, calendar.monthrange(year, month)[1]))
    db.execute(
        "INSERT INTO payments VALUES(?,?,?,?,?,?)",
        (p.ref, p.code, str(p.period), p.rub, str(c.due), now),
    )
    db.execute(
        "UPDATE clients SET config=?,revision=revision+1 WHERE code=?",
        (c.model_dump_json(), c.code),
    )
    reports.record(db, c, now)
    db.execute("UPDATE events SET telegram=-1, crm=-1 WHERE kind='billing' AND code=?", (c.code,))
    emit(db, c.code, "paid", f"Оплата {p.rub} ₽. Следующий платёж {c.due}", now)
    return {"due": str(c.due), "duplicate": False}


def problems(c: Company, p: dict, now: int) -> set[str]:
    issues = set()
    if not p or now - p["at"] > 600:
        return {"Нет связи с VPS более 10 минут"}
    if p["mail"] != "ok":
        issues.add("Почта выключена" if p["mail"] == "off" else "Нет свежего опроса Gmail")
    if not p["catalog_ok"] or not 0 <= now - p["synced"] <= 86400:
        issues.add("Проверьте синхронизацию склада")
    if not p["backup"] or not 0 <= now - p["backup"] <= 36 * 3600:
        issues.add("Нет свежей отметки о резервном копировании")
    if p["disk_free_mb"] < 1024:
        issues.add("На диске меньше 1 ГБ")
    if p["pending"] >= 30:
        issues.add("В очереди 30 писем или больше")
    if p["month"] != datetime.fromtimestamp(now, UTC).strftime("%Y-%m"):
        return issues
    if p["unpriced"]:
        issues.add("Часть вызовов ИИ без данных о стоимости")
    if c.ai and c.budget_cents and p["cost_micro"] >= 8000 * c.budget_cents:
        issues.add(
            "Расход ИИ достиг 100%"
            if p["cost_micro"] >= 10000 * c.budget_cents
            else "Расход ИИ достиг 80%"
        )
    return issues


def changes(db, c: Company, issues: set[str], now: int):
    before = {r[0] for r in db.execute("SELECT problem FROM faults WHERE code=?", (c.code,))}
    for issue in sorted(before - issues):
        db.execute("DELETE FROM faults WHERE code=? AND problem=?", (c.code, issue))
        if c.active:
            emit(db, c.code, "resolved", f"Снято предупреждение «{issue}»", now)
    for issue in sorted(issues - before):
        db.execute("INSERT INTO faults VALUES(?,?)", (c.code, issue))
        emit(db, c.code, "alert", issue, now)


def company_view(db, row, now: int, day: date, scan: bool) -> dict:
    c = Company.model_validate_json(row["config"])
    p = json.loads(row["pulse"] or "{}")
    days = (c.due - day).days
    issues = problems(c, p, now) if c.active and (p or now - row["created"] > 600) else set()
    if scan:
        if c.active:
            reports.record(db, c, now)
        changes(db, c, issues, now)
        if c.active and days <= 7:
            label = (
                "Просрочка"
                if days < 0
                else "Сегодня"
                if not days
                else "До 3 дней"
                if days <= 3
                else "До 7 дней"
            )
            emit(
                db,
                c.code,
                "billing",
                f"{label} · платёж {c.fee} ₽ к {c.due}",
                now,
                f"{c.code}/{c.due}/{label}",
            )
    return dict(
        **c.model_dump(mode="json"),
        revision=row["revision"],
        pulse=p,
        seen=row["seen"],
        days=days,
        issues=sorted(issues),
        paired=bool(row["digest"]),
    )


def overview(db, now: int, scan: bool = False):
    day = datetime.fromtimestamp(now, UTC).date()
    clients = [
        company_view(db, r, now, day, scan)
        for r in db.execute("SELECT * FROM clients ORDER BY code")
    ]
    active = [c for c in clients if c["active"]]
    fee = sum(c["fee"] for c in active)
    overdue = sum(c["days"] < 0 for c in active)
    faults = sum(bool(c["issues"]) for c in active)
    ai = (
        sum(
            c["pulse"].get("cost_micro", 0) * c["usd_rub"]
            for c in active
            if c["pulse"].get("month") == str(day)[:7]
        )
        / 1_000_000
    )
    if scan and active:
        emit(
            db,
            "all",
            "daily",
            f"{day} · Компаний {len(active)}, предупреждения у {faults}, просрочки {overdue}. Подписки {fee} ₽/мес. ИИ с начала месяца ≈{ai:.2f} ₽.",
            now,
            f"daily/{day}",
        )
        db.execute("DELETE FROM events WHERE created<?", (now - 90 * 86400,))
    return dict(
        clients=clients,
        monthly=fee,
        overdue=overdue,
        faults=faults,
        ai=round(ai, 2),
        day=str(day),
        payments=[
            dict(r)
            for r in db.execute("SELECT * FROM payments ORDER BY received DESC,rowid DESC LIMIT 50")
        ],
        events=[dict(r) for r in db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 50")],
    )
