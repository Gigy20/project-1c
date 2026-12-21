"""Личный кабинет, временная база и локальная почта на 127.0.0.1."""

import json
import socket
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email.message import EmailMessage
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

import manager
from demo import BUYER, SALES, application
from mail_queue import Journal
from quotes import quote
from reservations import DATE, Book, Line
from sources import init, snapshot
from web_testing import sign_in

FULL = "ВВГнг 3х2,5 80 м"
PARTIAL = "ВВГнг 3х2,5 150 м\nВВГнг 3х1,5 200 м"
QUEUE = "/api/manager/requests"
FIRST = QUEUE + "/1"
HOLDS = "/api/manager/reserves"


def tomorrow():
    return time.strftime(DATE, time.localtime(time.time() + 86400))


class Manager(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        init(self.folder)
        self.client = TestClient(application(self.folder))
        sign_in(self.client, self.folder, "manager")

    def add(self, body=FULL, key="<one@local>", state="delivered", reply=None):
        with sqlite3.connect(self.folder / "demo.db") as db:
            result = quote(body, snapshot("onec", self.folder))
            db.execute(
                "INSERT INTO messages(id,source,body,result,state) VALUES(?,?,?,?,?)",
                (key, "onec", body, json.dumps(result), state),
            )
            if reply:
                manager.link_reply(db, key, reply)

    def test_existing_database_search_draft_race(self):
        self.add(PARTIAL)
        self.add("<script>alert(1)</script>", "<other@local>", "pending")
        c = self.client
        self.assertEqual(c.get("/manager").status_code, 200)
        self.assertEqual(c.get(QUEUE).json()["items"][0]["delivery"], "pending")
        page = c.get(QUEUE, params={"q": "ввгнг", "stage": "new", "source": "onec"}).json()
        self.assertEqual(page["counts"], {"new": 1})
        self.assertEqual(page["items"][0]["total"], 2150000)
        row = c.get(FIRST).json()
        self.assertFalse(row["eligible"])
        self.assertEqual(row["history"][0]["number"], 2)
        payload = dict(version=row["version"], draft="Уточним срок", stage="working")
        self.assertEqual(c.post(FIRST, json=payload | {"confirmed": True}).status_code, 422)
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda _: c.post(FIRST, json=payload).status_code, range(2)))
        self.assertEqual(sorted(codes), [200, 409])
        saved = c.get(FIRST).json()
        self.assertEqual(saved["draft"], payload["draft"])
        self.assertEqual(saved["stage"], "working")
        self.assertEqual(row["result"], saved["result"])
        self.assertEqual(c.get(FIRST + "9").status_code, 404)
        self.assertEqual(c.get(QUEUE + "?stage=working").json()["items"][0]["number"], 1)
        self.assertEqual(c.get(QUEUE + "?confirmed=true").json()["items"], [])

    def test_no_spoofing_or_unapproved_reserve(self):
        self.add(reply="<reply@local>")
        self.add(PARTIAL, "<other@local>", reply="<partial@local>")
        c = self.client
        payload = dict(version=c.get(FIRST).json()["version"], confirm=True, deadline=tomorrow())
        self.assertEqual(c.post(FIRST + "/reserve", json=payload).status_code, 409)
        self.assertEqual(
            c.post("/api/simulate-confirmation", json={"message": "<one@local>"}).status_code, 403
        )

        def confirm(body, parent="<reply@local>", sender=BUYER, source="onec"):
            msg = EmailMessage()
            msg["From"] = sender
            msg["To"] = SALES
            msg["Message-ID"] = "<event@local>"
            msg["In-Reply-To"] = parent
            msg["X-Demo-Source"] = source
            return manager.receive_confirmation(self.folder, msg, body)

        text = "Подтверждаю заказ до " + str(payload["deadline"])
        for result in (
            confirm("Да"),
            confirm(text, "<one@local>"),
            confirm(text, "<partial@local>"),
            confirm(text, sender="other@example.test"),
            confirm(text, source="excel"),
        ):
            self.assertTrue(result.startswith("550"))
        self.assertEqual(confirm(text), "250 OK")
        self.assertEqual(confirm(text), "250 OK")
        self.assertEqual(c.post(FIRST + "/reserve", json=payload).status_code, 409)
        payload["version"] = c.get(FIRST).json()["version"]
        self.assertEqual(
            c.post(FIRST + "/reserve", json=payload | {"confirm": False}).status_code, 409
        )
        self.assertEqual(
            c.post(FIRST + "/reserve", json=payload | {"deadline": "01.01.2099 13:15"}).status_code,
            422,
        )
        with sqlite3.connect(self.folder / "demo.db") as db:
            db.execute("UPDATE warehouse SET price=price+1")
        self.assertEqual(c.post(FIRST + "/reserve", json=payload).status_code, 409)
        self.assertEqual(c.get(HOLDS).json(), [])

    def test_gmail_aggregates_only(self):
        c = self.client
        url = "/api/manager/review"
        with closing(Journal(self.folder, "private@example.test", "onec")) as journal:
            with journal.db:
                journal.db.execute(
                    "INSERT INTO jobs(uid,owner,state) VALUES(147,'secret','review'),(148,'private','sending')"
                )
            self.assertEqual(c.get(url).json()["unavailable"], 1)
        self.assertEqual(c.get(url).json(), dict(review=1, sending=1, read=1, unavailable=0))

    def test_other_scope_not_visible(self):
        book = Book(
            self.folder,
            "other@example.test",
            "onec",
            lambda: snapshot("onec", self.folder),
            approve=lambda *_: int(time.time()) + 600,
        )
        item = snapshot("onec", self.folder)[0]
        code, _ = book.reserve(
            BUYER, "request", [Line(item.name, 1, item.price, False, item.unit, item.sku)]
        )
        self.assertIsNotNone(code)
        self.assertEqual(self.client.get(HOLDS).json(), [])
        data = dict(code=code, source="onec", action="issued", confirm=True)
        self.assertEqual(self.client.post(HOLDS, json=data).status_code, 409)
        self.assertTrue(book.active())

    def test_local_reply_approval_and_finish(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        app = application(self.folder, port)
        with TestClient(app) as admin:
            sign_in(admin, self.folder)
            c = TestClient(app)
            c.headers.update({"X-Metrazh": "1"})
            c.cookies.update(self.client.cookies)
            for number, action in enumerate(("cancelled", "issued"), 1):
                order = dict(body=FULL, source="onec")
                key = c.post("/api/mail", json=order).json()["id"]
                self.assertEqual(
                    admin.post("/api/simulate-confirmation", json=dict(message=key)).status_code,
                    200,
                )
                path = f"{QUEUE}/{number}"
                request = c.get(path).json()
                self.assertTrue(request["confirmed"])
                approval = dict(confirm=True, deadline=tomorrow(), version=request["version"])
                held = c.post(path + "/reserve", json=approval).json()
                self.assertEqual(held["reservation"]["state"], "held")
                self.assertEqual(c.post(path + "/reserve", json=approval).status_code, 409)
                self.assertEqual(c.post("/api/preview", json=order).json()["lines"][0]["qty"], 20)
                code = held["reservation"]["code"]
                self.assertEqual(c.get(HOLDS).json()[0]["code"], code)
                data = dict(code=code, source="onec", action=action, confirm=True)
                self.assertEqual(c.post(HOLDS, json=data | {"confirm": False}).status_code, 422)
                self.assertEqual(c.post(HOLDS, json=data).status_code, 200)
                self.assertEqual(c.post(HOLDS, json=data).status_code, 409)
                self.assertEqual(c.get(path).json()["reservation"]["state"], action)
                self.assertEqual(c.get(HOLDS).json(), [])
                approval["version"] = held["version"]
                self.assertEqual(c.post(path + "/reserve", json=approval).status_code, 409)
