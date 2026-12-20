"""Одноразовый тест двух собственных ящиков Gmail. Включается только вручную."""

import argparse
import getpass
import imaplib
import re
import secrets
import smtplib
import ssl
import time
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import make_msgid, parseaddr
from pathlib import Path

from quotes import quote
from sources import init, snapshot


def address(value):
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9.]{3,64}@gmail\.com", value):
        raise ValueError("Нужен адрес Gmail")
    return value


def extract(raw, account, buyer, subject):
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    if msg.defects or any(
        k in msg
        for k in (
            "Reply-To",
            "List-Id",
            "Auto-Submitted",
            "Precedence",
            "In-Reply-To",
            "References",
            "Cc",
            "Resent-From",
        )
    ):
        return None
    for key, expected in (("From", buyer), ("To", account)):
        if (
            len(msg.get_all(key, [])) != 1
            or len(msg[key].addresses) != 1
            or parseaddr(str(msg[key]))[1].lower() != expected
        ):
            return None
    if msg.get_all("Subject", []) != [subject] or len(msg.get_all("Message-ID", [])) != 1:
        return None
    auth = " ".join(str(msg.get("Authentication-Results", "")).lower().split())
    if not (
        auth.startswith("mx.google.com;")
        and re.search(r"\bdmarc=pass\b[^;]*\bheader\.from=gmail\.com(?:\s|;|$)", auth)
    ):
        return None
    if any(p.get_filename() or p.is_attachment() for p in msg.walk()):
        return None
    part = msg.get_body(preferencelist=("plain",))
    if not part:
        return None
    body = part.get_content().strip()
    key = str(msg["Message-ID"])
    if not re.fullmatch(r"<[^<>\s]{1,200}>", key) or not 1 <= len(body) <= 3000:
        return None
    return key, body


def wait_for_mail(box, account, buyer, subject):
    if box.select("INBOX", readonly=True)[0] != "OK":
        raise RuntimeError
    start = int(box.response("UIDNEXT")[1][0])
    print(f"Отправьте новое письмо с {buyer} на {account}. Тема ровно такая: {subject}", flush=True)
    until = time.monotonic() + 600
    while time.monotonic() < until:
        code, ids = box.uid(
            "search", None, f'UID {start}:* FROM "{buyer}" SUBJECT "{subject}" SMALLER 65536'
        )
        if code != "OK":
            raise RuntimeError
        for uid in ids[0].split():
            if int(uid) < start:
                continue
            code, data = box.uid("fetch", uid.decode(), "(BODY.PEEK[])")
            if code != "OK" or not data or not isinstance(data[0], tuple):
                raise RuntimeError
            result = extract(data[0][1], account, buyer, subject)
            if result:
                return result
            start = int(uid) + 1
        time.sleep(10)
    return None


def response(account, buyer, subject, key, body, source):
    msg = EmailMessage()
    msg["From"] = account
    msg["To"] = buyer
    msg["Subject"] = "Re: " + subject
    msg["Message-ID"] = make_msgid()
    msg["In-Reply-To"] = key
    msg["References"] = key
    msg["Auto-Submitted"] = "auto-replied"
    result = quote(body, snapshot(source))
    msg.set_content(
        "ТЕСТ · Коммерческое предложение на вымышленных данных. Не является офертой.\n\n"
        + result["answer"]
    )
    return msg


def supplier(path=None):
    if path is None:
        path = Path(__file__).with_name(".env.supplier")
    if path.exists():
        return address(path.read_text(encoding="utf-8-sig"))
    return address(input("Тестовый Gmail поставщика: "))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=["onec", "excel", "bitrix", "export"], default="onec")
    parser.add_argument("--send-once", action="store_true", help="Разрешить один тестовый ответ")
    args = parser.parse_args()
    init()
    account = supplier()
    print(f"Ящик для входящих и ответов: {account}")
    buyer = address(input("Ваш второй Gmail покупателя: "))
    if buyer.replace(".", "") == account.replace(".", ""):
        raise ValueError
    subject = "TEST-" + secrets.token_hex(6)
    if args.send_once and input(f"Разрешить один ответ на {buyer}? Введите ДА: ") != "ДА":
        return
    password = getpass.getpass("Пароль приложения поставщика (скрыт): ").replace(" ", "")
    ctx = ssl.create_default_context()
    with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ctx, timeout=20) as box:
        box.login(account, password)
        result = wait_for_mail(box, account, buyer, subject)
    if result is None:
        print("За 10 минут подходящих писем не найдено.")
        return
    msg = response(account, buyer, subject, *result, args.source)
    if not args.send_once:
        print("Только просмотр. Отправки нет.\n", msg.get_content())
        return
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx, timeout=20) as smtp:
        smtp.login(account, password)
        smtp.send_message(msg, from_addr=account, to_addrs=[buyer])
    print("Gmail принял тестовый ответ.")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        raise SystemExit(
            "Тест остановлен. Проверьте ящики, пароль приложения, склад и сеть. До повтора проверьте отправленные."
        ) from None
