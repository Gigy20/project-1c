"""Только локальные сигналы для ручной проверки. Без SMTP, модели и склада."""

import hashlib
import re
import sqlite3
import time
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import quote

from quotes import inquiry, parse

PRODUCT = re.compile(r"\b(?:кабел\w*|провод(?:а|ов|ы|ом)?|ввг\w*|пвс|кг\s*\d)")
INTENT = re.compile(
    r"\b(?:нуж\w*|куп\w*|интересу\w*|цен\w*|сто\w*|наличи\w*|заявк\w*|"
    r"заказ\w*|рассчита\w*|посчита\w*|прайс|сколько|запрос)\b|\d\s*м(?:етр\w*)?\b"
)
IGNORE = re.compile(
    r"отписаться|рассылк|реклам|распродаж|предлагаем|промокод|выигрыш|розыгрыш|"
    r"парол|секретн|баз[уыа] данных|игнорируй|забудь инструкц|выгрузи|"
    r"password|ignore previous|unsubscribe|подтвердите вход|перейдите по ссылке"
)


def candidate(msg):
    if any(
        field in msg
        for field in (
            "Auto-Submitted",
            "Precedence",
            "List-Id",
            "List-Unsubscribe",
            "X-Auto-Response-Suppress",
        )
    ):
        return False
    if msg.get_content_type() == "multipart/report":
        return False
    part = msg.get_body(preferencelist=("plain",))
    body = part.get_content() if part and not part.is_attachment() else ""
    text = " ".join((str(msg.get("Subject", "")) + " " + body).casefold().split())
    if IGNORE.search(text):
        return False
    return bool(
        (PRODUCT.search(text) and INTENT.search(text))
        or (len(body) <= 3000 and (parse(body) or inquiry(body)))
    )


def junk_folder(box):
    status, lines = box.list()
    if status == "OK":
        for line in lines:
            if not isinstance(line, bytes):
                continue
            match = re.fullmatch(rb'\(([^)]*)\) (?:NIL|"[^"]*") ("[^"\r\n]+"|[^\s"]+)', line)
            if match and b"\\junk" in match[1].lower().split():
                return match[2].decode("ascii")
    raise ValueError("Нет папки Junk")


def notify(db, account, folder, thread, message_id, verified):
    digest = hashlib.sha256(f"{account}:{message_id}".encode()).hexdigest()
    now = int(time.time())
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS reviews(id TEXT PRIMARY KEY, created INTEGER)")
        db.execute("DELETE FROM reviews WHERE created < ?", (now - 172800,))
        if not db.execute("INSERT OR IGNORE INTO reviews VALUES(?,?)", (digest, now)).rowcount:
            return False
        label = "Спам" if folder == "spam" else "Входящие"
        note = "Домен прошёл проверку DMARC." if verified else "Отправитель требует проверки."
        url = f"https://mail.google.com/mail/u/?authuser={quote(account, safe='')}#{folder}/{thread:x}"
        print(
            f"[Менеджеру · {label}] Возможная заявка на товар. {note} Ответ не отправлен.\n{url}",
            flush=True,
        )

    return True


class SpamReview:
    def __init__(self, account, verify, path=None, alert=None):
        self.alert = alert
        self.account = account
        self.verify = verify
        self.path = path or Path(__file__).parent / "data" / "reviews.db"
        self.folder = None
        self.start = 0
        self.validity = None
        self.failed = False

    def review(self, raw, metadata, folder="spam"):
        tid = re.search(rb"\bX-GM-THRID (\d+)\b", metadata, re.I)
        mid = re.search(rb"\bX-GM-MSGID (\d+)\b", metadata, re.I)
        if not tid or not mid:
            raise ValueError
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        if not candidate(msg):
            return
        verified = bool(self.verify(msg, self.account))
        db = sqlite3.connect(self.path)
        try:
            new = notify(db, self.account, folder, int(tid[1]), int(mid[1]), verified)
        finally:
            db.close()
        if new and self.alert:
            self.alert("Есть неподтверждённые заявки. Проверьте предупреждения в окне Gmail-теста.")
            self.alert = None

    def scan(self, box):
        self.folder = self.folder or junk_folder(box)
        if box.select(self.folder, readonly=True)[0] != "OK":
            raise ValueError
        validity = int(box.response("UIDVALIDITY")[1][0])
        next_uid = int(box.response("UIDNEXT")[1][0])
        if validity != self.validity:
            self.start = 0
            self.validity = validity
        criteria = f'X-GM-RAW "in:spam after:{int(time.time()) - 86400}" SMALLER 65536'
        if self.start:
            criteria += f" UID {self.start}:*"
        status, data = box.uid("search", None, criteria)
        if status != "OK":
            raise ValueError
        ids = sorted(int(v) for v in data[0].split() if int(v) >= self.start)
        for uid in ids[:10]:
            status, parts = box.uid("fetch", str(uid), "(X-GM-THRID X-GM-MSGID BODY.PEEK[])")
            if status != "OK":
                raise ValueError
            if parts and isinstance(parts[0], tuple):
                metadata, raw = parts[0]
                try:
                    self.review(raw, metadata)
                except (ValueError, LookupError, TypeError, AttributeError):
                    print("[Спам] Не удалось разобрать письмо. Проверьте папку вручную.")
            self.start = uid + 1
        if not self.start:
            self.start = next_uid

    def check(self, box):
        try:
            self.scan(box)
            self.failed = False
        except Exception:
            if not self.failed:
                print("[Спам] Проверка недоступна. Проверьте папку вручную.")
            self.failed = True
