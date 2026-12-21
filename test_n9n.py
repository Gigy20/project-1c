import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from n9n import agent, metrics, ship
from n9n.catalog import load
from n9n.hub import application
from n9n.schema import Profile
from quotes import quote
from sources import SnapshotAgeError, init


def headers(key):
    return {"Authorization": "Bearer " + key}


PROFILE = dict(
    code="alpha",
    warehouse="main",
    hub="https://hub.example.test",
    ai=False,
    manager="sales@example.test",
    source="json",
)
CLIENT = dict(
    **PROFILE,
    name="Альфа",
    plan="Старт",
    fee=5900,
    vps=1000,
    budget_cents=500,
    usd_rub=100,
    due="2026-01-31",
)
ADMIN = "a" * 42
EVENTS = "b" * 42
BILLING = "c" * 42
ROW = dict(name="ВВГнг 3×2,5", price=8900, amount=160, reserved=60, longest=100, unit="м")


def catalog_bytes(now, **changes):
    data = dict(
        warehouse="main",
        company="alpha",
        count=1,
        rows=[ROW],
        complete=True,
        as_of=datetime.fromtimestamp(now, UTC).isoformat(),
        currency="RUB",
        price_type="public_vat_included",
    )
    data.update(changes)
    return json.dumps(data).encode()


