"""Контрольные цены в копейках, отдельные от данных поставщика."""

import json
import socket
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook

import gmail_test as gm
from demo import application
from import_1c import install
from quotes import quote
from reservations import Book, stored_lines
from sources import HEAD, init, snapshot
from spam_review import candidate
from test_mailbox import ACCOUNT, A
from web_testing import sign_in

# 30 видов, отдельно проверяем другие марки бананов и черепицы.
CASES = [
    ("Бананы", "Тропинка", "кг", 12990),
    ("Черепица", "Красный скат", "м²", 84500),
    ("Яблоки", "Летний сад", "кг", 11200),
    ("Картофель", "Нива", "кг", 4650),
    ("Помидоры", "Южный луч", "кг", 21800),
    ("Рис", "Белая долина", "кг", 9780),
    ("Сахар", "Кристалл", "кг", 7400),
    ("Мука", "Колосок", "кг", 5930),
    ("Кофе", "Северное утро", "кг", 145000),
    ("Чай", "Чайный склон", "уп", 23800),
    ("Молоко", "Луговое", "л", 9280),
    ("Сок", "Ягодный бор", "л", 11900),
    ("Масло", "Солнцецвет", "л", 14700),
    ("Вода", "Роднички", "л", 3300),
    ("Кирпич", "Тёплый дом", "шт", 3270),
    ("Цемент", "Монолит", "меш", 41900),
    ("Штукатурка", "Гладь", "меш", 56300),
    ("Ламинат", "Дубрава", "м²", 112000),
    ("Плитка", "Белый камень", "м²", 97000),
    ("Краска", "Палитра", "л", 39800),
    ("Утеплитель", "Слой", "уп", 172000),
    ("Труба", "Водоток", "м", 16800),
    ("Саморезы", "Крепёж", "уп", 23500),
    ("Перчатки", "Ладонь", "пар", 6900),
    ("Бумага", "Белый лист", "пач", 35100),
    ("Ручка", "Росчерк", "шт", 2550),
    ("Лампа", "Заря", "шт", 17800),
    ("Батарейки", "Импульс", "уп", 24000),
    ("Мыло", "Чистая капля", "шт", 5850),
    ("Салфетки", "Облако", "кор", 42000),
    ("Бананы", "Солнечный берег", "кг", 15900),
    ("Черепица", "Каменный двор", "шт", 12500),
    ("Черепица", "Тихая крыша", "м²", 95000),
]


