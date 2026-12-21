"""Offline-only checks for the systemd mail worker."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import gemini
import gmail_test as gm
from mail_queue import Retry
from vps_credentials import ServiceKey, allowed, credential

DUMMY = "sk-or-" + "mock" * 10
OK = {"is_management_key": False, "limit": 10, "limit_remaining": Decimal("1.2")}


class VPSCredentials(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"CREDENTIALS_DIRECTORY": str(self.folder)}))
        self.meta = self.enterContext(patch("vps_credentials.request", return_value={"data": OK}))
        self.model = self.enterContext(patch("gemini.http.client.HTTPSConnection"))
        self.write("supplier", "dummy@gmail.com")
        self.write("gmail-password", "abcd efgh ijkl mnop")
        self.write("openrouter", DUMMY)

    def write(self, name, value):
        path = self.folder / name
        path.write_text(value + "\n", encoding="utf-8")
        path.chmod(0o600)
        return path

    def test_preflight_sends_no_mail_and_does_not_invoke_model(self):
        output = io.StringIO()
        with (
            patch("sys.argv", ["gmail_test.py", "--check-config", "--gemini"]),
            patch("gmail_test.run_mail") as mail,
            patch("gmail_test.init") as init,
            redirect_stdout(output),
        ):
            gm.main()
        mail.assert_not_called()
        init.assert_not_called()
        self.model.assert_not_called()
        self.meta.assert_called_once_with(
            "https://openrouter.ai/api/v1/key", token=DUMMY, timeout_seconds=10
        )
        self.assertNotIn(DUMMY, output.getvalue())

    def test_service_without_model_does_not_require_openrouter(self):
        (self.folder / "openrouter").unlink()
        account, password, key = gm.service_credentials(False)
        self.assertEqual((account, password, key), ("dummy@gmail.com", "abcdefghijklmnop", ""))
        self.meta.assert_not_called()

    def test_no_environment_or_interactive_fallback(self):
        (self.folder / "openrouter").unlink()
        with (
            patch.dict(
                os.environ, {"OPENROUTER_API_KEY": DUMMY, "OPENROUTER_MANAGEMENT_KEY": DUMMY}
            ),
            patch("getpass.getpass") as prompt,
            self.assertRaises(SystemExit),
        ):
            gm.service_credentials(True)
        prompt.assert_not_called()
        self.meta.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "Linux systemd filesystem permissions")
    def test_other_readers_and_symlinks_are_refused(self):
        path = self.folder / "openrouter"
        path.chmod(0o644)
        with self.assertRaises(SystemExit):
            credential("openrouter")
        path.unlink()
        path.symlink_to(self.folder / "gmail-password")
        with self.assertRaises(SystemExit):
            credential("openrouter")

    def test_incomplete_or_invalid_credentials(self):
        for value in ("", "x" * 513, DUMMY + "\nsecond", DUMMY + "\0"):
            self.write("openrouter", value)
            with self.assertRaises(SystemExit) as error:
                gm.service_credentials(True)
            self.assertNotIn(DUMMY, str(error.exception))

    def test_management_unlimited_empty_or_ambiguous_budget_blocks_inference(self):
        self.assertTrue(allowed(OK))
        for info in [
            {},
            {"limit": 10, "limit_remaining": 1},
            dict(OK, is_management_key=True),
            dict(OK, is_provisioning_key=True),
            dict(OK, limit=None),
            dict(OK, limit=Decimal("Infinity")),
            dict(OK, limit_remaining=-1),
            dict(OK, limit_remaining=0),
            dict(OK, limit_remaining=True),
            dict(OK, limit_remaining=20),
            dict(OK, limit_remaining=Decimal("NaN")),
        ]:
            self.meta.return_value = {"data": info}
            with self.subTest(info=info), self.assertRaises(Retry) as error:
                gemini.extract("кабель 20 м", ServiceKey(DUMMY))
            self.assertTrue(error.exception.provider)
        self.model.assert_not_called()

    def test_recheck_before_next_inference_and_no_caching_failures(self):
        key = gm.service_credentials(True)[2]
        self.assertIsInstance(key, ServiceKey)
        self.assertNotIn(DUMMY, repr(key))
        self.meta.side_effect = [{"data": OK}, {"data": dict(OK, limit=None)}, {"data": OK}]
        with patch("vps_credentials.time.monotonic", side_effect=[100, 399, 400, 401]):
            self.assertEqual(key.authorization(), "Bearer " + DUMMY)
            self.assertEqual(key.authorization(), "Bearer " + DUMMY)
            with self.assertRaises(Retry):
                key.authorization()
            self.assertEqual(key.authorization(), "Bearer " + DUMMY)
        self.assertEqual(self.meta.call_count, 3)

    def test_metadata_unavailable_never_prints_response_or_secret(self):
        self.meta.side_effect = OSError(DUMMY)
        output = io.StringIO()
        with (
            redirect_stdout(output),
            redirect_stderr(output),
            self.assertRaises(SystemExit) as error,
        ):
            gm.check_config(True)
        self.assertNotIn(DUMMY, output.getvalue() + str(error.exception))
        self.model.assert_not_called()

    def test_approved_key_only_in_authorization_header_of_inference(self):
        client = self.model.return_value
        client.getresponse.return_value.status = 200
        client.getresponse.return_value.read.return_value = (
            b'{"choices":[{"finish_reason":"length"}]}'
        )
        gemini.extract("кабель 20 м", gm.service_credentials(True)[2])
        self.model.assert_called_once_with("openrouter.ai", timeout=20)
        method, path, body, headers = client.request.call_args.args
        self.assertEqual((method, path), ("POST", "/api/v1/chat/completions"))
        self.assertNotIn(DUMMY, body)
        self.assertEqual(headers["Authorization"], "Bearer " + DUMMY)