class Console(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "hub.db"
        self.c = TestClient(application(self.path, ADMIN, EVENTS, BILLING), headers=headers(ADMIN))
        self.addCleanup(self.c.close)
        self.assertEqual(self.c.post("/api/companies", json=CLIENT).status_code, 200)
        self.pay = dict(code="alpha", ref="bank-1", rub=5900, period=CLIENT["due"])

    def test_scopes_and_revision(self):
        self.assertEqual(self.c.get("/api/overview", headers=headers(EVENTS)).status_code, 403)
        self.assertEqual(self.c.post("/api/companies", json=CLIENT).status_code, 409)
        for k, v in [
            ("code", "../"),
            ("manager", "bad mail"),
            ("unknown", True),
            ("fee", True),
            ("hub", "http://host"),
        ]:
            self.assertEqual(self.c.post("/api/companies", json={**CLIENT, k: v}).status_code, 422)
        for rev, status in [(1, 200), (1, 409)]:
            self.assertEqual(
                self.c.post(
                    f"/api/companies?revision={rev}", json=dict(CLIENT, fee=6000)
                ).status_code,
                status,
            )
        self.assertEqual(self.c.get("/api/overview").json()["monthly"], 6000)
        self.assertEqual(
            self.c.post("/integrations/paid", headers=headers(EVENTS), json=self.pay).status_code,
            403,
        )

    def test_paid_once_and_concurrency(self):
        def send(i):
            return self.c.post("/integrations/paid", headers=headers(BILLING), json=self.pay)

        with (
            patch("n9n.hub.time.time", return_value=datetime(2026, 1, 1, tzinfo=UTC).timestamp()),
            ThreadPoolExecutor(4) as pool,
        ):
            result = [r.json() for r in pool.map(send, range(4))]
        self.assertEqual(sum(r["duplicate"] for r in result), 3)
        self.assertEqual(result[0]["due"], "2026-02-28")
        self.assertEqual(
            self.c.post("/api/payment", json=dict(self.pay, ref="bank-2")).status_code, 409
        )
        self.assertEqual(self.c.post("/api/payment", json=dict(self.pay, rub=1)).status_code, 409)
        self.assertEqual(len(self.c.get("/api/overview").json()["payments"]), 1)

    def test_agent_isolation_and_rotation(self):
        self.c.post("/api/companies", json=dict(CLIENT, code="beta"))

        def rotate():
            return self.c.post("/api/companies/alpha/rotate").json()["key"]

        auth = headers(rotate())
        p = agent.pulse(Profile.model_validate(PROFILE), self.root, int(time.time())).model_dump()

        def send(**patches):
            return self.c.post("/agent/pulse", json={**p, **patches}, headers=auth).status_code

        self.assertEqual(send(code="beta"), 403)
        self.assertEqual(send(at=p["at"] - 300), 422)
        self.assertEqual(send(), 200)
        self.assertEqual(send(), 409)
        rotate()
        self.assertEqual(send(), 403)
        self.assertEqual(send(body="no mail"), 422)
        self.assertNotIn(auth["Authorization"][7:], self.c.get("/api/overview").text)

    def test_claim_ack_retry_and_outage(self):
        def claim(channel="telegram"):
            return self.c.post(
                "/integrations/" + channel + "/claim", headers=headers(EVENTS)
            ).json()

        now = int(time.time())
        first = claim()
        self.assertEqual(claim(), [])
        self.assertEqual(first, claim("crm"))
        self.assertIn("billing", {e["kind"] for e in first})
        self.assertNotIn(CLIENT["manager"], str(first))
        event = first[0]["id"]
        self.c.post(f"/integrations/telegram/ack/{event}", headers=headers(EVENTS))
        with patch("n9n.hub.time.time", return_value=now + 650):
            second = claim()
            self.assertNotIn(event, {e["id"] for e in second})
            self.assertIn("alert", {e["kind"] for e in second})
            self.assertEqual(claim(), [])

    def test_archive_launch(self):
        data = self.c.get("/api/companies/alpha/package").content
        with ZipFile(BytesIO(data)) as archive:
            files = archive.namelist()
            self.assertNotIn("n9n/hub.py", files)
            self.assertFalse(any(f.startswith(("data/", ".env")) for f in files))
            self.assertEqual(json.loads(archive.read("company.json")), PROFILE)
            archive.extractall(self.root)

        def run(*cmd):
            return subprocess.run(
                [sys.executable, "-B", *cmd],
                cwd=self.root,
                env={"PATH": os.environ["PATH"]},
                text=True,
                capture_output=True,
                check=True,
            )

        run("-m", "n9n.agent", "check")
        run("-m", "n9n.agent", "setup")
        run("-c", "import gmail_test")
        self.assertNotIn("--gemini", (self.root / "mail.service").read_text())
        folder = self.root / "data"
        folder.mkdir()
        (folder / "input.json").write_bytes(catalog_bytes(int(time.time())))
        run("-m", "n9n.agent", "sync")
        r = run("-m", "n9n.agent", "preview", "ВВГнг 3×2,5 — 150 м")
        self.assertIn("8 900 ₽", r.stdout)
        self.assertFalse((folder / "stock.xlsx").exists())

    def test_monthly_report_and_alerts(self):
        self.c.post("/api/companies?revision=1", json=dict(CLIENT, ai=True)).raise_for_status()
        key = self.c.post("/api/companies/alpha/rotate").json()["key"]
        now = int(time.time())
        p = agent.pulse(Profile.model_validate(PROFILE), self.root, now).model_dump()
        p.update(
            mail="ok",
            catalog_ok=True,
            synced=now,
            backup=now,
            disk_free_mb=5000,
            calls=7,
            cost_micro=4_000_000,
        )
        self.c.post("/agent/pulse", json=p, headers=headers(key)).raise_for_status()
        self.c.post("/api/payment", json=self.pay).raise_for_status()
        events = self.c.post("/integrations/crm/claim", headers=headers(EVENTS)).json()
        self.assertIn("80%", str(events))
        report = self.c.get("/api/months").content.decode("utf-8-sig")
        self.assertIn(";alpha;да;5900;5900;1000;100;7;0;400,0;4500,0;", report)
        self.assertNotIn(CLIENT["manager"], report)
        self.assertEqual(self.c.get("/api/months", headers=headers(EVENTS)).status_code, 403)
        p.update(at=now + 1, disk_free_mb=5, cost_micro=5_000_000)
        with patch("n9n.hub.time.time", return_value=now + 1):
            self.c.post("/agent/pulse", json=p, headers=headers(key)).raise_for_status()
            events = self.c.post("/integrations/crm/claim", headers=headers(EVENTS)).json()
        self.assertIn("100%", str(events))
        self.assertIn("диске", str(events))

    def test_ship_validation_and_isolation(self):
        path = self.root / "bundle.zip"
        path.write_bytes(self.c.get("/api/companies/alpha/package").content)
        self.assertEqual(ship.verify(path).code, "alpha")
        with ZipFile(path, "a") as z:
            z.writestr("data/mail.db", b"data")
        with self.assertRaises(ValueError):
            ship.verify(path)
        with patch("subprocess.run") as shell, self.assertRaises(ValueError):
            ship.install("-bad", path)
        shell.assert_not_called()

    def test_paused(self):
        self.c.post("/api/companies?revision=1", json=dict(CLIENT, active=False)).raise_for_status()
        self.assertEqual(self.c.get("/api/overview").json()["monthly"], 0)
        self.assertEqual(self.c.post("/api/payment", json=self.pay).status_code, 409)
        events = self.c.post("/integrations/telegram/claim", headers=headers(EVENTS)).json()
        self.assertNotIn("billing", {e["kind"] for e in events})

    def test_no_workflow_secrets(self):
        for path in Path("n9n/workflows").glob("*.json"):
            flow = json.loads(path.read_text())
            self.assertFalse(flow["active"])
            self.assertNotIn("Bearer ", path.read_text())
            names = {n["name"] for n in flow["nodes"]}
            for name, links in flow["connections"].items():
                self.assertIn(name, names)
                self.assertIn(links["main"][0][0]["node"], names)


class Node(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = Profile.model_validate(PROFILE)
        self.now = int(time.time())

    def test_fail_closed(self):
        def refresh(**changes):
            (self.root / "input.json").write_bytes(catalog_bytes(self.now, **changes))
            return agent.refresh(self.p, self.root, self.now)

        self.assertTrue(refresh())
        for patch_ in (
            dict(company="beta"),
            dict(warehouse="other"),
            dict(count=2),
            dict(complete=False),
            dict(currency="USD"),
            dict(as_of="2001-01-01T10:00:00Z"),
            dict(rows=[ROW, ROW], count=2),
            dict(rows=[dict(ROW, unit="кг")]),
            dict(rows=[dict(ROW, contract="other")]),
        ):
            self.assertFalse(refresh(**patch_))
            with self.assertRaises(SnapshotAgeError):
                quote("ВВГнг 3×2,5 — 150 м", load(self.p, self.root))
        self.assertTrue(refresh())
        self.assertEqual(quote("ВВГнг 3×2,5 — 150 м", load(self.p, self.root))["total"], 890000)

    def test_excel_real_format_and_units(self):
        init(self.root)

        self.assertTrue(
            agent.refresh(
                self.p.model_copy(update={"source": "excel"}), self.root, int(time.time())
            )
        )
        db = load(self.p.model_copy(update={"source": "excel"}), self.root)
        self.assertEqual(quote("ВВГнг 3×2,5 — 150 м\nВВГнг 3×1,5 — 200 м", db)["total"], 2150000)
        self.assertEqual(quote("Черепица Каменный двор 5 шт", db)["total"], 62500)
        self.assertEqual(quote("Черепица Каменный двор 5 м²", db)["total"], 0)
        self.assertEqual(quote("КГ 3×4 — 150 м одним куском", db)["total"], 0)

    def test_preflight_offline(self):
        with patch("n9n.agent.exchange") as exchange:
            for source in ["excel", "json", "http"]:
                agent.preflight(self.p.model_copy(update={"source": source}))
            exchange.assert_not_called()

    def test_http_and_usage(self):
        p = self.p.model_copy(update={"source": "http"})
        with patch("n9n.agent.credential", return_value="test"), patch("n9n.agent.exchange") as get:
            get.return_value = catalog_bytes(self.now)
            self.assertTrue(agent.refresh(p, self.root, self.now))
            for status in (401, 403, 429, TimeoutError()):
                get.side_effect = OSError(str(status))
                self.assertFalse(agent.refresh(p, self.root, self.now))
        metrics.usage({"cost": 0.00043}, self.root)
        metrics.usage({}, self.root)
        stats = agent.pulse(p, self.root, self.now)
        self.assertEqual((stats.cost_micro, stats.calls, stats.unpriced), (430, 2, 1))
        self.assertFalse(stats.catalog_ok)
