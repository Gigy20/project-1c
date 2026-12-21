"""IMAP and SMTP doubles. No external accounts or mail delivery."""

import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import Mock, patch

import gmail_test
from sources import init, snapshot

ACCOUNT = "sales@example.test"
A = "a@example.test"
B = "b@example.test"
ORDER_A = "Нужен медный трехжильный кабель 20 метров"
ORDER_B = "Нужен медный шестижильный кабель 30 метров"


def letter(buyer, message_id, text, parent=None, account=ACCOUNT):
    m = EmailMessage()
    m["From"] = buyer
    m["To"] = account
    m["Subject"] = "Запрос"
    m["Message-ID"] = f"<{message_id}@example.test>"
    m["Authentication-Results"] = "mx.google.com; dmarc=pass header.from=example.test"
    if parent:
        m["In-Reply-To"] = parent
    m.set_content(text)
    return m.as_bytes()


class InboxTest(unittest.TestCase):
    def test_interleaved(self):
        with tempfile.TemporaryDirectory() as folder:
            init(Path(folder))
            items = snapshot("excel", Path(folder))
        messages = [letter(A, "a", ORDER_A), letter(B, "b", ORDER_B)]
        sent = []

        def send(msg, from_addr, to_addrs):
            self.assertEqual(from_addr, ACCOUNT)
            self.assertEqual(to_addrs, [str(msg["To"])])
            sent.append(msg)
            if len(sent) == 2:
                messages.extend(
                    [
                        letter(B, "wrong", "2,5", sent[0]["Message-ID"]),
                        letter(B, "b2", "2,5", sent[1]["Message-ID"]),
                        letter(A, "a2", "2,5", sent[0]["Message-ID"]),
                    ]
                )

        box = Mock()
        box.select.return_value = ("OK", [])
        box.response.side_effect = lambda name: (
            "OK",
            [b"7" if name == "UIDVALIDITY" else str(1 if not sent else len(messages) + 1).encode()],
        )

        def uid(op, *args):
            if op == "search":
                start = int(args[-1].split()[1].split(":")[0])
                ids = range(start, len(messages) + 1) if "HEADER" not in args[-1] else []
                return ("OK", [" ".join(map(str, ids)).encode()])
            return ("OK", [(b"", messages[int(args[0]) - 1])])

        box.uid.side_effect = uid
        with (
            patch("sys.argv", ["gmail_test.py", "--dialog", "--source", "excel"]),
            patch("gmail_test.supplier", return_value=ACCOUNT),
            patch("gmail_test.app_password", return_value="dummy"),
            patch("gmail_test.check_stock"),
            patch("gmail_test.ROOT", Path(self.enterContext(tempfile.TemporaryDirectory()))),
            patch("gmail_test.snapshot", return_value=items),
            patch("gmail_test.SpamReview"),
            patch("imaplib.IMAP4_SSL") as imap,
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.input", return_value="да"),
            patch("builtins.print"),
            patch("gmail_test.time.monotonic", side_effect=range(0, 20000, 200)),
            patch("gmail_test.time.sleep"),
        ):
            imap.return_value.__enter__.return_value = box
            smtp.return_value.__enter__.return_value.send_message.side_effect = send
            gmail_test.main()
        box.login.assert_called_once()
        self.assertEqual([msg["To"] for msg in sent], [A, B, B, A])
        self.assertIn("4 500 ₽", sent[2].get_content())
        self.assertNotIn("3×", sent[2].get_content())
        self.assertIn("1 600 ₽", sent[3].get_content())
        self.assertNotIn("6×", sent[3].get_content())
        for i, j in [(0, 1), (1, 0)]:
            reply = sent[3 - i]
            self.assertIn(sent[i]["Message-ID"], reply["References"])
            self.assertNotIn(sent[j]["Message-ID"], reply["References"])

    def open_case(self, box, buyer, ident, body):
        result = box.receive(letter(buyer, ident, body, account=box.account))
        self.assertIsNotNone(result)
        mail, thread = result
        with patch("gmail_test.snapshot", return_value=[]):
            reply = gmail_test.response(box.account, *mail, "excel", dialog=thread.dialog)
        box.sent(thread, reply)
        return reply["Message-ID"], thread

    def test_same_buyer_two_orders(self):
        box = gmail_test.Mailbox(ACCOUNT)
        first, x = self.open_case(box, A, "a", ORDER_A)
        second, y = self.open_case(box, A, "b", ORDER_B)
        self.assertIsNone(box.receive(letter(A, "b", ORDER_B)))
        self.assertIsNone(box.receive(letter(B, "c", "2,5", first)))
        self.assertIsNone(box.receive(letter(A, "d", "2,5", "<unknown@test>")))
        self.assertEqual(len(box.waiting), 2)
        self.assertIs(box.receive(letter(A, "e", "2,5", second))[1], y)
        self.assertIsNone(box.receive(letter(A, "z", "2,5", second)))
        self.assertIs(box.receive(letter(A, "f", "2,5", first))[1], x)
        self.assertEqual(x.dialog.facts.meters, 20)
        self.assertEqual(y.dialog.facts.meters, 30)
        self.assertNotEqual(x.number, y.number)
        self.assertFalse(box.waiting)

    def test_two_supplier_mailboxes(self):
        one = gmail_test.Mailbox(ACCOUNT)
        two = gmail_test.Mailbox("another@example.test")
        first, x = self.open_case(one, A, "same", ORDER_A)
        second, y = self.open_case(two, A, "same", ORDER_B)
        self.assertIsNone(two.receive(letter(A, "c", "2,5", second, one.account)))
        self.assertIsNone(two.receive(letter(A, "c", "2,5", first, two.account)))
        self.assertIsNone(one.receive(letter(A, "c", "2,5", second, one.account)))
        self.assertIs(two.receive(letter(A, "c", "2,5", second, two.account))[1], y)
        self.assertIs(one.receive(letter(A, "c", "2,5", first, one.account))[1], x)
        self.assertIsNot(x.dialog, y.dialog)
        self.assertNotEqual(x.dialog.facts, y.dialog.facts)

    def test_100_buyers_reverse_order(self):
        box = gmail_test.Mailbox(ACCOUNT)
        with tempfile.TemporaryDirectory() as folder:
            init(Path(folder))
            items = snapshot("excel", Path(folder))
        cases = []
        for i in range(1, 101):
            buyer = f"client{i}@example.test"
            body = ORDER_A.replace("20", str(i))
            parent, thread = self.open_case(box, buyer, f"order{i}", body)
            cases.append((buyer, parent, i, thread))
        self.assertEqual(len(box.waiting), 100)
        with patch("gmail_test.snapshot", return_value=items):
            for buyer, parent, n, expected in reversed(cases):
                mail, thread = box.receive(letter(buyer, f"answer{n}", "2,5", parent))
                self.assertIs(thread, expected)
                reply = gmail_test.response(ACCOUNT, *mail, "excel", dialog=thread.dialog)
                self.assertEqual(reply["To"], buyer)
                total = f"{80 * n:,}".replace(",", " ")
                self.assertIn(f"За {n} м — {total} ₽", reply.get_content())
        self.assertFalse(box.waiting)

    def test_skip_only_one_order(self):
        def pending_messages(box, account, mailbox, notify):
            raw = next(queue)
            if raw:
                return mailbox.receive(raw)
            return None

        queue = iter([letter(A, "a", ORDER_A), letter(B, "b", ORDER_B), None])
        with (
            patch("sys.argv", ["gmail_test.py", "--dialog"]),
            patch("gmail_test.supplier", return_value=ACCOUNT),
            patch("gmail_test.app_password", return_value="dummy"),
            patch("gmail_test.check_stock"),
            patch("gmail_test.ROOT", Path(self.enterContext(tempfile.TemporaryDirectory()))),
            patch("gmail_test.snapshot", return_value=[]),
            patch("gmail_test.wait_for_mail", side_effect=pending_messages),
            patch("imaplib.IMAP4_SSL"),
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.input", side_effect=["", "да"]),
            patch("builtins.print"),
        ):
            gmail_test.main()
        send = smtp.return_value.__enter__.return_value.send_message
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs["to_addrs"], [B])
        self.assertNotIn("<a@example.test>", send.call_args.args[0]["References"])
