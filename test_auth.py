"""Проверки доступа на временных папках, без запуска SMTP."""

import hashlib
import re
import secrets
import time
import unittest
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

import auth
from demo import application


class Access(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.client = TestClient(application(self.folder))
        self.password = secrets.token_urlsafe(24)

    def test_anonymous(self):
        client = self.client
        for path in ("/", "/manager", "/excel"):
            with self.subTest(path=path):
                response = client.get(path, follow_redirects=False)
                self.assertEqual(response.status_code, 303)
                self.assertTrue(response.headers["location"].startswith("/login"))
        for path in (
            "/api/session",
            "/api/mail",
            "/stock.xlsx",
            "/api/excel",
            "/api/catalog/excel",
        ):
            with self.subTest(path=path):
                self.assertEqual(client.get(path).status_code, 401)
        self.assertEqual(client.post("/api/mail").status_code, 401)

    def login(self, role="manager"):
        auth.create_user(self.folder, "tester", self.password, role)
        self.client.headers.update({"X-Metrazh": "1"})
        response = self.client.post(
            "/login", json={"username": "Tester", "password": self.password}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"username": "tester", "role": role})
        return response

    def test_manager(self):
        client = self.client
        self.login()
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/manager").status_code, 200)
        self.assertEqual(
            client.get("/api/session").json(), {"username": "tester", "role": "manager"}
        )
        for path in ("/excel", "/stock.xlsx", "/api/excel", "/api/excel/profile", "/api/%65xcel"):
            with self.subTest(path=path):
                self.assertEqual(client.get(path).status_code, 403)
                self.assertEqual(client.post(path, json={"role": "admin"}).status_code, 403)

    def test_admin_and_revocation(self):
        client = self.client
        client.base_url = "https://testserver"
        (self.folder / "stock.xlsx").write_bytes(b"test")
        response = self.login("admin")
        self.assertIn("Secure", response.headers["set-cookie"])
        self.assertEqual(client.get("/stock.xlsx").content, b"test")
        auth._change_user(self.folder, "tester", secrets.token_urlsafe(24))
        self.assertEqual(client.get("/stock.xlsx").status_code, 401)

    def test_cookie_and_logout(self):
        client = self.client
        response = self.login()
        for flag in ("HttpOnly", "SameSite=strict", f"Max-Age={auth.LIFETIME}"):
            self.assertIn(flag, response.headers["set-cookie"])
        token = client.cookies[auth.COOKIE]
        db = (self.folder / "auth.db").read_bytes()
        self.assertNotIn(token.encode(), db)
        self.assertNotIn(self.password.encode(), db)
        self.assertEqual(client.post("/api/logout").status_code, 200)
        self.assertNotIn(auth.COOKIE, client.cookies)
        client.cookies.set(auth.COOKIE, token)
        self.assertEqual(client.get("/api/session").status_code, 401)

    def test_session_isolation_expiry_and_remove(self):
        self.login()
        other = TestClient(application(self.folder / "other"))
        other.cookies.set(auth.COOKIE, self.client.cookies[auth.COOKIE])
        self.assertEqual(other.get("/api/session").status_code, 401)
        with patch("auth.time.time", return_value=time.time() + auth.LIFETIME + 1):
            self.assertEqual(self.client.get("/api/session").status_code, 401)
        auth._change_user(self.folder, "tester")
        self.assertEqual(self.client.get("/api/session").status_code, 401)

    def test_csrf(self):
        client = self.client
        self.assertEqual(client.post("/login", json={}).status_code, 403)
        self.login()
        for origin in ("null", "http://other.test", "https://testserver", "http://testserver:8000"):
            self.assertEqual(
                client.post("/api/logout", headers={"Origin": origin}).status_code, 403
            )
        del client.headers["X-Metrazh"]
        self.assertEqual(client.post("/api/logout").status_code, 403)
        self.assertEqual(
            client.post("/api/logout", headers={"Origin": "http://testserver"}).status_code, 200
        )

    def test_no_registration_and_rate_limit(self):
        self.client.headers.update({"Origin": "http://testserver"})

        def attempt():
            return self.client.post("/login", json={"username": "owner", "password": self.password})

        with patch("auth.MAX_FAILURES", 2):
            self.assertEqual(attempt().status_code, 401)
            self.assertEqual(attempt().status_code, 401)
            response = attempt()
            self.assertEqual(response.status_code, 429)
            self.assertGreater(int(response.headers["retry-after"]), 0)
            with patch("auth.time.time", return_value=time.time() + auth.WINDOW + 1):
                self.assertEqual(attempt().status_code, 401)

    def test_malformed_login(self):
        client = self.client
        client.headers.update({"X-Metrazh": "1"})
        for obj in (
            {},
            {"username": "foo", "password": None},
            {"username": "test", "password": self.password, "role": "admin"},
        ):
            response = client.post("/login", json=obj)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn(self.password, response.text)
        self.assertEqual(client.post("/login", json={"password": "a" * 4096}).status_code, 413)
        self.assertEqual(client.post("/login", content="bad").status_code, 415)
        with self.assertRaises(ValueError):
            auth.create_user(self.folder, "tester", "short", "admin")

    def test_first_start(self):
        argv = ["auth.py", "--folder", str(self.folder), "bootstrap"]
        with (
            patch("sys.argv", argv),
            patch("getpass.getpass", return_value=self.password) as prompt,
        ):
            auth.main()
            auth.main()
            self.assertEqual(prompt.call_count, 2)
        response = self.client.post(
            "/login",
            headers={"X-Metrazh": "1"},
            json={"username": "owner", "password": self.password},
        )
        self.assertEqual(response.json(), {"role": "admin", "username": "owner"})

    def test_cli(self):
        def run(*args, password=None):
            argv = ["auth.py", "--folder", str(self.folder), *args]
            with (
                patch("sys.argv", argv),
                patch("getpass.getpass", return_value=password),
                patch("builtins.print"),
            ):
                auth.main()

        run("create", "Owner", "--role", "admin", password=self.password)
        client = self.client
        client.headers.update({"Origin": "http://testserver"})
        credentials = {"username": "owner", "password": self.password}
        self.assertEqual(client.post("/login", json=credentials).status_code, 200)
        new = secrets.token_urlsafe(24)
        run("password", "owner", password=new)
        self.assertEqual(client.get("/api/session").status_code, 401)
        self.assertEqual(client.post("/login", json=credentials).status_code, 401)
        credentials["password"] = new
        self.assertEqual(client.post("/login", json=credentials).status_code, 200)
        run("remove", "owner")
        self.assertEqual(client.get("/api/session").status_code, 401)
        self.assertEqual(client.post("/login", json=credentials).status_code, 401)

    def test_headers(self):
        response = self.client.get("/login")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        policy = response.headers["content-security-policy"]
        self.assertNotIn("'unsafe-inline'", policy.partition("script-src")[2])
        scripts = re.findall(r"<script>(.*?)</script>", response.text, re.S)
        self.assertTrue(scripts)
        for script in scripts:
            digest = b64encode(
                hashlib.sha256(script.replace("\r\n", "\n").encode()).digest()
            ).decode()
            self.assertIn(f"'sha256-{digest}'", policy)
        self.assertEqual(self.client.get("/login", headers={"Host": "other.test"}).status_code, 400)