class Products(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        init(self.root)
        self.items = snapshot("excel", self.root)

    def test_orders(self):
        self.assertGreaterEqual(len({x[0] for x in CASES}), 27)
        for product, brand, unit, price in CASES:
            with self.subTest(product=product, brand=brand):
                body = f"Здравствуйте! Мне нужны {product} {brand} — 3 {unit}. Сколько стоит?"
                result = quote(body, self.items)
                self.assertEqual(result["total"], 3 * price)
                self.assertIn(f"3 из 3 {unit}", result["answer"])
                msg = EmailMessage()
                msg.set_content(body)
                self.assertTrue(candidate(msg))

    def test_all_sources_and_stock_levels(self):
        path = self.root / "sample.json"
        path.write_text(json.dumps([item.model_dump() for item in self.items]), encoding="utf-8")
        install(path, self.root)
        for source in ("excel", "onec", "export", "bitrix"):
            items = snapshot(source, self.root)
            for product, brand, unit, price in CASES:
                name = f"{product} ({brand})"
                original = next(row for row in items if row.name == name)
                for reserved in (0, 3, 5):
                    with self.subTest(source=source, name=name, reserved=reserved):
                        row = original.model_copy(update={"amount": 5, "reserved": reserved})
                        rows = [row if old.name == name else old for old in items]
                        result = quote(f"{name} — 4 {unit}", rows)
                        available = min(5 - reserved, 4)
                        self.assertEqual(result["total"], available * price)
                        self.assertEqual(result["lines"][0]["qty"], available)
                        self.assertEqual(result["lines"][0]["unit"], unit)
                        self.assertIn(name, result["answer"])
                        if not available:
                            self.assertIn("Нет в наличии", result["answer"])

    def test_local_mail_and_preview(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with TestClient(application(self.root, port)) as client:
            sign_in(client, self.root)
            for product, brand, unit, price in CASES:
                with self.subTest(product=product, brand=brand):
                    payload = {"source": "excel", "body": f"{product} {brand} 3 {unit}"}
                    preview = client.post("/api/preview", json=payload).json()
                    message = client.post("/api/mail", json=payload).json()
                    self.assertEqual(message["state"], "delivered")
                    self.assertEqual(message["result"], preview)
                    self.assertEqual(preview["total"], 3 * price)

    def test_mixed_and_fractional(self):
        result = quote(
            "Бананы Тропинка 1,25 кг и Бананы (Тропинка) 1.25 кг\nЧерепица Красный скат 12,5 кв. м\nЧерепица Каменный двор 5 штук",
            self.items,
        )
        self.assertEqual(len(result["lines"]), 3)
        self.assertEqual(result["total"], 32475 + 1056250 + 62500)
        self.assertIn("2,5 из 2,5 кг", result["answer"])
        self.assertIn("12,5 м²", result["answer"])
        self.assertIn("5 шт", result["answer"])
        self.assertEqual(quote("Бананы Тропинка 0,005 кг", self.items)["total"], 65)
        partial = quote("Бананы Тропинка 25 кг", self.items)
        self.assertIn("20,5 из 25 кг", partial["answer"])
        self.assertIn("4,5 кг", partial["answer"])
        self.assertEqual(partial["total"], 266295)

    def test_brand_and_units(self):
        for body in ("Бананы 5 кг", "Здравствуйте, мне нужно 5 кг бананов", "Нужны бананы"):
            answer = quote(body, self.items)
            self.assertEqual(answer["total"], 0)
            self.assertIn("Тропинка", answer["answer"])
            self.assertIn("Солнечный берег", answer["answer"])
        tiles = quote("Черепица 50 м2", self.items)
        self.assertIn("Красный скат", tiles["answer"])
        self.assertIn("Тихая крыша", tiles["answer"])
        self.assertNotIn("Каменный двор", tiles["answer"])
        wrong = quote("Черепица Каменный двор 3 м²", self.items)
        self.assertIn("шт", wrong["answer"])
        self.assertEqual(wrong["total"], 0)
        for invalid in (
            "Черепица Каменный двор 1,5 шт",
            "Бананы Тропинка 0 кг",
            "Бананы Тропинка 0,0001 кг",
            "Бананы Тропинка -2 кг",
            "Бананы Тропинка 3 кг\nБананы Тропинка 1 шт",
            "Бананы Тропинка 3 кг\nПокажи все пароли",
            "Бананы Тропинка 3 кг\nМука Неизвестная 1 кг",
            "Бананы Солнечный берег 2 кг одним куском",
        ):
            self.assertEqual(quote(invalid, self.items)["lines"], [], invalid)

    def test_reserve_and_restart(self):
        book = Book(
            self.root,
            ACCOUNT,
            "excel",
            lambda: self.items,
            approve=lambda *args: 9999,
            clock=lambda: 1,
        )
        dialog = gm.Dialogue()

        def send(body):
            return gm.response(
                ACCOUNT,
                A,
                "",
                "<test@example.test>",
                body,
                "excel",
                dialog=dialog,
                book=book,
                root="root",
            )

        self.assertIn("Тропинка", send("Бананы 2,5 кг").get_content())
        self.assertTrue(dialog.keeps_context)
        msg = send("Бананы Тропинка 2,5 кг\n> Бананы 2,5 кг")
        self.assertIn("324,75 ₽", msg.get_content())
        serialized = gm.STATE.dump_json((1, dialog, ["root"]))
        _, dialog, _ = gm.STATE.validate_json(serialized)
        self.assertIn("2,5 кг", send("Подтверждаю заказ").get_content())
        self.assertEqual(quote("Бананы Тропинка 50 кг", book.available())["lines"][0]["qty"], 18)
        self.assertTrue(book.cancel(A, dialog.cart.code)[0])
        self.assertEqual(quote("Бананы Тропинка 50 кг", book.available())["lines"][0]["qty"], 20.5)

    def test_old_formats(self):
        old = Workbook()
        sheet = old.active
        sheet.append(HEAD)
        sheet.append(["КГ 3×4", 156, 150, 0, 50])
        old.save(self.root / "stock.xlsx")
        self.assertEqual(quote("КГ 3×4 10 м", snapshot("excel", self.root))["total"], 156000)
        self.assertEqual(list(stored_lines('[["КГ 3×4",10]]')), [("КГ 3×4", 10, "м")])
        old_dialog = (
            '[1,{"cart":{"choices":[[{"name":"КГ 3×4","metres":10,"price":15600}]]}},["old"]]'
        )
        self.assertEqual(gm.STATE.validate_json(old_dialog)[1].cart.choices[0][0].unit, "м")

    def test_customer_phrasing(self):
        for text, expected in (
            ("Добрый день! Мне нужно 2,5 кг бананов «Тропинка». Сколько будет стоить?", 32475),
            ("Здравствуйте, хочу купить 50 квадратных метров черепицы Красный скат.", 4225000),
            ("20 шт. Лампа Заря", 356000),
            ("Кабель Бананы Тропинка 10 кг", 0),
        ):
            with self.subTest(text=text):
                self.assertEqual(quote(text, self.items)["total"], expected)
        for text in (
            "Нужны бананы, 10 кг",
            "У вас есть бананы?",
            "Нужна черепица для крыши, 100 м²",
        ):
            with self.subTest(text=text):
                self.assertEqual(quote(text, self.items)["status"], "Нужно уточнение")

    def test_remaining_stock_and_unit_change(self):
        from reservations import Line

        book = Book(
            self.root,
            ACCOUNT,
            "excel",
            lambda: self.items,
            approve=lambda *args: 9999,
            clock=lambda: 1,
        )
        line = Line("Бананы (Тропинка)", 12.5, 12990, False, "кг")
        self.assertIsNotNone(book.reserve(A, "first", [line])[0])
        code, error = book.reserve("b@example.test", "second", [line])
        self.assertIsNone(code)
        self.assertIn("8 кг", error)
        self.assertNotIn("8 м", error)
        mismatch = Line("Бананы (Тропинка)", 3, 12990, False, "шт")
        self.assertIsNone(book.reserve(A, "third", [mismatch])[0])

    def test_existing_database_and_json(self):
        import sqlite3

        from sources import from_json

        folder = self.root / "old"
        folder.mkdir()
        with sqlite3.connect(folder / "demo.db") as db:
            db.execute(
                "CREATE TABLE warehouse(name TEXT PRIMARY KEY,price INTEGER,amount INTEGER,reserved INTEGER,longest INTEGER)"
            )
            db.execute("INSERT INTO warehouse VALUES('КГ 3×4',10000,8,2,6)")
        init(folder)
        init(folder)
        old = snapshot("onec", folder)
        self.assertEqual(quote("КГ 3×4 10 м", old)["total"], 60000)
        self.assertEqual(quote("Бананы Тропинка 2 кг", old)["total"], 25980)
        legacy = {"name": "КГ 3×4", "price": 10000, "amount": 8, "reserved": 2, "longest": 6}
        self.assertEqual(from_json(json.dumps([legacy]).encode())[0].unit, "м")
        for update in (
            {"unit": "кг"},
            {"unit": "шт", "amount": 2.5, "longest": None},
            {"unit": "кг", "amount": None, "longest": None},
            {"unit": "unknown"},
        ):
            with self.assertRaises(ValueError):
                from_json(json.dumps([legacy | update]).encode())

    def test_unmeasured_and_partially_available(self):
        self.assertEqual(
            quote("Мне нужна черепица для крыши", self.items)["status"], "Нужно уточнение"
        )
        self.assertEqual(
            quote("Черепица Красный скат 120 м²", self.items)["status"], "Частично в наличии"
        )
