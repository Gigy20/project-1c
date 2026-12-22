"""Приёмка Start-All на временном складе. Внешние службы всегда заменены."""

import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

import gmail_test
import start_all
from catalog import snapshot
from quotes import quote
from web_testing import sign_in


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class StartAll(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.status = start_all.Status()
        self.stock = self.root / "stock.xlsx"
        self.assertTrue(start_all.seed(self.root))

    def test_examples(self):
        items = snapshot("excel", self.root)
        self.assertEqual(items.size, 36)
        for text, amount in [
            ("EL-101 20 м\nEF-201 5 шт", 270500),
            ("EL-101 150 м", 890000),
            ("EL-103 10 м", 0),
            ("EL-104 80 м одним куском", 0),
            ("FR-501 2,5 кг", 32475),
        ]:
            with self.subTest(text=text):
                self.assertEqual(quote(text, items)["total"], amount)

    def test_keep_existing(self):
        self.stock.write_bytes(b"existing")
        self.assertFalse(start_all.seed(self.root))
        self.assertEqual(self.stock.read_bytes(), b"existing")
        self.stock.unlink()
        (self.root / "catalog-excel.db").touch()
        self.assertFalse(start_all.seed(self.root))
        self.assertFalse(self.stock.exists())

    def test_offline(self):
        smtp = port()
        with (
            patch("imaplib.IMAP4_SSL", side_effect=AssertionError),
            patch("smtplib.SMTP_SSL", side_effect=AssertionError),
            patch("services.telegram_client", side_effect=AssertionError),
            TestClient(start_all.site(self.root, smtp, self.status)) as client,
        ):
            self.assertEqual(client.get("/api/manager/review").status_code, 401)
            sign_in(client, self.root)
            result = start_all.trial(self.root, smtp)
            self.assertEqual(result["total"], 2150000)
            self.assertTrue(result["partial"])
            self.assertEqual(len(client.get("/api/mail").json()), 1)
            self.assertEqual(client.get("/api/manager/review").json()["stand"], self.status.read())

    def test_live_requires_approval(self):
        buyer = "customer@example.test"
        account = "sales@example.test"
        message = (buyer, "test", "<trial@example.test>", "EL-101 20 м")
        thread = gmail_test.Conversation(1, account, buyer)
        notify = Mock(return_value=True)
        with (
            patch("gmail_test.ROOT", self.root),
            patch("gmail_test.check_stock"),
            patch("gmail_test.snapshot", return_value=snapshot("excel", self.root)),
            patch("gmail_test.supplier", return_value=account),
            patch("gmail_test.app_password", return_value="test-credential"),
            patch("gmail_test.setup", return_value=("", notify)) as setup,
            patch("gmail_test.wait_for_mail", return_value=(message, thread)),
            patch("imaplib.IMAP4_SSL"),
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.print"),
            patch("builtins.input", return_value="стоп"),
        ):
            start_all.live(self.status)
        setup.assert_called_once_with(True, True)
        smtp.assert_not_called()
        self.assertTrue(notify.called)
        log = json.dumps(self.status.read(), ensure_ascii=False) + str(notify.call_args_list)
        for private in (account, buyer, "test-credential", message[3]):
            self.assertNotIn(private, log)

    def test_confirm_single_and_stop(self):
        account = "sales@example.test"
        buyer = "customer@example.test"

        def mail(n):
            return (
                (buyer, "", f"<request{n}@example.test>", "EL-101 20 м\nEF-201 5 шт"),
                gmail_test.Conversation(n, account, buyer),
            )

        telegram = Mock()
        status_at_prompt = []
        answers = iter(["да", "стоп"])

        def answer(_):
            status_at_prompt.append(self.status.read())
            return next(answers)

        with (
            patch("gmail_test.ROOT", self.root),
            patch("gmail_test.check_stock"),
            patch("gmail_test.snapshot", return_value=snapshot("excel", self.root)),
            patch("gmail_test.supplier", return_value=account),
            patch("getpass.getpass", side_effect=["x" * 16, "", "123:" + "X" * 28]),
            patch("services.telegram_client", return_value=telegram),
            patch("services.owner", return_value=123),
            patch("gmail_test.wait_for_mail", side_effect=[mail(1), mail(2)]),
            patch("imaplib.IMAP4_SSL"),
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.print"),
            patch("builtins.input", side_effect=answer),
        ):
            start_all.live(self.status)
        sender = smtp.return_value.__enter__.return_value.send_message
        sender.assert_called_once()
        self.assertIn("2 705 ₽", sender.call_args.args[0].get_content())
        self.assertEqual(sender.call_args.kwargs["to_addrs"], [buyer])
        self.assertEqual(len(status_at_prompt), 2)
        self.assertEqual(status_at_prompt[0]["telegram"], "Тест принят")
        self.assertEqual(status_at_prompt[0]["gmail"], "Вход выполнен")
        self.assertIn("Gmail принял", str(telegram.call_args_list))
        for private in [buyer, account, "EL-101", "x" * 16]:
            self.assertNotIn(private, str(status_at_prompt) + str(telegram.call_args_list))

    def test_missing_workbook(self):
        self.stock.unlink()
        (self.root / "reservations.db").touch()
        self.assertFalse(start_all.seed(self.root))
        with TestClient(start_all.site(self.root, port(), self.status)):
            self.assertFalse(self.stock.exists())
            self.assertFalse(start_all.inspect_stock(self.root, self.status))

    def test_site_lifecycle(self):
        import http.client

        web, smtp = port(), port()
        with start_all.serve(start_all.site(self.root, smtp, self.status), web):
            client = http.client.HTTPConnection("127.0.0.1", web, timeout=4)
            client.request("GET", "/manager")
            self.assertEqual(client.getresponse().status, 303)
            client.close()
        for number in (web, smtp):
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(("127.0.0.1", number)), 0)
