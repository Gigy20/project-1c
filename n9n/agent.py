"""Outbound-only VPS agent. Timers never start or stop mail."""

import argparse
import json
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from monitor import NoRedirect
from quotes import manager_contact, quote
from sources import ROOT
from vps_credentials import credential

from . import catalog, example, metrics
from .schema import Profile, Pulse


def exchange(url: str, token: str, payload: bytes | None = None) -> bytes:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username
        or parts.fragment
        or parts.query
    ):
        raise ValueError
    req = Request(
        url,
        data=payload,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    with build_opener(NoRedirect()).open(req, timeout=15) as res:
        if res.status != 200:
            raise ValueError
        return res.read((catalog.MAX_BYTES if payload is None else 1024) + 1)


def refresh(profile: Profile, folder: Path, now: int) -> bool:
    flag = folder / "sync.failed"
    try:
        if profile.source == "http":
            body = exchange(credential("catalog-url"), credential("catalog-token"))
            catalog.publish(folder, profile, body, now)
        elif profile.source == "json":
            with (folder / "input.json").open("rb") as f:
                catalog.publish(folder, profile, f.read(catalog.MAX_BYTES + 1), now)
        flag.unlink(missing_ok=True)
        catalog.load(profile, folder)
        return True
    except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error, SystemExit):
        flag.touch()
        print("Проверьте источник. Расчёт приостановлен.")
        return False


def pulse(profile: Profile, folder: Path, now: int) -> Pulse:
    stamp = folder / "backup.ok"
    return Pulse(
        code=profile.code,
        at=now,
        disk_free_mb=shutil.disk_usage(folder).free // 1048576,
        backup=int(stamp.stat().st_mtime) if stamp.is_file() else 0,
        **metrics.report(folder, now),
        **catalog.status(profile, folder),
    )


def preflight(p: Profile) -> None:
    """Check the selected format, index and price calculation in a private temp folder."""
    print("Профиль", p.code, p.source, p.warehouse, "· адрес центра", p.hub)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        example.generate(folder, p)
        if p.source == "excel":
            (folder / "example.xlsx").rename(folder / "stock.xlsx")
        else:
            catalog.publish(
                folder, p, (folder / "example-stock.json").read_bytes(), int(time.time())
            )
        result = quote("ВВГнг 3×2,5 — 150 м", catalog.load(p, folder))
        if result["total"] != 890000:
            raise ValueError
        print(
            "Тест на вымышленных данных пройден · 100 м за 8 900 ₽. Внешние системы не подключались."
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "sync", "tick", "preview", "setup"])
    parser.add_argument("body", nargs="?")
    args = parser.parse_args()
    p = Profile.model_validate_json(Path("company.json").read_bytes())
    if args.action == "check":
        preflight(p)
        return
    if args.action == "setup":
        Path(".env.manager").write_text(p.manager + "\n")
        manager_contact()
        unit = (
            Path("deploy/metrazh-mail.service")
            .read_text()
            .replace("--source excel", "--source " + catalog.source(p))
        )
        if not p.ai:
            unit = "\n".join(
                line
                for line in unit.splitlines()
                if not line.startswith("LoadCredentialEncrypted=openrouter:")
            ).replace(" --gemini", "")
        Path("mail.service").write_text(
            unit.replace("[Service]", "[Service]\nEnvironment=METRAZH_NODE=1")
        )
        return
    if args.action == "preview":
        print(quote(args.body or "", catalog.load(p, ROOT))["answer"])
        return
    ROOT.mkdir(exist_ok=True, mode=0o700)
    ok = refresh(p, ROOT, int(time.time()))
    if args.action == "tick":
        data = pulse(p, ROOT, int(time.time()))
        response = exchange(
            p.hub + "/agent/pulse", credential("agent"), data.model_dump_json().encode()
        )
        if json.loads(response).get("ok") is not True:
            raise ValueError
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error):
        raise SystemExit("Проверьте профиль, каталог, часы, ключ узла и доступ к центру.") from None
