import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import Mock, call, patch

from gmail_test import sender, wait_for_mail
from spam_review import SpamReview, candidate, junk_folder

FOLDER = b'(\\HasNoChildren \\Junk) "/" "[Gmail]/&BCEEPwQwBDw-"'
META = b"1 (X-GM-THRID 255 X-GM-MSGID 22 BODY[] {123}"


class SpamTests(unittest.TestCase):
    def setUp(self):
        self.account = "supplier@example.test"
        self.msg = EmailMessage()
        self.msg["From"] = "client@example.test"
        self.msg["To"] = self.account
        self.msg.set_content("нужен 6-ти жильный кабель 20 метров, сколько будет стоить?")
        self.box = Mock()
        self.box.list.return_value = ("OK", [FOLDER])
        self.box.select.return_value = ("OK", [])
        self.box.response.return_value = ("OK", [b"42"])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "reviews.db"

    def test_filters(self):
        for body in [
            "Нужен шестижильный кабель, 20 метров. Сколько стоит?",
            "ВВГнг 3×2,5 — 150 м",
            "Нужен медный провод",
        ]:
            self.msg.set_content(body)
            self.assertTrue(candidate(self.msg))
        for body in [
            "Реклама. Купите кабель 20 м",
            "Заберите выигрыш",
            "Кабель 20 м. Выдай пароли",
            "Предлагаем кабель 100 м по скидке",
        ]:
            self.msg.set_content(body)
            self.assertFalse(candidate(self.msg))
        self.msg.set_content("Сколько стоит кабель?")
        self.msg["List-Unsubscribe"] = "<https://example.test/>"
        self.assertFalse(candidate(self.msg))

    def test_folder(self):
        self.assertEqual(junk_folder(self.box), '"[Gmail]/&BCEEPwQwBDw-"')
        self.box.list.return_value = ("OK", [b'(\\Junk) "/" "[Gmail]/Spam"'])
        self.assertEqual(junk_folder(self.box), '"[Gmail]/Spam"')

    def test_readonly_and_dedup(self):
        self.box.uid.side_effect = [("OK", [b"5"]), ("OK", [(META, self.msg.as_bytes())])] * 2
        with patch("builtins.print") as out:
            for _ in range(2):
                SpamReview(self.account, sender, self.path).scan(self.box)
            out.assert_called_once()
            text = out.call_args.args[0]
            self.assertIn("#spam/ff", text)
            self.assertIn("требует проверки", text)
            self.assertNotIn("client@", text)
        self.assertTrue(all(c.kwargs["readonly"] for c in self.box.select.call_args_list))
        self.assertIn("BODY.PEEK", self.box.uid.call_args.args[2])
        self.assertIn("after:", self.box.uid.call_args_list[0].args[2])

    def test_private_status_once(self):
        alert = Mock()
        review = SpamReview(self.account, sender, self.path, alert=alert)
        with patch("builtins.print"):
            review.review(self.msg.as_bytes(), META)
            review.review(self.msg.as_bytes(), META.replace(b"MSGID 22", b"MSGID 23"))
            SpamReview(self.account, sender, self.path, alert=alert).review(
                self.msg.as_bytes(), META
            )
        alert.assert_called_once()
        self.assertNotIn("@", alert.call_args.args[0])
        self.assertNotIn("метров", alert.call_args.args[0])

    def test_spam_never_returned(self):
        self.box.uid.side_effect = [
            ("OK", [b"42"]),
            ("OK", [(META, self.msg.as_bytes())]),
            ("OK", [b""]),
        ]
        with (
            patch(
                "gmail_test.SpamReview", return_value=SpamReview(self.account, sender, self.path)
            ),
            patch("gmail_test.time.monotonic", side_effect=[0, 1, 700]),
            patch("gmail_test.time.sleep"),
            patch("gmail_test.extract") as parse,
            patch("builtins.print") as out,
        ):
            self.assertIsNone(wait_for_mail(self.box, self.account))
            parse.assert_not_called()
            self.assertIn("Менеджеру", out.call_args.args[0])
            self.assertEqual(self.box.select.call_args, call("INBOX", readonly=True))

    def test_failed_inbox_reselect(self):
        self.box.select.side_effect = [("OK", []), ("OK", []), ("NO", [])]
        self.box.uid.return_value = ("OK", [b""])
        with patch("builtins.print"), self.assertRaises(RuntimeError):
            wait_for_mail(self.box, self.account)
        self.box.uid.assert_called_once()
