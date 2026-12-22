"""Локальная почта и веб-страница. Внешних получателей нет."""

import asyncio
import json
import smtplib
import sqlite3
from contextlib import asynccontextmanager
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import make_msgid
from pathlib import Path
from typing import Annotated, Literal

import uvicorn
from aiosmtpd.controller import Controller
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

import auth
import manager
from catalog import Catalog, snapshot, watching
from excel_map import install_excel
from quotes import product_key, quote
from reservations import Book
from sources import ROOT, init

BUYER = "buyer@example.test"
SALES = "sales@example.test"
Source = Literal["onec", "excel", "bitrix", "export"]
HOST = "127.0.0.1"


def warehouse(folder, source):
    return Book(folder, SALES, source, lambda: snapshot(source, folder))


def send(port, sender, to, body, key, source, *, parent=None):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = "Заявка" if sender == BUYER else "Re: Заявка"
    msg["Message-ID"] = key if sender == BUYER else make_msgid(domain="example.test")
    msg["X-Demo-Source"] = source
    if parent:
        msg["In-Reply-To"] = parent
    if sender == SALES:
        msg["In-Reply-To"] = key
    msg.set_content(body)
    with smtplib.SMTP(HOST, port, timeout=135) as smtp:
        smtp.send_message(msg)


class Mail:
    def __init__(self, folder, port):
        self.folder = folder
        self.port = port
        self.db = folder / "demo.db"

    def receive(self, msg, body):
        key = str(msg["Message-ID"])
        source = str(msg.get("X-Demo-Source", "onec"))
        if not msg["Message-ID"] or len(key) > 200 or len(body) > 3000 or not body:
            return "550 Invalid request"
        if "In-Reply-To" in msg:
            return manager.receive_confirmation(self.folder, msg, body)
        ledger = warehouse(self.folder, source)
        result = quote(body, ledger.available)
        ledger.verify_quote()
        with sqlite3.connect(self.db) as db:
            row = db.execute(
                "INSERT OR IGNORE INTO messages(id,source,body,result,state) VALUES(?,?,?,?,'pending')",
                (key, source, body, json.dumps(result)),
            )
            if not row.rowcount:
                return "250 Duplicate"
        send(self.port, SALES, BUYER, result["answer"], key, source)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope):
        try:
            msg = BytesParser(policy=policy.default).parsebytes(envelope.content)
            if msg.get_content_type() != "text/plain" or msg.get("Auto-Submitted"):
                return "550 Plain text only"
            body = msg.get_content().strip().replace("\r\n", "\n")
            pair = (envelope.mail_from, envelope.rcpt_tos)
            if pair == (BUYER, [SALES]):
                return await asyncio.to_thread(self.receive, msg, body)
            if pair == (SALES, [BUYER]):
                key = str(msg["In-Reply-To"])
                with sqlite3.connect(self.db) as db:
                    row = db.execute(
                        "SELECT result FROM messages WHERE id=? AND state='pending'", (key,)
                    ).fetchone()
                    if row and json.loads(row[0])["answer"] == body:
                        db.execute("UPDATE messages SET state='delivered' WHERE id=?", (key,))
                        manager.link_reply(db, key, str(msg["Message-ID"]))
                        return "250 OK"
            return "550 Local delivery only"
        except Exception:
            return "451 Check source and message"

    def history(self):
        with sqlite3.connect(self.db) as db:
            db.row_factory = sqlite3.Row
            return [
                dict(row) | {"result": json.loads(row["result"])}
                for row in db.execute(
                    "SELECT * FROM messages WHERE state='delivered' ORDER BY rowid DESC LIMIT 20"
                )
            ]


class Letter(BaseModel):
    source: Source
    body: str = Field(min_length=1, max_length=3000)


def page_data(source, folder, offset, limit, name):
    try:
        stock = warehouse(folder, source).available()
        if isinstance(stock, Catalog):
            page = stock.page(offset, limit)
            size = stock.size
            requested = stock.select([product_key(n) for n in name])
        else:
            page = stock[offset : offset + limit]
            size = len(stock)
            requested = [row for row in stock if row.name in name]
        file_time = None
        if isinstance(stock, Catalog) and source in ("excel", "export"):
            file_time = json.loads(stock.stamp)[3] // 1_000_000
        return dict(size=size, items=page, requested=requested, file_time=file_time)
    except Exception as exc:
        raise HTTPException(422, "Проверьте данные и дату обновления склада") from exc


class SimulatedConfirmation(BaseModel):
    message: str = Field(max_length=200)


def install_simulation(app, folder, port):
    @app.post("/api/simulate-confirmation")
    def simulate(body: SimulatedConfirmation, request: Request):
        if request.state.user["role"] != "admin":
            raise HTTPException(403, "Нужна роль администратора")
        with sqlite3.connect(folder / "demo.db") as db:
            row = db.execute(
                "SELECT source FROM messages WHERE state='delivered' AND id=?", (body.message,)
            ).fetchone()
            reply = manager.reply_id(db, body.message)
        if not row or not reply:
            raise HTTPException(404, "Не найдено тестовое предложение")
        try:
            send(
                port,
                BUYER,
                SALES,
                "Подтверждаю заказ",
                make_msgid(domain="example.test"),
                row[0],
                parent=reply,
            )
        except (OSError, smtplib.SMTPException) as exc:
            raise HTTPException(409, "Заказ уже подтверждён или недоступен") from exc
        return {"ok": True}


def application(folder=ROOT, port=1025, *, seed_excel=True):
    mail = Mail(folder, port)

    @asynccontextmanager
    async def lifespan(app):
        init(folder, seed_excel=seed_excel)
        server = Controller(mail, hostname=HOST, port=port, data_size_limit=32768)
        server.start()
        try:
            with watching(folder, ["excel", "bitrix", "export"], optional_export=True):
                yield
        finally:
            server.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    auth.install_auth(app, folder)
    manager.install_manager(app, folder)
    install_excel(app, folder)
    install_simulation(app, folder, port)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"]
    )

    @app.get("/")
    def page():
        return FileResponse(Path(__file__).with_name("index.html"))

    @app.get("/stock.xlsx")
    def download():
        return FileResponse(folder / "stock.xlsx", filename="stock.xlsx")

    @app.get("/api/catalog/{source}")
    def catalog_page(
        source: Source,
        offset: int = Query(0, ge=0, le=100000),
        limit: int = Query(50, ge=1, le=100),
        name: Annotated[list[str] | None, Query(max_length=30)] = None,
    ):
        return page_data(source, folder, offset, limit, name or [])

    @app.get("/api/stock/{source}")
    def stock(
        source: Source,
        offset: int = Query(0, ge=0, le=100000),
        limit: int = Query(100, ge=1, le=100),
    ):
        return catalog_page(source, offset, limit, [])["items"]

    @app.get("/api/mail")
    def history():
        return mail.history()

    @app.post("/api/preview")
    def preview(letter: Letter):
        try:
            return quote(letter.body, warehouse(folder, letter.source).available)
        except Exception as exc:
            raise HTTPException(422, "Проверьте данные и дату обновления склада") from exc

    @app.post("/api/mail")
    def post(letter: Letter):
        try:
            key = make_msgid(domain="example.test")
            send(port, BUYER, SALES, letter.body, key, letter.source)
            return next(row for row in mail.history() if row["id"] == key)
        except Exception as exc:
            raise HTTPException(503, "Проверьте SMTP и источник данных") from exc

    return app


if __name__ == "__main__":
    uvicorn.run(application(), host=HOST, port=8765, access_log=False)
