"""Локальные проверки импорта без внешних сервисов."""

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import Workbook

from catalog import snapshot
from demo import application
from dialogue import Dialogue
from options import request_specs
from quotes import quote
from reservations import Book, Line
from sources import PRODUCT_HEAD, UNIT_HEAD, SnapshotAgeError, init
from web_testing import sign_in


def workbook(path, count, price=125):
    book = Workbook(write_only=True)
    sheet = book.create_sheet()
    sheet.append(PRODUCT_HEAD + [UNIT_HEAD])
    for i in range(count):
        sheet.append([f"Товар {i}", price, 15, 5, None, "шт"])
    book.save(path)


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.root / "stock.xlsx"
        workbook(self.file, 120)

    def test_repeat_without_excel(self):
        self.assertEqual(quote("Товар 119 2 шт", snapshot("excel", self.root))["total"], 25000)
        with patch("sources.load_workbook", side_effect=AssertionError):
            self.assertEqual(quote("Товар 119 2 шт", snapshot("excel", self.root))["total"], 25000)

    def test_bad_refresh_and_restart(self):
        old = snapshot("excel", self.root)
        workbook(self.file, 12, 230)
        with self.assertRaises(SnapshotAgeError):
            old.page(0, 1)
        stock = snapshot("excel", self.root)
        self.assertEqual(stock.size, 12)
        self.assertEqual(quote("Товар 0 2 шт", stock)["total"], 46000)
        book = Workbook()
        sheet = book.active
        sheet.append(PRODUCT_HEAD + [UNIT_HEAD])
        sheet.append(["Первая", 1, 5, 0, None, "шт"])
        sheet.append(["Ошибка", "=1+1", 5, 0, None, "шт"])
        book.save(self.file)
        with self.assertRaises(ValueError):
            snapshot("excel", self.root)
        with closing(sqlite3.connect(stock.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM products").fetchone()[0], 12)
        self.file.write_bytes(b"not an xlsx")
        with self.assertRaises(ValueError):
            snapshot("excel", self.root)
        self.file.unlink()
        init(self.root)
        self.assertFalse(self.file.exists())
        with self.assertRaises(SnapshotAgeError):
            snapshot("excel", self.root)
        workbook(self.file, 5)
        self.assertEqual(snapshot("excel", self.root).size, 5)
        os.utime(self.file, (1, 1))
        with self.assertRaises(SnapshotAgeError):
            snapshot("excel", self.root)

    def test_change_during_import(self):
        import catalog

        original = catalog.rows

        def changing(source, folder):
            yield from original(source, folder)
            workbook(self.file, 7)

        with patch("catalog.rows", side_effect=changing), self.assertRaises(SnapshotAgeError):
            snapshot("excel", self.root)
        self.assertEqual(snapshot("excel", self.root).size, 7)

    def test_sku_aggregation_and_collision(self):
        book = Workbook()
        sheet = book.active
        sheet.append(PRODUCT_HEAD + [UNIT_HEAD, "Артикул"])
        sheet.append(["Бананы (Юг)", 140, 15, 5, None, "кг", "BA-001"])
        book.save(self.file)
        stock = snapshot("excel", self.root)
        result = quote("BA-001 7 кг\nБананы Юг 8 кг", stock)
        self.assertEqual(result["total"], 140000)
        self.assertEqual(len(result["lines"]), 1)
        self.assertTrue(result["partial"])
        sheet.append(["Бананы (Север)", 150, 100, 5, None, "кг", "ba-001"])
        book.save(self.file)
        with self.assertRaises(ValueError):
            snapshot("excel", self.root)

    def test_brand_and_specs(self):
        other = self.root / "data"
        init(other)
        stock = snapshot("excel", other)
        self.assertIn("Тропинка", quote("Бананы 5 кг", stock)["answer"])
        dialog = Dialogue(request_specs("Нужен медный трехжильный кабель 20 метров"))
        self.assertIn("Демо А", dialog.follow("2,5", stock, ""))
        self.assertIn("ПВХ", dialog.follow("Чем они отличаются?", stock, ""))

    def test_paged_web(self):
        client = TestClient(application(self.root))
        sign_in(client, self.root)
        page = client.get("/api/catalog/excel", params={"offset": 100, "name": "Товар 4"}).json()
        self.assertEqual(page["size"], 120)
        self.assertEqual(len(page["items"]), 20)
        self.assertEqual(page["requested"][0]["name"], "Товар 4")
        self.assertEqual(client.get("/api/catalog/excel?limit=101").status_code, 422)
        self.assertEqual(len(client.get("/api/stock/excel").json()), 100)
        payload = {"source": "excel", "body": "Товар 119 2 шт"}
        self.assertEqual(client.post("/api/preview", json=payload).json()["total"], 25000)
        self.file.write_bytes(b"broken")
        self.assertEqual(client.post("/api/preview", json=payload).status_code, 422)

    def ledger(self, approval):
        return Book(
            self.root,
            "test@example.test",
            "excel",
            lambda: snapshot("excel", self.root),
            approve=approval,
            clock=lambda: 1,
        )

    def test_conflicting_order(self):
        barrier = threading.Barrier(2)

        def approve(*args):
            barrier.wait(timeout=10)
            return 500

        line = Line("Товар 119", 8, 12500, False, "шт")

        def reserve(user):
            return self.ledger(approve).reserve(user, "root", [line])

        read = self.ledger(None)
        quote("Товар 119 2 шт", read.available)
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(reserve, ["a", "b"]))
        self.assertEqual(sum(bool(code) for code, _ in result), 1)
        with self.assertRaises(SnapshotAgeError):
            read.verify_quote()
        self.assertEqual(quote("Товар 119 8 шт", read.available)["total"], 25000)

    def test_change_during_approval(self):
        def approve(*args):
            workbook(self.file, 120, 222)
            return 500

        read = self.ledger(None)
        quote("Товар 119 8 шт", read.available)
        code, _ = self.ledger(approve).reserve(
            "a", "root", [Line("Товар 119", 8, 12500, False, "шт")]
        )
        self.assertIsNone(code)
        self.assertFalse(read.active())
        with self.assertRaises(SnapshotAgeError):
            read.verify_quote()

    def test_json_and_bitrix(self):
        path = self.root / "onec.json"
        data = [
            dict(name=f"Позиция {i}", price=10000, amount=3, reserved=0, longest=None, unit="шт")
            for i in range(110)
        ]
        path.write_text(json.dumps(data))
        self.assertEqual(snapshot("export", self.root).size, 110)
        data[-1]["price"] = 1
        path.write_text(json.dumps(data))
        self.assertEqual(quote("Позиция 109 1 шт", snapshot("export", self.root))["total"], 1)
        with patch("catalog.time.time", return_value=60):
            self.assertEqual(snapshot("bitrix", self.root).size, 43)
        with (
            patch("catalog.time.time", return_value=121),
            patch("sources.fixture", side_effect=ValueError),
            self.assertRaises(ValueError),
        ):
            snapshot("bitrix", self.root)

    def test_synonym_and_typo(self):
        book = Workbook()
        sheet = book.active
        sheet.append(PRODUCT_HEAD + [UNIT_HEAD, "Артикул", "Синонимы"])
        sheet.append(
            ["Черепица (Юг)", 140, 15, 5, None, "шт", "AP-001", "Кровля Юг|Черепица красная"]
        )
        book.save(self.file)
        stock = snapshot("excel", self.root)
        self.assertEqual(quote("Кровля Юг 4 шт\nAP-001 8 шт", stock)["total"], 140000)
        typo = quote("Черепица Югг 4 шт", stock)
        self.assertEqual(typo["total"], 0)
        self.assertIn("Черепица (Юг)", typo["answer"])
        self.assertNotIn("₽", typo["answer"])
        self.assertFalse(quote("AP-002 2 шт", stock)["lines"])
        line = Line("Черепица (Юг)", 4, 14000, False, "шт", "AP-000")
        self.assertIsNone(self.ledger(lambda *args: 999).reserve("a", "root", [line])[0])

    def test_rollover_limit_and_worker(self):
        from catalog import watching

        with patch("sources.MAX_ROWS", 119), self.assertRaises(ValueError):
            snapshot("excel", self.root)
        ready = threading.Event()

        def checked(source, folder):
            result = snapshot(source, folder)
            ready.set()
            return result

        with patch("catalog.snapshot", side_effect=checked), watching(self.root, ["excel"]):
            self.assertTrue(ready.wait(5))
        with patch("sources.load_workbook", side_effect=AssertionError):
            self.assertEqual(snapshot("excel", self.root).size, 120)

    def test_change_during_smtp_login(self):
        from types import SimpleNamespace

        import gmail_test as gm
        from test_mailbox import ACCOUNT, A, letter

        box = gm.Mailbox(ACCOUNT)
        result = box.receive(letter(A, "mail", "Товар 119 2 шт"))
        args = SimpleNamespace(source="excel", dialog=True, service=False, send_once=False)
        with (
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.input", return_value="да"),
            patch("builtins.print"),
        ):
            server = smtp.return_value.__enter__.return_value
            server.login.side_effect = lambda *args: workbook(self.file, 120, 350)
            with self.assertRaises(SnapshotAgeError):
                gm.process(result, box, self.ledger(None), args, "", None, None, None, "dummy")
            server.send_message.assert_not_called()
