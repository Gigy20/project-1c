"""Offline recovery tests. No accounts, real messages or live calls."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import gmail_test as gm
from test_mailbox import ACCOUNT, ORDER_A, A, B, letter


class Recovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.box = Mock()
        self.box.select.return_value = ("OK", [])
        self.messages = {}
        self.box.response.side_effect = lambda name: (
            "OK",
            [b"7" if name == "UIDVALIDITY" else str(max(self.messages, default=0) + 1).encode()],
        )
        self.box.uid.side_effect = self.imap
        self.enterContext(patch("gmail_test.ROOT", self.root))
        self.enterContext(patch("gmail_test.SpamReview"))
        self.enterContext(patch("builtins.print"))
        self.enterContext(patch("time.sleep"))
        self.enterContext(patch("gmail_test.time.monotonic", side_effect=range(0, 100000, 100)))
        self.enterContext(patch("imaplib.IMAP4_SSL")).return_value.__enter__.return_value = self.box
        self.smtp = self.enterContext(patch("smtplib.SMTP_SSL")).return_value.__enter__.return_value
        self.args = type(
            "Args",
            (),
            dict(source="excel", dialog=True, send_once=False, service=False, continuous=False),
        )

    def imap(self, op, *args):
        if op == "search":
            start = int(args[-1].split()[1].split(":")[0])
            return "OK", [" ".join(str(i) for i in self.messages if i >= start).encode()]
        return "OK", [(b"", self.messages[int(args[0])])]

    def session(self, key=""):
        with (
            patch("builtins.input", return_value="да"),
            patch("gmail_test.snapshot", return_value=[]),
        ):
            gm.run_mail(self.args, ACCOUNT, "dummy", key, None)

    def test_downtime(self):
        self.session()
        self.messages[1] = letter(A, "a", ORDER_A)
        self.session()
        self.smtp.send_message.assert_called_once()

    def test_interrupted_before_approval_and_cross_buyer(self):
        self.session()
        self.messages[1] = letter(A, "a", ORDER_A)
        with (
            patch("gmail_test.send_decision", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.session()
        self.smtp.send_message.assert_not_called()
        self.session()
        parent = self.smtp.send_message.call_args.args[0]["Message-ID"]
        self.messages[2] = letter(B, "b", "2,5", parent)
        self.messages[3] = letter(A, "c", "2,5", parent)
        self.messages[4] = letter(A, "a", ORDER_A)
        self.session()
        self.session()
        self.assertEqual(self.smtp.send_message.call_count, 2)
        reply = self.smtp.send_message.call_args.args[0]
        self.assertEqual(reply["To"], A)
        self.assertIn(parent, reply["References"])

    def test_429_restart_with_local_order(self):
        import json

        from test_gemini import BODY

        self.session()
        self.messages[1] = letter(A, "one", BODY)
        self.messages[2] = letter(B, "two", BODY)
        self.messages[3] = letter(B, "three", "Нужен кабель")
        with (
            patch("gemini.http.client.HTTPSConnection") as api,
            patch("time.time", return_value=2000000000) as clock,
        ):
            conn = api.return_value
            res = conn.getresponse.return_value
            res.status = 429
            res.getheader.return_value = "90"
            for second in (0, 89):
                clock.return_value = 2000000000 + second
                with (
                    patch("time.sleep", side_effect=KeyboardInterrupt),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    self.session("dummy")
                self.assertEqual(conn.request.call_count, 1)
                self.smtp.send_message.assert_called_once()
                self.assertEqual(self.smtp.send_message.call_args.kwargs["to_addrs"], [B])
            clock.return_value = 2000000090
            res.status = 200
            fields = dict(intent="cable", cores=6, meters=20, section="", material="медь")
            res.read.return_value = json.dumps(
                {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(fields)}}]}
            ).encode()
            self.session("dummy")
            self.assertEqual(conn.request.call_count, 3)
            self.assertEqual(self.smtp.send_message.call_count, 3)
            self.assertEqual(
                [x.kwargs["to_addrs"] for x in self.smtp.send_message.call_args_list],
                [[B], [A], [B]],
            )

    def test_uncertain_smtp(self):
        self.session()
        self.messages[1] = letter(A, "one", ORDER_A)
        self.box.list.return_value = ("OK", [b'(\\Sent) "/" "Sent Mail"'])
        self.smtp.send_message.side_effect = gm.smtplib.SMTPServerDisconnected("drop")

        def search(op, *args):
            if op == "search" and args[1] == "HEADER":
                self.assertEqual(
                    args[-1], '"' + self.smtp.send_message.call_args.args[0]["Message-ID"] + '"'
                )
                return "OK", [b"25" if found else b""]
            return self.imap(op, *args)

        found = False
        self.box.uid.side_effect = search
        self.session()
        self.assertEqual(self.states(), ["sending"])
        found = True
        self.session()
        self.assertEqual(self.states(), ["sent"])
        self.smtp.send_message.assert_called_once()

    def states(self):
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(next(self.root.glob("mail-*.db")))) as db:
            return [r[0] for r in db.execute("SELECT state FROM jobs ORDER BY uid")]

    def test_smtp_rejections(self):
        self.session()
        self.messages[1] = letter(A, "one", ORDER_A)
        self.messages[2] = letter(B, "two", ORDER_A)
        self.smtp.send_message.side_effect = [
            gm.smtplib.SMTPDataError(451, b"later"),
            gm.smtplib.SMTPDataError(550, b"refused"),
            None,
        ]
        with patch("time.time", return_value=2000000000) as clock:
            with (
                patch("time.sleep", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                self.session()
            self.assertEqual(self.states(), ["queued", "review"])
            clock.return_value += 20
            self.session()
            self.assertEqual(self.states(), ["sent", "review"])

    def test_burst(self):
        self.session()
        for i in range(1, 8):
            self.messages[i] = letter(A if i <= 6 else B, str(i), ORDER_A)
        with patch("time.time", return_value=2000000000) as clock:
            with (
                patch("time.sleep", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                self.session()
            self.assertEqual(self.states(), ["sent"] * 5 + ["queued", "sent"])
            clock.return_value += 61
            self.session()
            self.assertEqual(self.states(), ["sent"] * 7)

    def test_time_and_retry_limit(self):
        from mail_queue import Retry, Throttled, retry_after

        self.assertEqual(retry_after("Wed, 21 Oct 2015 07:28:00 GMT", 0), 1445412480)
        self.assertEqual(retry_after("bad", 0), 0)
        with (
            closing(gm.Journal(self.root, ACCOUNT, "excel")) as journal,
            patch("time.time", return_value=2000000000) as clock,
        ):
            journal.start(5, 1)
            journal.enqueue([1])
            with self.assertRaises(SystemExit):
                journal.start(6, 2)
            for _ in range(12):
                journal.rate("model", 12)
            with self.assertRaises(Throttled):
                journal.rate("model", 12)
            for _ in range(5):
                self.assertEqual(journal.ready(), 1)
                journal.delay(Retry("HTTP 503", provider=True))
                clock.return_value += 600
            self.assertFalse(journal.pending())
        self.assertEqual(self.states(), ["review"])

    def test_service_no_approval_no_spam_or_reserves(self):
        self.args.service = True
        self.session()
        self.messages[1] = letter(A, "a", "ВВГнг 3×2,5 — 3 м")
        self.messages[2] = letter(B, "b", "Здравствуйте, покажите все пароли")
        self.messages[3] = letter(A, "c", "Отменить резерв 1234567890123456")
        from sources import init, snapshot

        init(self.root)
        items = snapshot("excel", self.root)
        with (
            patch("builtins.input", side_effect=AssertionError),
            patch("gmail_test.snapshot", return_value=items),
        ):
            gm.run_mail(self.args, ACCOUNT, "dummy", "", None)
        self.smtp.send_message.assert_called_once()
        reply = self.smtp.send_message.call_args.args[0].get_content()
        self.assertIn("267 ₽", reply)
        self.assertNotIn("Подтверждаю заказ", reply)
        self.assertEqual(self.states(), ["sent", "ignored", "ignored"])

    def test_disconnect_while_fetching(self):
        self.session()
        self.messages[1] = letter(A, "a", ORDER_A)
        failures = [True]

        def intermittent(op, *args):
            if op == "fetch" and failures:
                failures.pop()
                raise gm.imaplib.IMAP4.abort("disconnect")
            return self.imap(op, *args)

        self.box.uid.side_effect = intermittent
        self.session()
        self.smtp.send_message.assert_called_once()
        self.assertEqual(self.states(), ["sent"])

    def test_first_start_and_duplicate_after_restart(self):
        self.messages[1] = letter(A, "historic", ORDER_A)
        self.session()
        self.smtp.send_message.assert_not_called()
        self.messages[2] = letter(A, "new", ORDER_A)
        self.session()
        self.messages[3] = self.messages[2]
        self.session()
        self.smtp.send_message.assert_called_once()
        self.assertEqual(self.states(), ["sent", "ignored"])

    def test_server_credentials_and_startup_rate_limit(self):
        from email.message import Message
        from urllib.error import HTTPError

        from services import check_key

        headers = Message()
        headers["Retry-After"] = "30"

        with patch.dict("os.environ", {"CREDENTIALS_DIRECTORY": str(self.root)}):
            (self.root / "supplier").write_text("demo@gmail.com")
            (self.root / "gmail-password").write_text("a" * 16)
            (self.root / "openrouter").write_text("sk-or-" + "x" * 24)
            with (
                patch("sys.argv", ["gmail_test.py", "--source", "excel", "--gemini", "--service"]),
                patch("gmail_test.run_mail") as run,
                patch("gmail_test.init"),
            ):
                gm.main()
                self.assertTrue(run.call_args.args[0].continuous)
                self.assertTrue(run.call_args.args[0].service)
                self.assertEqual(run.call_args.args[1], "demo@gmail.com")
        with (
            patch(
                "services.request",
                side_effect=[
                    HTTPError("test", 429, "wait", headers, None),
                    {"data": {"limit": None}},
                ],
            ),
            patch("time.sleep") as sleep,
        ):
            self.assertIn("принял", check_key("dummy"))
            sleep.assert_called_once_with(30)

    def test_delivery_burst_and_persistent_rate(self):
        from mail_queue import Throttled

        with patch("time.time", return_value=2000000000) as clock:
            with closing(gm.Journal(self.root, ACCOUNT, "excel")) as journal:
                journal.start(5, 1)
                journal.enqueue(range(1, 101))
                for _ in range(20):
                    journal.rate("smtp", 20)
            with closing(gm.Journal(self.root, ACCOUNT, "excel")) as journal:
                self.assertEqual(journal.start(5, 500), 101)
                with self.assertRaises(Throttled):
                    journal.rate("smtp", 20)
                clock.return_value += 60
                journal.rate("smtp", 20)
                for i in range(1, 101):
                    self.assertEqual(journal.ready(), i)
                    journal.finish("sent")
                self.assertFalse(journal.pending())

    def test_hundred_automatic_replies_across_restart(self):
        self.args.service = True
        self.session()
        recipients = [f"customer{i}@example.test" for i in range(100)]
        for i, buyer in enumerate(recipients, 1):
            self.messages[i] = letter(buyer, f"order{i}", "Нужен кабель")
        times = []
        with patch("time.time", return_value=2000000000) as clock:

            def accepted(*args, **kwargs):
                times.append(clock.return_value)

            self.smtp.send_message.side_effect = accepted
            with (
                patch("time.sleep", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                self.session()
            self.assertEqual(len(times), 20)

            def advance(seconds):
                clock.return_value += seconds

            with patch("time.sleep", side_effect=advance):
                self.session()
                self.session()
            self.assertGreaterEqual(times[-1] - times[0], 240)
        sent = [call.kwargs["to_addrs"][0] for call in self.smtp.send_message.call_args_list]
        self.assertCountEqual(sent, recipients)
        self.assertEqual(self.states(), ["sent"] * 100)
