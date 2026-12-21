import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import services


class ServiceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)

    def test_existing_monitor_owner_without_polling(self):
        path = self.directory / "monitor.db"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE owner(bot INTEGER PRIMARY KEY,chat INTEGER)")
            db.execute("INSERT INTO owner VALUES(123,456)")
        tg = Mock(
            side_effect=[{"id": 123, "username": "cable_bot"}, {"type": "private", "id": 456}]
        )
        self.assertEqual(services.owner(tg, self.directory, self.directory), 456)
        self.assertEqual([c.args[0] for c in tg.call_args_list], ["getMe", "getChat"])

    def test_new_binding_is_private(self):
        tg = Mock(side_effect=[{"id": 123, "username": "cable_bot"}, {"id": 123, "type": "group"}])
        with patch("services.pair", return_value=123), self.assertRaises(ValueError):
            services.owner(tg, self.directory, self.directory)
        self.assertFalse((self.directory / "monitor.db").exists())

    @patch("services.request")
    def test_check_key(self, request):
        request.return_value = {"data": {"label": "secret", "limit": 10, "limit_remaining": 1}}
        info = services.check_key("private")
        self.assertIn("90%", info)
        self.assertNotIn("secret", info)
        request.assert_called_once_with(
            "https://openrouter.ai/api/v1/key", token="private", timeout_seconds=10
        )
        request.return_value = {"data": {"limit": None, "limit_remaining": None}}
        self.assertIn("не задан", services.check_key("private"))
        request.return_value = {"data": {"limit": 10, "limit_remaining": 0}}
        with self.assertRaises(SystemExit):
            services.check_key("private")

    @patch("services.request", side_effect=RuntimeError("secret"))
    def test_bad_key_is_not_printed(self, request):
        with self.assertRaises(SystemExit) as exc:
            services.check_key("private")
        self.assertNotIn("secret", str(exc.exception))

    def test_bot_error_safe(self):
        tg = Mock(side_effect=RuntimeError("secret"))
        with patch("builtins.print") as out:
            notify = services.notifier(tg, 456)
            notify("Тест")
            notify("Заявка")
        self.assertNotIn("secret", str(out.call_args_list))
        self.assertEqual(tg.call_count, 1)

    def test_isolated_probe(self):
        from gmail_test import main

        tg = Mock()
        key = "sk-or-" + "x" * 30
        bot = "321:" + "y" * 32
        with (
            patch("sys.argv", ["gmail_test.py", "--check-services"]),
            patch("getpass.getpass", side_effect=[key, bot]),
            patch("services.owner", return_value=456),
            patch("services.telegram_client", return_value=tg) as create_bot,
            patch("services.check_key", return_value="Ключ проверен.") as validate,
            patch(
                "services.extract",
                return_value=services.product("Нужен медный кабель 3 жилы 20 м")[1],
            ) as model,
            patch("gmail_test.check_stock") as stock,
            patch("imaplib.IMAP4_SSL") as imap,
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.print") as out,
        ):
            main()
        for unused in (stock, imap, smtp):
            unused.assert_not_called()
        create_bot.assert_called_once_with(bot)
        validate.assert_called_once_with(key)
        model.assert_called_once()
        self.assertEqual(model.call_args.args[1], key)
        self.assertEqual(tg.call_args.kwargs["chat_id"], 456)
        self.assertIn("Gemini верно", tg.call_args.kwargs["text"])
        for secret in (key, bot):
            self.assertNotIn(secret, str(out.call_args_list) + str(tg.call_args_list))

    def test_gmail_private_status(self):
        from gmail_test import Conversation, main

        notify = Mock()
        result = (
            "customer@example.test",
            "Частная тема",
            "<msg@example.test>",
            "Нужен медный кабель 3 жилы 20 м",
        )
        with (
            patch("sys.argv", ["gmail_test.py", "--dialog", "--telegram", "--gemini"]),
            patch("gmail_test.supplier", return_value="sales@example.test"),
            patch("gmail_test.app_password", return_value="demo"),
            patch("gmail_test.setup", return_value=("private", notify)) as setup,
            patch("gmail_test.check_stock"),
            patch("gmail_test.snapshot", return_value=[]),
            patch("gmail_test.clarify", return_value="Уточните сечение") as clarify,
            patch(
                "gmail_test.wait_for_mail",
                return_value=(result, Conversation(1, "sales@example.test", result[0])),
            ),
            patch("imaplib.IMAP4_SSL"),
            patch("smtplib.SMTP_SSL") as smtp,
            patch("builtins.print"),
            patch("builtins.input", return_value="стоп"),
        ):
            main()
        setup.assert_called_once_with(True, True)
        self.assertEqual(clarify.call_args.args[1], "private")
        smtp.assert_not_called()
        self.assertEqual(notify.call_count, 2)
        for word in (*result, "private", "Уточните сечение"):
            self.assertNotIn(word, str(notify.call_args_list))

    def test_api_errors_are_distinct_and_redacted(self):
        import socket
        import ssl
        from email.message import Message
        from urllib.error import HTTPError, URLError

        for method, error, hint in [
            ("getMe", HTTPError("private", 401, "secret", Message(), None), "401"),
            ("getChat", HTTPError("private", 400, "secret", Message(), None), "400"),
            ("getUpdates", HTTPError("private", 409, "secret", Message(), None), "409"),
            ("getMe", URLError(socket.gaierror("secret")), "DNS"),
            ("getMe", URLError(ssl.SSLError("secret")), "TLS"),
            ("getMe", TimeoutError("secret"), "время"),
            ("sendMessage", HTTPError("private", 403, "secret", Message(), None), "403"),
        ]:
            with self.subTest(method=method, hint=hint):
                with self.assertRaises(services.TelegramError) as exc:
                    services.diagnose(Mock(side_effect=error))(method)
                self.assertIn(hint, str(exc.exception))
                self.assertIn(method, str(exc.exception))
                self.assertNotIn("secret", str(exc.exception))
                self.assertNotIn("private", str(exc.exception))

    def test_empty_db_does_not_hide_home_binding(self):
        (self.directory / "monitor.db").touch()
        other = self.directory / "home"
        other.mkdir()
        with sqlite3.connect(other / "monitor.db") as db:
            db.execute("CREATE TABLE owner(bot INTEGER PRIMARY KEY,chat INTEGER)")
            db.execute("INSERT INTO owner VALUES(123,456)")
        tg = Mock(
            side_effect=[{"id": 123, "username": "cable_bot"}, {"type": "private", "id": 456}]
        )
        self.assertEqual(services.owner(tg, self.directory, other), 456)

    def test_telegram_failure_allows_gmail(self):
        with (
            patch("getpass.getpass", return_value="123:" + "y" * 32),
            patch(
                "services.telegram_client", return_value=Mock(side_effect=TimeoutError("secret"))
            ),
            patch("builtins.print") as out,
        ):
            self.assertEqual(services.setup(telegram=True, gemini=False), ("", None))
            self.assertIn("getMe", str(out.call_args_list))
            self.assertNotIn("secret", str(out.call_args_list))

    def test_telegram_only_no_other_services(self):
        from gmail_test import main

        tg = Mock(
            side_effect=[{"id": 123, "username": "cable_bot"}, {"type": "private", "id": 456}, {}]
        )
        with (
            patch("sys.argv", ["gmail_test.py", "--telegram-only"]),
            patch("getpass.getpass", return_value="123:" + "y" * 32) as prompt,
            patch("services.telegram_client", return_value=tg),
            patch("services.saved_chat", return_value=456),
            patch("services.check_key") as key,
            patch("services.extract") as model,
            patch("gmail_test.check_stock") as stock,
            patch("imaplib.IMAP4_SSL") as imap,
            patch("builtins.print") as out,
        ):
            main()
        prompt.assert_called_once()
        for unused in (stock, key, model, imap):
            unused.assert_not_called()
        self.assertIn("Токен принят", str(out.call_args_list))
        self.assertEqual(
            [c.args[0] for c in tg.call_args_list], ["getMe", "getChat", "sendMessage"]
        )

    def test_denied_home_lookup_falls_back_to_private_pairing(self):
        tg = Mock(
            side_effect=[{"id": 123, "username": "cable_bot"}, {"type": "private", "id": 456}]
        )
        with (
            patch.object(Path, "is_file", side_effect=[False, PermissionError(13, "secret")]),
            patch("services.pair", return_value=456) as pair,
            patch("builtins.print") as out,
        ):
            self.assertEqual(services.owner(tg, self.directory, self.directory / "home"), 456)
        pair.assert_called_once()
        self.assertIn("чтение", str(out.call_args_list))
        self.assertNotIn("secret", str(out.call_args_list))
        self.assertEqual(services.saved_chat(123, self.directory, self.directory), 456)

    def test_verified_chat_survives_write_error(self):
        tg = Mock(
            side_effect=[{"id": 123, "username": "cable_bot"}, {"type": "private", "id": 456}]
        )
        with (
            patch("services.pair", return_value=456),
            patch("builtins.print") as out,
            patch("services.sqlite3.connect", side_effect=sqlite3.OperationalError("secret")),
        ):
            self.assertEqual(services.owner(tg, self.directory, self.directory), 456)
        self.assertIn("только до закрытия", str(out.call_args_list))
        self.assertNotIn("secret", str(out.call_args_list))

    def test_broken_db_not_replaced(self):
        path = self.directory / "monitor.db"
        path.write_bytes(b"broken database")
        tg = Mock(
            side_effect=[{"id": 123, "username": "cable_bot"}, {"type": "private", "id": 456}]
        )
        with patch("services.pair", return_value=456), patch("builtins.print"):
            self.assertEqual(services.owner(tg, self.directory, self.directory), 456)
        self.assertEqual(path.read_bytes(), b"broken database")
