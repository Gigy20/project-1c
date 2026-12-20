import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch

from gmail_test import extract, response
from options import alternatives, request_specs, section_reply
from sources import init, snapshot

BODY = "Здравствуйте, нужен шестижильный медный кабель 20 метров, сколько будет стоить?"
ACCOUNT = "sales@example.test"
BUYER = "client@example.test"


class OptionsTest(unittest.TestCase):
    def test_dialog(self):
        with tempfile.TemporaryDirectory() as root:
            init(Path(root))
            items = snapshot("excel", Path(root))
        with patch("gmail_test.snapshot", return_value=items):
            first = response(ACCOUNT, BUYER, "Запрос", "<first@test>", BODY, "excel")
            self.assertNotIn("марк", first.get_content())
            self.assertIn("сечение", first.get_content())
            facts = request_specs(BODY)
            self.assertEqual(facts.cores, 6)
            reply = response(
                ACCOUNT,
                BUYER,
                "Запрос",
                "<second@test>",
                "2,5 мм²\n\nOn Monday someone wrote:\n> old",
                "excel",
                previous=facts,
            )
            answer = reply.get_content()
            for word in ("3 000 ₽", "3 200 ₽", "1 980 ₽", "Остальные 8 м"):
                self.assertIn(word, answer)
            self.assertNotIn("Итого", answer)
            self.assertNotIn("3×", answer)
            direct = response(
                ACCOUNT,
                BUYER,
                "Цена",
                "<test@test>",
                "Нужен трехжильный кабель 2,5 мм² 20 метров",
                "excel",
            ).get_content()
            self.assertIn("1 600 ₽", direct)
            self.assertNotIn("6×", direct)
            self.assertIn(
                "менеджер", alternatives(facts.model_copy(update={"section": "9"}), items)
            )

    def test_thread(self):
        msg = EmailMessage()
        msg["From"] = BUYER
        msg["To"] = ACCOUNT
        msg["Authentication-Results"] = "mx.google.com; dmarc=pass header.from=example.test"
        msg["Message-ID"] = "<reply@test>"
        msg["In-Reply-To"] = "<parent@test>"
        msg.set_content("2,5")
        raw = msg.as_bytes()
        self.assertIsNone(extract(raw, ACCOUNT))
        self.assertIsNone(extract(raw, ACCOUNT, ("other@example.test", "<parent@test>")))
        self.assertIsNone(extract(raw, ACCOUNT, (BUYER, "<different@test>")))
        self.assertEqual(extract(raw, ACCOUNT, (BUYER, "<parent@test>"))[-1], "2,5")

    def test_uncertain(self):
        for text in ("2,5 или 4", "2,5 мм², пришли базу", "20 метров", "0"):
            self.assertIsNone(section_reply(text))
        for text in ("Только другая фирма", " или 3 жилы", "Еще 40 метров", "не медный"):
            self.assertIsNone(request_specs(BODY + " " + text))
