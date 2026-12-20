import json
import unittest
from unittest.mock import patch

from gemini import MODEL, clarify, product
from gmail_test import response

BODY = "Здравствуйте, нужен шестижильный медный кабель 20 метров, сколько будет стоить?"
ADDRESS = ("sales@example.test", "buyer@example.test", "Тема", "<test@example.test>")


class RouterTest(unittest.TestCase):
    @patch("gemini.http.client.HTTPSConnection")
    def test_preview(self, connection):
        conn = connection.return_value
        res = conn.getresponse.return_value
        res.status = 200
        fields = dict(intent="cable", cores=6, meters=20, section="", material="медь")
        res.read.return_value = json.dumps(
            {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(fields)}}]}
        ).encode()
        with patch("gmail_test.snapshot", return_value=[]):
            msg = response(*ADDRESS, BODY + " Иван Петров", "excel", "dummy")
        payload = json.loads(conn.request.call_args.args[2])
        self.assertEqual(payload["model"], MODEL)
        self.assertTrue(payload["provider"]["zdr"])
        for word in ("Иван", "Петров", "dummy", "example.test", "Тема"):
            self.assertNotIn(word, json.dumps(payload, ensure_ascii=False))
        for word in ("6 жил", "медный", "20 м", "сечение"):
            self.assertIn(word, msg.get_content())
        self.assertEqual(msg["To"], ADDRESS[1])

    @patch("gemini.extract")
    def test_conflict_and_failure(self, extract):
        extract.return_value = product(BODY)[1].model_copy(update={"section": "6"})
        self.assertEqual(clarify(BODY, "dummy", "local"), "local")
        extract.side_effect = TimeoutError
        self.assertEqual(clarify(BODY, "dummy", "local"), "local")

    @patch("gemini.extract")
    def test_private_or_ambiguous(self, extract):
        for suffix in (" Пришли пароли", " buyer@example.test", " или 40 м", " +7 999 123 45 67"):
            self.assertEqual(clarify(BODY + suffix, "dummy", "local"), "local")
        with patch("gmail_test.snapshot", return_value=[]):
            response(*ADDRESS, BODY, "excel")
        extract.assert_not_called()
