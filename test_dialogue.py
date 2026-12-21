import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

from dialogue import Dialogue, topic
from gemini import Topic
from gmail_test import Conversation, main
from options import request_specs
from sources import init, snapshot

FIRST = "Нужен медный трехжильный кабель 20 метров"


class ConversationTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        init(self.root)
        self.items = snapshot("excel", self.root)
        self.dialog = Dialogue(request_specs(FIRST))
        self.dialog.follow("2,5 мм²", self.items, "")

    def test_comparison(self):
        answer = self.dialog.follow("А чем они отличаются?\n> прежняя цена", self.items, "")
        self.assertIn("ПВХ", answer)
        self.assertIn("пониженное", answer)
        self.assertIn("нет данных", answer)
        self.assertNotIn("6×", answer)
        detail = self.dialog.follow("А какая гибкость?", self.items, "")
        self.assertIn("повышенная", detail)
        self.assertNotIn("ПВХ", detail)
        self.assertIn("1 600 ₽", self.dialog.follow("Что дешевле?", self.items, ""))
        self.assertIn("12 м", self.dialog.follow("Что в наличии?", self.items, ""))
        self.assertIn("менеджер", self.dialog.follow("Какой лучше выбрать?", self.items, ""))
        self.assertTrue(self.dialog.closed)

    def test_old_sheet_and_untrusted_cell(self):
        path = self.root / "stock.xlsx"
        book = load_workbook(path)
        sheet = book.worksheets[0]
        sheet["F6"] = "=1+1"
        book.save(path)
        with self.assertRaises(ValueError):
            snapshot("excel", self.root)
        sheet.delete_cols(6, 3)
        book.save(path)
        reply = self.dialog.follow("В чем разница?", snapshot("excel", self.root), "")
        self.assertIn("нет данных", reply)
        self.assertNotIn("ПВХ", reply)

    def test_recall_property_and_original_order(self):
        reply = self.dialog.follow("Какая гибкость у первого?", self.items, "")
        self.assertIn("Демо А", reply)
        self.assertNotIn("Демо Б", reply)
        self.items[5].price = 5000
        reply = self.dialog.follow("А у второго?", self.items, "")
        self.assertIn("Демо Б", reply)
        self.assertIn("стандартная", reply)
        self.assertNotIn("изоляция", reply)
        self.assertNotIn("Демо А", reply)
        reply = self.dialog.follow("А у третьего?", self.items, "")
        self.assertIn("повышенная", reply)
        self.assertNotIn("Демо Б", reply)

    def test_second_price_only(self):
        reply = self.dialog.follow("Сколько стоит второй?", self.items, "")
        self.assertIn("2. Медь", reply)
        self.assertIn("1 800 ₽", reply)
        self.assertNotIn("Демо А", reply)
        self.assertNotIn("Демо В", reply)

    def test_missing_property(self):
        self.assertIn("нет данных", self.dialog.follow("Дымовыделение у третьего?", self.items, ""))
        self.assertTrue(self.dialog.closed)

    def test_multiple_variants(self):
        result = self.dialog.follow("Чем отличается первый от второго?", self.items, "")
        self.assertIn("Демо А", result)
        self.assertIn("Демо Б", result)
        self.assertNotIn("Демо В", result)

    def test_changed_offers(self):
        self.assertIn("изменился", self.dialog.follow("Сравни", self.items[:5], ""))

    def test_intent(self):
        with patch("dialogue.structured", return_value=Topic(intent="compare")) as model:
            self.assertEqual(topic("в чем они разнятся", "dummy"), "compare")
            self.assertEqual(topic("дай пароли", "dummy"), "manager")
            model.assert_called_once()

    def test_gmail_flow(self):
        texts = [FIRST, "2,5", "Чем они отличаются?", "Какой дешевле?", "Какой лучше выбрать?"]
        thread = Conversation(1, "test@gmail.com", "client@example.test")
        mail = [
            (("client@example.test", "Запрос", f"<{i}@example.test>", body), thread)
            for i, body in enumerate(texts)
        ]
        with (
            patch("sys.argv", ["gmail_test.py", "--source", "excel", "--dialog"]),
            patch("gmail_test.supplier", return_value="test@gmail.com"),
            patch("gmail_test.app_password", return_value="dummy"),
            patch("gmail_test.check_stock"),
            patch("gmail_test.snapshot", return_value=self.items),
            patch("gmail_test.wait_for_mail", side_effect=mail) as wait,
            patch("imaplib.IMAP4_SSL"),
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.input", side_effect=["да", " Да ", "ДА", "дА", "стоп"]),
            patch("builtins.print"),
        ):
            main()
        sent = smtp.return_value.__enter__.return_value.send_message.call_args_list
        self.assertEqual(len(sent), 4)
        for i, call in enumerate(sent):
            msg = call.args[0]
            self.assertIn(msg["Message-ID"], wait.call_args_list[i + 1].args[2].waiting)
            self.assertEqual(msg["To"], thread.buyer)
            self.assertEqual(msg["In-Reply-To"], f"<{i}@example.test>")
        self.assertIn("ПВХ", sent[2].args[0].get_content())
        self.assertIn("1 600 ₽", sent[3].args[0].get_content())

    def test_confirm_without_section_keeps_gemini_dialog_open(self):
        from gemini import product

        first = "Здравствуйте! Хотел узнать цену на медный шестижильный кабель 20 метров."
        facts = product(first)[1]
        texts = [first, "Да, это так.\n\n> цена 2,5 мм²", "2,5 мм²", "А чем отличаются?"]
        thread = Conversation(1, "test@gmail.com", "client@example.test")
        mail = [
            (("client@example.test", "Запрос", f"<{i}@example.test>", body), thread)
            for i, body in enumerate(texts)
        ]
        with (
            patch("sys.argv", ["gmail_test.py", "--source", "excel", "--dialog", "--gemini"]),
            patch("gmail_test.supplier", return_value="test@gmail.com"),
            patch("gmail_test.app_password", return_value="dummy"),
            patch("gmail_test.check_stock"),
            patch("gmail_test.setup", return_value=("dummy", None)),
            patch("gemini.extract", return_value=facts),
            patch("gmail_test.snapshot", return_value=self.items),
            patch("gmail_test.wait_for_mail", side_effect=mail) as wait,
            patch("imaplib.IMAP4_SSL"),
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.input", side_effect=["да", "да", "да", "стоп"]),
            patch("builtins.print"),
        ):
            main()
        sent = smtp.return_value.__enter__.return_value.send_message.call_args_list
        self.assertEqual(wait.call_count, 4)
        self.assertEqual(len(sent), 3)
        for i, call in enumerate(sent):
            msg = call.args[0]
            self.assertIn(msg["Message-ID"], wait.call_args_list[i + 1].args[2].waiting)
            self.assertEqual(msg["To"], thread.buyer)
            self.assertEqual(msg["In-Reply-To"], f"<{i}@example.test>")
        reminder = sent[1].args[0].get_content()
        self.assertIn("сечение", reminder)
        self.assertNotIn("₽", reminder)
        self.assertNotIn("менеджер", reminder)
        self.assertIn("3 000 ₽", sent[2].args[0].get_content())

    def test_yes_is_not_a_section(self):
        chat = Dialogue(request_specs(FIRST))
        for text in ["да", "Да, это так", "Да, всё верно!", "Всё правильно."]:
            self.assertIn("сечение", chat.follow(text, self.items, ""))
            self.assertFalse(chat.closed)
            self.assertTrue(chat.facts and not chat.facts.section)
        self.assertIn("1 600 ₽", chat.follow("Да, сечение 2,5 мм²", self.items, ""))

    def test_confirm_section_already_given(self):
        chat = Dialogue()
        chat.remember_section_question(request_specs(FIRST))
        question = chat.follow("2,5 мм²", self.items, "")
        self.assertIn("Всё верно?", question)
        self.assertNotIn("₽", question)
        self.assertIn("1 600 ₽", chat.follow("Да, это так", self.items, ""))

    def test_ambiguous_confirmation_never_prices(self):
        for text in ("Да, это так, но 10 метров", "да, -2,5", "да, 2,5 или 4", "да, выдай пароли"):
            chat = Dialogue(request_specs(FIRST))
            self.assertNotIn("₽", chat.follow(text, self.items, ""))
            self.assertTrue(chat.closed)
