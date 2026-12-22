"""Operator-only console. All writes require explicit, role-specific bearer credentials."""

import hmac
import os
import secrets
import time
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from . import reports, store
from .schema import Company, Payment, Profile, Pulse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FILES = """pyproject.toml uv.lock gmail_test.py services.py monitor.py mail_queue.py spam_review.py
quotes.py order_text.py catalog.py excel_map.py sources.py demo_goods.py quantities.py gemini.py vps_credentials.py dialogue.py
options.py reservations.py deploy/metrazh-mail.service deploy/set-credential.sh
n9n/__init__.py n9n/schema.py n9n/agent.py n9n/catalog.py n9n/metrics.py
n9n/agent.service n9n/agent.timer n9n/install.sh n9n/VPS.md n9n/example.py n9n/example.json""".split()


def package(c: Company) -> bytes:
    p = Profile.model_validate(c.model_dump(include=set(Profile.model_fields)))
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as z:
        for path in FILES:
            z.write(ROOT / path, path)
        z.writestr("company.json", p.model_dump_json(indent=2))
    return buf.getvalue()


def secret(request: Request) -> str:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if scheme != "Bearer" or len(value) < 32 or not value.isascii():
        raise HTTPException(401, "Нужен ключ доступа")
    return value


def authorize(request: Request, expected: str):
    if not expected or not hmac.compare_digest(secret(request), expected):
        raise HTTPException(403, "Неверный ключ или функция отключена")


def validate_pulse(db, p: Pulse, key: str, now: int):
    row = db.execute("SELECT * FROM clients WHERE code=?", (p.code,)).fetchone()
    if not row or not hmac.compare_digest(row["digest"] or "", store.token_digest(key)):
        raise HTTPException(403, "Узел не зарегистрирован")
    company = Company.model_validate_json(row["config"])
    if not company.active:
        raise HTTPException(409, "Мониторинг на паузе")
    if abs(now - p.at) > 180 or p.month != datetime.fromtimestamp(p.at, UTC).strftime("%Y-%m"):
        raise HTTPException(422, "Проверьте время VPS")
    if row["pulse"] and Pulse.model_validate_json(row["pulse"]).at >= p.at:
        raise HTTPException(409, "Отчёт устарел")
    reports.record(db, company, p.at, p)
    db.execute("UPDATE clients SET pulse=?,seen=? WHERE code=?", (p.model_dump_json(), now, p.code))


def static_routes(app: FastAPI):
    @app.middleware("http")
    async def protect(request: Request, call_next):
        length = request.headers.get("content-length", "0")
        if (
            "transfer-encoding" in request.headers
            or not length.isdecimal()
            or len(length) > 6
            or int(length) > 8192
        ):
            return Response(status_code=413)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
                "Referrer-Policy": "no-referrer",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        fields = sorted({str(e["loc"][-1])[:40] for e in exc.errors() if e["loc"]})
        return JSONResponse({"detail": "Проверьте поля " + ", ".join(fields)}, 422)

    @app.get("/")
    def page():
        return FileResponse(HERE / "index.html")

    @app.get("/assets/{name}")
    def asset(name: Literal["app.js", "style.css", "m.svg"]):
        return FileResponse(HERE / name)


def application(path: Path, admin: str, bot: str = "", billing: str = "") -> FastAPI:
    keys = [key for key in (admin, bot, billing) if key]
    if (
        not admin
        or len(keys) != len(set(keys))
        or any(len(k) < 32 or not k.isascii() or not k.isprintable() or " " in k for k in keys)
    ):
        raise ValueError("Нужны разные ключи длиной от 32 символов без пробелов")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with store.transaction(path) as db:
        db.executescript(store.SCHEMA)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    static_routes(app)

    @app.get("/api/months")
    def report(request: Request):
        authorize(request, admin)
        with store.transaction(path) as db:
            return Response(
                reports.export(db),
                media_type="text/csv",
                headers={"Content-Disposition": "attachment; filename=metrazh-months.csv"},
            )

    @app.get("/api/overview")
    def overview(request: Request):
        authorize(request, admin)
        with store.transaction(path) as db:
            return store.overview(db, int(time.time()))

    @app.post("/api/companies")
    def save(request: Request, c: Company, revision: int | None = None):
        authorize(request, admin)
        with store.transaction(path) as db:
            store.save(db, c, int(time.time()), revision)
        return {"code": c.code}

    @app.get("/api/companies/{code}/package")
    def archive(request: Request, code: str):
        authorize(request, admin)
        with store.transaction(path) as db:
            c = Company.model_validate_json(store.client(db, code)["config"])
        return Response(
            package(c),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="metrazh-{c.code}.zip"'},
        )

    @app.post("/api/companies/{code}/rotate")
    def rotate(request: Request, code: str):
        authorize(request, admin)
        key = secrets.token_urlsafe(36)
        with store.transaction(path) as db:
            store.client(db, code)
            db.execute("UPDATE clients SET digest=? WHERE code=?", (store.token_digest(key), code))
            store.emit(db, code, "key", "Выпущен ключ узла", int(time.time()))
        return {"key": key}

    @app.post("/api/payment")
    def payment(request: Request, p: Payment):
        authorize(request, admin)
        with store.transaction(path) as db:
            return store.renew(db, p, int(time.time()))

    @app.post("/integrations/paid")
    def paid(request: Request, p: Payment):
        authorize(request, billing)
        with store.transaction(path) as db:
            return store.renew(db, p, int(time.time()))

    @app.post("/agent/pulse")
    def pulse(request: Request, p: Pulse):
        with store.transaction(path) as db:
            validate_pulse(db, p, secret(request), int(time.time()))
        return {"ok": True}

    @app.post("/integrations/{channel}/claim")
    def claim(request: Request, channel: Literal["telegram", "crm"]):
        authorize(request, bot)
        now = int(time.time())
        with store.transaction(path) as db:
            store.overview(db, now, True)
            rows = db.execute(
                f"""SELECT id,code,kind,message,created FROM events
                WHERE {channel} BETWEEN 0 AND ? AND created>=? ORDER BY id LIMIT 30""",
                (now, now - 86400),
            ).fetchall()
            db.executemany(
                f"UPDATE events SET {channel}=? WHERE id=?", [(now + 300, r["id"]) for r in rows]
            )
        return [dict(row) for row in rows]

    @app.post("/integrations/{channel}/ack/{event_id}")
    def ack(request: Request, channel: Literal["telegram", "crm"], event_id: int):
        authorize(request, bot)
        with store.transaction(path) as db:
            db.execute(f"UPDATE events SET {channel}=-1 WHERE id=? AND {channel}>0", (event_id,))
        return {"ok": True}

    return app


if __name__ == "__main__":
    os.umask(0o077)
    admin = os.getenv("METRAZH_ADMIN")
    if not admin:
        if not os.isatty(1):
            raise SystemExit("Задайте METRAZH_ADMIN в защищённом окружении.")
        admin = secrets.token_urlsafe(36)
        print("Ключ оператора на этот запуск (не пересылайте):", admin)
    uvicorn.run(
        application(
            ROOT / "data/control/hub.db",
            admin,
            os.getenv("METRAZH_N8N", ""),
            os.getenv("METRAZH_BILLING", ""),
        ),
        host="127.0.0.1",
        port=8787,
        access_log=False,
    )
