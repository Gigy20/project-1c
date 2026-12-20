import sqlite3
import unittest
from datetime import UTC, datetime
from email.message import Message
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from monitor import poll, recipient


class Monitor(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 12, 20, tzinfo=UTC)
        self.rows: list[dict] = [
            dict(
                hash="A",
                name="Демо",
                disabled=False,
                limit=10,
                limit_remaining=3,
                limit_reset="monthly",
            )
        ]
        self.balance = 12
        self.send = Mock()

    def get(self, path):
        if path == "credits":
            return {"data": {"total_credits": 20, "total_usage": 20 - self.balance}}
        i = int(path.split("=")[1])
        return {"data": self.rows[i : i + 1]}

    def scan(self):
        return poll(self.db, self.get, self.send, 5, self.now)

    def test_access_error_is_not_empty_list(self):
        for code in (401, 403, 429, 500):
            get = Mock(side_effect=HTTPError("hidden", code, "hidden", Message(), None))
            count, errors = poll(self.db, get, self.send, 0, self.now)
            self.assertIsNone(count)
            self.assertIn(f"HTTP {code}", errors[0])
            self.assertNotIn("hidden", errors[0])
        self.rows = []
        self.assertEqual(self.scan(), (0, []))

    def test_levels(self):
        for remaining in [3, 2, 2, 1, 1, 0, 0]:
            self.rows[0]["limit_remaining"] = remaining
            self.assertEqual(self.scan(), (1, []))
        self.assertEqual(self.send.call_count, 3)
        for call, n in zip(self.send.call_args_list, [80, 90, 100], strict=True):
            self.assertIn(f"{n}%", call.args[0])
        self.now = datetime(2027, 1, 1, tzinfo=UTC)
        self.scan()
        self.assertEqual(self.send.call_count, 4)

    def test_discovery(self):
        self.scan()
        self.rows.extend(
            [
                dict(self.rows[0], hash="B", disabled=True),
                dict(self.rows[0], hash="C", limit=None),
                dict(self.rows[0], hash="D", limit_remaining=1, name="sk-secret"),
            ]
        )
        self.assertEqual(self.scan(), (3, []))
        self.scan()
        self.assertEqual(self.send.call_count, 2)
        self.assertNotIn("sk-secret", str(self.send.call_args_list))
        self.assertIn("90%", self.send.call_args.args[0])

    def test_balance(self):
        for amount in [5, 4, 12, 5]:
            self.balance = amount
            self.scan()
        self.assertEqual(self.send.call_count, 2)

    def test_retry(self):
        self.rows[0]["limit_remaining"] = 1
        self.send.side_effect = TimeoutError
        self.assertTrue(self.scan()[1])
        self.send.side_effect = None
        self.scan()
        self.scan()
        self.assertEqual(self.send.call_count, 2)

    def test_private(self):
        tg = Mock()
        bot = {"id": 1, "username": "demo_bot"}

        def event(chat, kind, text):
            return dict(
                update_id=chat,
                message={"chat": {"type": kind, "id": chat}, "from": {"id": chat}, "text": text},
            )

        tg.side_effect = [
            bot,
            [
                event(1, "group", "/start code"),
                event(2, "private", "/start wrong"),
                event(3, "private", "/start code"),
            ],
            {},
            bot,
        ]
        with patch("monitor.secrets.token_urlsafe", return_value="code"), patch("builtins.print"):
            self.assertEqual(recipient(self.db, tg), 3)
            self.assertEqual(recipient(self.db, tg), 3)
        self.assertEqual(tg.call_args_list[2].kwargs["chat_id"], 3)
