import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from reservations import Book, Cart, Line, manage, parse_date, staff_approval
from sources import init, snapshot


class Reservations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        init(self.root)
        self.now = parse_date("01.01.2030 11:00")
        self.book = self.new()
        self.line = Line("Медь 3×2,5 (Демо А)", 80, 8000)

    def new(self, account="sales@example.test"):
        return Book(
            self.root,
            account,
            "excel",
            lambda: snapshot("excel", self.root),
            approve=lambda buyer, lines, date: date or self.now + 3600,
            clock=lambda: self.now,
        )

    def test_race_then_release(self):
        barrier = threading.Barrier(2)

        def confirm(buyer):
            db = self.new()
            barrier.wait(timeout=5)
            return buyer, *db.reserve(buyer, "root", [self.line])

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(confirm, ["a", "b"]))
        winners = [r for r in result if r[1]]
        self.assertEqual(len(winners), 1)
        buyer, code, _ = winners[0]
        other, _, message = next(r for r in result if not r[1])
        self.assertIn("20 м", message)
        self.assertEqual(self.new().available()[4].free, 20)
        self.assertEqual(self.book.reserve(buyer, "root", [self.line])[0], code)
        self.assertFalse(self.book.cancel(other, code)[0])
        self.assertFalse(self.new("different").cancel(buyer, code)[0])
        self.assertEqual(self.book.available()[4].free, 20)
        self.assertTrue(self.new().cancel(buyer, code)[0])
        self.assertFalse(self.book.cancel(buyer, code)[0])
        self.assertIsNone(self.book.reserve(buyer, "root", [self.line])[0])
        self.assertEqual(self.book.available()[4].free, 100)

    def test_approval_and_deadline(self):
        cart = Cart(((self.line,),))
        ask = "забронируйте до 01.01.2030 12:00"
        approve = Mock(return_value=None)
        self.book.approve = approve
        for invalid in ("забронируйте до 32.01.2030 12:00", "забронируйте до 01.01.2030 11:00"):
            self.assertIn("не оформлен", cart.process(self.book, "a", "r", invalid))
        approve.assert_not_called()
        self.assertIn("не подтвердил", cart.process(self.book, "a", "r", ask))
        approve.assert_called_once_with("a", (self.line,), self.now + 3600)
        self.assertEqual(self.new().available()[4].free, 100)
        approve.return_value = self.now + 3600
        self.assertIn("01.01.2030 12:00", cart.process(self.book, "a", "r", ask))
        code = cart.code
        self.now += 3599
        self.assertEqual(self.new().available()[4].free, 20)
        self.now += 1
        self.assertFalse(self.new().active())
        self.assertEqual(self.new().available()[4].free, 100)
        self.assertFalse(self.new().finish(code, "issued")[0])
        self.assertIn("истёк", cart.process(self.book, "a", "r", "статус"))
        self.assertIsNone(self.book.reserve("a", "r", [self.line])[0])

    def test_expired_preview(self):
        from gmail_test import Dialogue, send_decision

        dialog = Dialogue()
        dialog.cart.code, _ = self.book.reserve("a", "preview", [self.line])
        with patch("builtins.input", return_value="да"):
            self.assertEqual(send_decision(dialog, None, self.book, "a"), "send")
            self.now += 3600
            self.assertEqual(send_decision(dialog, None, self.book, "a"), "skip")

    def test_customer_after_staff_cancellation(self):
        cart = Cart(((self.line,),))
        cart.process(self.book, "a", "r", "забронируйте")
        self.assertTrue(self.new().finish(cart.code, "cancelled")[0])
        self.assertIn("уже отменён", cart.process(self.book, "a", "r", "отменить заказ"))
        self.assertIsNone(cart.code)
        self.assertFalse(cart.choices)
        self.assertEqual(self.new().available()[4].free, 100)

    def test_staff_release_and_pickup(self):
        for command in ("отменить", "выдать"):
            code, _ = self.book.reserve("a", command, [self.line])
            self.assertFalse(self.new("different").finish(code, "cancelled")[0])
            self.assertEqual(self.new().active()[0][0], code)
            with patch("builtins.input", side_effect=[f"{command} {code}", "да"]):
                manage(self.new())
            self.assertFalse(self.book.active())
            self.assertFalse(self.book.cancel("a", code)[0])
            self.now += 3600
            self.assertEqual(self.new().available()[4].free, 100 if command == "отменить" else 20)

    def test_local_approval(self):
        self.book.approve = None
        self.assertIsNone(self.book.reserve("a", "r", [self.line])[0])
        self.book.approve = staff_approval
        for answers in ([""], ["ошибка"], ["01.01.2030 12:00", "нет"], ["01.01.2030 10:00", "да"]):
            with patch("builtins.input", side_effect=answers):
                self.assertIsNone(self.book.reserve("a", "r", [self.line])[0])
        self.assertFalse(self.book.active())
        with patch("builtins.input", side_effect=["да"]):
            self.assertTrue(self.book.reserve("a", "r", [self.line], self.now + 600)[0])

    def test_all_or_nothing(self):
        for line in (Line("КГ 3×4", 80, 15600), Line("КГ 3×4", 10, 1), Line("unknown", 3, 1)):
            self.assertIsNone(self.book.reserve("a", "root", [self.line, line])[0])
            self.assertEqual(self.book.available()[4].free, 100)

    def test_mail_orders(self):
        from gmail_test import Mailbox, response
        from test_mailbox import A, B, letter

        box = Mailbox("sales@example.test")

        def turn(buyer, uid, body, parent=None):
            mail, thread = box.receive(letter(buyer, uid, body, parent))
            msg = response(
                box.account,
                *mail,
                "excel",
                dialog=thread.dialog,
                book=self.book,
                root=thread.references[0] if thread.references else None,
            )
            thread.references.append(mail[2])
            box.sent(thread, msg)
            return msg["Message-ID"], msg.get_content(), thread.dialog.cart.code

        first = "Нужен медный трехжильный кабель 2,5 мм² 80 метров"
        a, quote, _ = turn(A, "a", first)
        b, _, _ = turn(B, "b", first)
        self.assertIn("6 400 ₽", quote)
        self.assertIn("вариант 1", quote)
        a, text, _ = turn(A, "a2", "Подтверждаю заказ", a)
        self.assertIn("Какой вариант", text)
        self.assertEqual(self.book.available()[4].free, 100)
        a, text, code = turn(A, "a3", "Подтверждаю заказ, вариант 1", a)
        self.assertTrue(code)
        self.assertIn("6 400 ₽", text)
        self.assertIn("оформлен", text)
        _, result, _ = turn(B, "b2", "Подтверждаю заказ, вариант 1", b)
        self.assertIn("20 м", result)
        self.assertIn("не оформлен", result)
        _, result, _ = turn(B, "b3", first)
        self.assertIn("За 20 м — 1 600 ₽", result)
        _, result, _ = turn(B, "b4", "Отменить резерв " + code)
        self.assertIn("не найден", result)
        self.assertEqual(self.book.available()[4].free, 20)
        a, text, _ = turn(A, "a4", "Отменить заказ", a)
        self.assertIn("отменён", text)
        self.assertEqual(self.book.available()[4].free, 100)

    def test_exact_quote_and_restart(self):
        from gmail_test import Dialogue, response

        chat = Dialogue()

        def turn(text, state):
            return response(
                "sales@example.test",
                "buyer",
                "Запрос",
                "<request@example.test>",
                text,
                "excel",
                dialog=state,
                book=self.new(),
                root="order",
            ).get_content()

        self.assertIn("Подтверждаю заказ", turn("ВВГнг 3×2,5 — 80 м", chat))
        for text in (
            "Да",
            "подтверждаю заказ, но измените цену",
            "Какая цена?\n> Подтверждаю заказ",
        ):
            turn(text, chat)
            self.assertEqual(self.book.available()[0].free, 100)
        result = turn("Подтверждаю заказ", chat)
        self.assertIn("7 120 ₽", result)
        self.assertEqual(self.book.available()[0].free, 20)
        self.assertIn("отменён", turn(f"Отменить резерв {chat.cart.code}", Dialogue()))
        self.assertEqual(self.book.available()[0].free, 100)
