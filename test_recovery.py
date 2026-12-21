"""Offline recovery tests. No accounts, real messages or live calls."""

import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import gmail_test as gm
from sources import init, snapshot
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
        self.review = self.enterContext(patch("gmail_test.SpamReview")).return_value.review
        self.output = self.enterContext(patch("builtins.print"))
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

    def session(self, key="", notify=None, *, items=None):
        with (
            patch("builtins.input", return_value="да"),
            patch("gmail_test.snapshot", return_value=items or []),
        ):
            gm.run_mail(self.args, ACCOUNT, "dummy", key, notify)

    def test_context_before_partial_offers(self):
        # Serialized with 50f80b9, before the partial_offer field was introduced.
        legacy = (
            '[7,{"facts":{"intent":"cable","cores":3,"meters":20,"section":"","material":"медь"},'
            '"offered":[],"history":[],"closed":false,"needs_confirmation":false,'
            '"pending_section":"","cart":{"choices":[],"code":null}},'
            '["<in@example.test>","<out@example.test>"]]'
        )
        number, dialog, refs = gm.STATE.validate_json(legacy)
        self.assertEqual(number, 7)
        self.assertEqual(refs[-1], "<out@example.test>")
        self.assertFalse(dialog.partial_offer)
        self.assertTrue(dialog.keeps_context)
        self.assertEqual(dialog.facts, gm.request_specs(ORDER_A))

    def test_partial_offer_reply_after_restart(self):
        init(self.root)
        self.session()
        self.messages[1] = letter(A, "order", "ВВГнг 3×2,5 — 150 м\nВВГнг 3×1,5 — 200 м")
        self.session(items=snapshot("excel", self.root))
        offer = self.smtp.send_message.call_args.args[0]
        self.assertIn("21 500", offer.get_content())
        parent = offer["Message-ID"]
        text = "Беру 100 и 200 м, когда забрать?"
        self.messages[2] = letter(B, "foreign", text, parent)
        self.messages[3] = letter(A, "reply", text, parent)
        self.messages[4] = letter(A, "copy", text, parent)
        notify = Mock()
        with patch("gmail_test.response") as response:
            self.session(notify=notify)
            self.session(notify=notify)
            response.assert_not_called()
        self.assertEqual(self.states(), ["sent", "ignored", "review", "ignored"])
        self.smtp.send_message.assert_called_once()
        alerts = [c.args[0] for c in notify.call_args_list if c.args[0].startswith("Письмо №")]
        self.assertEqual(len(alerts), 1)
        self.assertIn("Письмо №3", alerts[0])
        self.assertIn("частич", alerts[0])
        self.assertNotIn(A, alerts[0])
        self.assertNotIn(text, alerts[0])
        self.output.assert_any_call(
            "https://mail.google.com/mail/u/?authuser=sales%40example.test#search/rfc822msgid%3Areply%40example.test"
        )

    def test_partial_offer_service_distinct_replies(self):
        init(self.root)
        self.args.service = True
        self.session()
        self.messages[1] = letter(A, "order", "ВВГнг 3×2,5 — 150 м")
        self.session(items=snapshot("excel", self.root))
        parent = self.smtp.send_message.call_args.args[0]["Message-ID"]
        self.messages[2] = letter(A, "first", "Подтверждаю заказ", parent)
        self.session()
        self.messages[3] = letter(A, "next", "А когда будет остаток?", parent)
        self.messages[4] = self.messages[2]
        self.session()
        self.assertEqual(self.states(), ["sent", "review", "review", "ignored"])
        self.smtp.send_message.assert_called_once()
        log = str(self.output.call_args_list)
        self.assertIn("частичное предложение по заявке №1", log)
        self.assertNotIn(A, log)
        self.assertNotIn("Подтверждаю заказ", log)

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
            self.messages[i] = letter(
                A if i <= 6 else B, str(i), ORDER_A.replace("20", str(20 + i))
            )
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

    def test_service_catalog_orders(self):
        from quotes import money
        from test_products import CASES

        init(self.root)
        items = snapshot("excel", self.root)
        self.args.service = True
        self.session()
        with (
            patch("time.time", return_value=2000000000) as clock,
            patch("gmail_test.clarify") as model,
        ):
            for index, (product, brand, unit, _price) in enumerate(CASES, 1):
                buyer = f"buyer{index}@example.test"
                self.messages[index] = letter(
                    buyer, f"order{index}", f"Нужны {product} {brand} 3 {unit}"
                )
                if index % 11 == 0 or index == len(CASES):
                    self.session(key="dummy", items=items)
                    clock.return_value += 61
            self.session(key="dummy", items=items)
            model.assert_not_called()
        self.assertEqual(self.states(), ["sent"] * len(CASES))
        self.assertEqual(self.smtp.send_message.call_count, len(CASES))
        for index, (call, row) in enumerate(
            zip(self.smtp.send_message.call_args_list, CASES, strict=True), 1
        ):
            product, brand, unit, price = row
            msg = call.args[0]
            self.assertEqual(msg["To"], f"buyer{index}@example.test")
            self.assertIn(f"{product} ({brand})", msg.get_content())
            self.assertIn(f"3 из 3 {unit}", msg.get_content())
            self.assertIn(money(price * 3), msg.get_content())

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
            for name in ("supplier", "gmail-password", "openrouter"):
                (self.root / name).chmod(0o400)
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

    def test_copy_after_restart_and_different_buyer(self):
        self.session()
        notify = Mock()
        self.messages[1] = letter(A, "one", ORDER_A)
        self.session(notify=notify)
        self.messages[2] = letter(A, "two", ORDER_A.replace(" ", "   "))
        self.messages[3] = letter(B, "three", ORDER_A)
        self.session(notify=notify)
        self.assertEqual(
            [c.kwargs["to_addrs"] for c in self.smtp.send_message.call_args_list], [[A], [B]]
        )
        self.assertEqual(sum("Письмо №" in c.args[0] for c in notify.call_args_list), 4)
        self.review.assert_not_called()

    def test_no_repeat_on_interrupted_preview(self):
        self.session()
        notify = Mock()
        self.messages[1] = letter(A, "one", ORDER_A)
        with (
            patch("gmail_test.send_decision", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.session(notify=notify)
        self.session(notify=notify)
        self.smtp.send_message.assert_called_once()
        self.assertEqual(sum("Письмо №" in c.args[0] for c in notify.call_args_list), 2)
        self.assertIn("Подготовлен", notify.call_args_list[0].args[0])
        self.assertIn("Gmail принял", notify.call_args_list[1].args[0])

    def test_smtp_retry_sends_only_one_preview_notice(self):
        self.session()
        notify = Mock()
        self.messages[1] = letter(A, "one", ORDER_A)
        self.smtp.send_message.side_effect = [gm.smtplib.SMTPDataError(451, b"later"), None]
        with patch("time.time", return_value=2000000000) as clock:
            with (
                patch("time.sleep", side_effect=KeyboardInterrupt),
                self.assertRaises(KeyboardInterrupt),
            ):
                self.session(notify=notify)
            self.messages[2] = letter(A, "two", ORDER_A)
            clock.return_value += 20
            self.session(notify=notify)
        self.assertEqual(self.states(), ["sent", "ignored"])
        calls = [c.args[0] for c in notify.call_args_list]
        self.assertEqual(sum("Подготовлен" in c for c in calls), 1)
        self.assertEqual(sum("Gmail принял" in c for c in calls), 1)

    def test_same_text_changed_subject_or_quantity(self):
        self.session()
        self.messages[1] = letter(A, "a", ORDER_A)
        self.messages[2] = letter(A, "b", ORDER_A.replace("20", "30"))
        self.messages[3] = letter(A, "c", ORDER_A).replace(b"Subject: ", b"Subject: 2 ")
        self.session()
        self.assertEqual(self.states(), ["sent"] * 3)

    def test_receipt_time_during_downtime(self):
        self.session()
        for uid in range(1, 4):
            self.messages[uid] = letter(A, str(uid), ORDER_A)

        def timed(op, *args):
            if op == "search":
                return self.imap(op, *args)
            uid = int(args[0])
            minute = {1: 0, 2: 4, 3: 6}[uid]
            meta = f'1 (INTERNALDATE " 1-Jan-2026 10:{minute:02}:00 +0800" BODY[] {{300}}'.encode()
            return "OK", [(meta, self.messages[uid])]

        self.box.uid.side_effect = timed
        self.session()
        self.assertEqual(self.states(), ["sent", "ignored", "sent"])

    def test_identical_followups_in_separate_chains(self):
        self.session()
        self.messages[1] = letter(A, "a", ORDER_A)
        self.messages[2] = letter(A, "b", ORDER_A.replace("20", "30"))
        self.session()
        first, second = [c.args[0]["Message-ID"] for c in self.smtp.send_message.call_args_list]
        self.messages[3] = letter(A, "c", "2,5", first)
        self.messages[4] = letter(A, "d", "2,5", second)
        self.messages[5] = letter(A, "e", "2,5", first)
        self.session()
        self.assertEqual(self.states(), ["sent"] * 4 + ["ignored"])
        self.review.assert_not_called()

    def test_once_does_not_repeat_or_advance_dialog(self):
        self.session()
        self.messages[1] = letter(A, "one", ORDER_A)
        self.session()
        self.messages[2] = letter(B, "two", ORDER_A)
        self.args.dialog = False
        self.args.send_once = True

        def arrival(op, *args):
            if op == "search":
                self.messages[3] = letter(A, "copy", ORDER_A)
                self.messages[4] = letter(A, "other", ORDER_A.replace("20", "35"))
            return self.imap(op, *args)

        self.box.uid.side_effect = arrival
        self.session()
        self.assertEqual(self.states(), ["sent", "ignored", "sent"])
        self.args.dialog = True
        self.args.send_once = False
        self.session()
        self.assertEqual(self.states(), ["sent", "sent", "ignored", "sent"])
        self.assertEqual(self.smtp.send_message.call_count, 3)

    def test_sending_guard_and_ambiguous_manager_delivery(self):
        with closing(gm.Journal(self.root, ACCOUNT, "excel")) as journal:
            journal.start(5, 1)
            journal.enqueue([1])
            journal.ready()
            notify = Mock(side_effect=TimeoutError)
            with self.assertRaises(TimeoutError):
                journal.notifier(notify)("Событие")
            self.assertTrue(journal.sending("<1@gmail.com>", None))
            self.assertFalse(journal.sending("<2@gmail.com>", None))
        with closing(gm.Journal(self.root, ACCOUNT, "excel")) as journal:
            journal.uid = 1
            notify.side_effect = None
            journal.notifier(notify)("Событие")
            notify.assert_called_once()
            self.assertFalse(journal.sending("<3@gmail.com>", None))

    def test_copies_in_automatic_mode(self):
        self.args.service = True
        self.session()
        self.messages[1] = letter(A, "a", "Нужен кабель")
        self.messages[2] = letter(A, "b", "Нужен кабель")
        self.messages[3] = letter(B, "c", "Нужен кабель")
        self.session()
        self.assertEqual(self.states(), ["sent", "ignored", "sent"])
        self.assertEqual(self.smtp.send_message.call_count, 2)
