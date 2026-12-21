"""Тест Gmail с раздельными диалогами и ручным подтверждением отправки."""

import argparse
import getpass
import imaplib
import re
import smtplib
import sqlite3
import ssl
import time
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import make_msgid
from pathlib import Path
from urllib.parse import quote as urlquote

from dialogue import Dialogue
from gemini import clarify
from options import fresh_text, request_specs
from quotes import MANAGER, quote
from reservations import Book, Line, StockConflict, manage, staff_approval
from services import setup
from sources import ROOT, SnapshotAgeError, init, snapshot
from spam_review import SpamReview


def address(value):
    value = value.strip().strip("\u200b\ufeff").strip().lower()
    if not re.fullmatch(r"[a-z0-9.]{3,64}@gmail\.com", value):
        raise ValueError("Нужен адрес Gmail")
    return value


def sender(msg, account):
    for key in ("From", "To"):
        if len(msg.get_all(key, [])) != 1 or msg[key].defects or len(msg[key].addresses) != 1:
            return None
    if msg["To"].addresses[0].addr_spec.lower() != account:
        return None
    origin = msg["From"].addresses[0]
    domain = origin.domain.lower()
    local = origin.username
    if not origin.addr_spec.isascii() or not local or "." not in domain:
        return None
    if domain in ("gmail.com", "googlemail.com") and local.lower().split("+")[0].replace(
        ".", ""
    ) == account.split("@")[0].replace(".", ""):
        return None
    if len(msg.get_all("Authentication-Results", [])) != 1:
        return None
    auth = " ".join(str(msg["Authentication-Results"]).lower().split())
    if not auth.startswith("mx.google.com;") or not re.search(
        rf";\s*dmarc=pass\b[^;]*\bheader\.from={re.escape(domain)}(?=\s|;|$)", auth
    ):
        return None
    return origin.addr_spec


def extract(raw, account, pending=None):
    return extract_message(BytesParser(policy=policy.default).parsebytes(raw), account, pending)


def extract_message(msg, account, pending):
    if msg.defects or any(
        k in msg
        for k in (
            "Reply-To",
            "List-Id",
            "List-Unsubscribe",
            "X-Auto-Response-Suppress",
            "Auto-Submitted",
            "Precedence",
            "Cc",
            "Resent-From",
        )
    ):
        return None
    buyer = sender(msg, account)
    if pending:
        expected, parent = pending
        if buyer != expected or msg.get_all("In-Reply-To", []) != [parent]:
            return None
    elif "In-Reply-To" in msg or "References" in msg:
        return None
    if not buyer:
        return None
    if len(msg.get_all("Subject", [])) > 1 or len(msg.get_all("Message-ID", [])) != 1:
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
    subject = " ".join(str(msg.get("Subject", "")).split())
    if not subject.isprintable() or not 1 <= len(subject) <= 200:
        subject = "Ответ на запрос"
    return buyer, subject, key, body


def inbox(box):
    if box.select("INBOX", readonly=True)[0] != "OK":
        raise RuntimeError
    return int(box.response("UIDVALIDITY")[1][0])


@dataclass
class Conversation:
    number: int
    account: str
    buyer: str
    dialog: Dialogue = field(default_factory=Dialogue)
    references: list[str] = field(default_factory=list)


@dataclass
class Mailbox:
    """One instance per logged-in supplier. Only replies to our latest sent ID resume a case."""

    account: str
    validity: int | None = None
    cursor: int = 0
    count: int = 0
    waiting: dict[str, Conversation] = field(default_factory=dict)
    seen: set[tuple[str, str]] = field(default_factory=set)
    review: SpamReview | None = None

    def receive(self, raw):
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        parent = str(msg.get("In-Reply-To", ""))
        thread = self.waiting.get(parent)
        pending = (thread.buyer, parent) if thread else None
        mail = extract_message(msg, self.account, pending)
        if not mail:
            if thread:
                print("[Менеджеру] Ответ не прошёл проверки. Проверьте цепочку в Gmail.")
            return None
        buyer, _, key, _ = mail
        if (buyer, key) in self.seen or key in self.waiting:
            print("Повторный идентификатор письма. Пропускаю.")
            return None
        self.seen.add((buyer, key))
        if thread:
            del self.waiting[parent]
        else:
            self.count += 1
            thread = Conversation(self.count, self.account, buyer)
        return mail, thread

    def sent(self, thread, msg):
        if (
            thread.account != self.account
            or msg["From"] != self.account
            or msg["To"] != thread.buyer
        ):
            raise ValueError
        if (
            thread.dialog.facts or thread.dialog.cart.choices or thread.dialog.cart.code
        ) and not thread.dialog.closed:
            key = str(msg["Message-ID"])
            if key in self.waiting:
                raise ValueError
            thread.references.append(key)
            self.waiting[key] = thread


def wait_for_mail(box, account, mailbox=None, notify=None):
    mailbox = mailbox or Mailbox(account)
    if mailbox.account != account:
        raise ValueError
    validity = inbox(box)
    if mailbox.review is None:
        mailbox.review = SpamReview(account, sender, alert=notify)
    review = mailbox.review
    if mailbox.validity is None:
        mailbox.validity = validity
        mailbox.cursor = int(box.response("UIDNEXT")[1][0])
        print(
            f"Отправьте новое письмо с другого адреса на {account}. Тема любая, можно оставить пустой. Проверяю также «Спам» за сутки.",
            flush=True,
        )
    elif validity != mailbox.validity:
        raise RuntimeError("UIDVALIDITY")
    else:
        print(
            f"Жду новые заявки и ответы 10 минут. Открытых диалогов — {len(mailbox.waiting)}.",
            flush=True,
        )
    until = time.monotonic() + 600
    while time.monotonic() < until:
        review.check(box)
        # Даже после сбоя проверки спама читаем заявки только из заново открытых входящих.
        if inbox(box) != validity:
            raise RuntimeError
        query = f"UID {mailbox.cursor}:* SMALLER 65536"
        code, ids = box.uid("search", None, query)
        if code != "OK":
            raise RuntimeError
        for uid in sorted(map(int, ids[0].split())):
            if uid < mailbox.cursor:
                continue
            code, data = box.uid("fetch", str(uid), "(X-GM-THRID X-GM-MSGID BODY.PEEK[])")
            if code != "OK" or not data or not isinstance(data[0], tuple):
                raise RuntimeError
            mailbox.cursor = uid + 1
            result = mailbox.receive(data[0][1])
            if result:
                return result
            review.review(data[0][1], data[0][0], "inbox")
        time.sleep(10)
    return None


def response(
    account,
    buyer,
    subject,
    key,
    body,
    source,
    router_key="",
    previous=None,
    dialog=None,
    *,
    book=None,
    root=None,
    read_stock=None,
):
    msg = EmailMessage()
    msg["From"] = account
    msg["To"] = buyer
    msg["Subject"] = subject if subject.lower().startswith("re:") else "Re: " + subject
    msg["Message-ID"] = make_msgid(domain="gmail.com")
    msg["In-Reply-To"] = key
    msg["References"] = key
    msg["Auto-Submitted"] = "auto-replied"
    state = dialog or Dialogue(previous)
    if book:
        text = " ".join(fresh_text(body).lower().replace("ё", "е").split())
        action = state.cart.process(book, buyer, root, text)
        if action:
            print("[Учебный склад] " + action.splitlines()[0])
            msg.set_content("ТЕСТ · Учебный склад.\n\n" + action)
            return msg
    load = book.available if book else read_stock or (lambda: snapshot(source))
    if state.facts is not None:
        answer = state.follow(body, load(), router_key)
    elif state.cart.choices:
        answer = "Для подтверждения ответьте «Подтверждаю заказ». Если нужен другой товар, пришлите новую заявку."
    else:
        state.facts = request_specs(body)
        answer = state.offer(load()) if state.facts and state.facts.section else None
    if answer:
        if book and state.history and state.history[-1][0] == "price" and not state.closed:
            answer += state.cart.instruction()
        msg.set_content("ТЕСТ · Вымышленные данные. Не является офертой.\n\n" + answer)
        return msg
    msg.set_content(initial_quote(body, load, state, router_key, book))
    return msg


def initial_quote(body, load, state, router_key, book):
    facts = state.facts
    result = quote(body, load)
    lines = result["lines"]
    if book and lines and all(row["qty"] == row["want"] for row in lines):
        state.cart.choices = (
            tuple(Line(row["name"], row["want"], row["price"], row["single"]) for row in lines),
        )
        result["answer"] += state.cart.instruction()
    if facts and result["status"] == "К менеджеру":
        material = {"медь": "медный ", "алюминий": "алюминиевый ", "": ""}[facts.material]
        result["answer"] = (
            f"Здравствуйте! Правильно понимаю, вам нужен {material}кабель длиной {facts.meters} м (число жил — {facts.cores})? Уточните, пожалуйста, сечение каждой жилы в мм²."
        )
    if router_key and not result["lines"]:
        result["answer"] = clarify(
            body, router_key, result["answer"], on_section_question=state.remember_section_question
        )
    elif router_key:
        print("Точная позиция найдена локально. Запрос к Gemini не нужен.")
    header = (
        "ТЕСТ · Коммерческое предложение на вымышленных данных. Не является офертой.\n\n"
        if result["lines"]
        else "ТЕСТ\n\n"
    )
    return header + result["answer"]


def supplier(path=None):
    if path is None:
        path = Path(__file__).with_name(".env.supplier")
    if path.exists():
        return address(path.read_text(encoding="utf-8-sig"))
    return address(input("Тестовый Gmail поставщика: "))


def check_stock(source):
    try:
        init()
        if source == "excel":
            snapshot("excel")
            print("Тестовая таблица Excel загружена.")
    except SnapshotAgeError as exc:
        raise SystemExit(f"[Excel] {exc}") from None
    except PermissionError:
        raise SystemExit("[Склад] Закройте Excel и проверьте доступ к папке data.") from None
    except Exception:
        raise SystemExit(
            "[Склад] Ошибка создания базы или чтения таблицы. Распакуйте архив в новую папку."
        ) from None


def app_password():
    password = "".join(getpass.getpass("Пароль приложения Google (скрыт): ").split())
    if not re.fullmatch("[a-zA-Z0-9]{16}", password):
        raise SystemExit(
            "[Пароль] Введите 16 символов пароля приложения Google. Проверьте английскую раскладку."
        )
    return password


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=["onec", "excel", "bitrix", "export"], default="onec")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send-once", action="store_true", help="Разрешить один тестовый ответ")
    mode.add_argument("--dialog", action="store_true", help="Подтверждать каждый ответ в цепочке")
    mode.add_argument(
        "--reserves", action="store_true", help="Управлять тестовыми резервами локально"
    )
    parser.add_argument("--gemini", action="store_true")
    parser.add_argument("--telegram", action="store_true")
    parser.add_argument("--check-services", action="store_true")
    parser.add_argument("--telegram-only", action="store_true")
    args = parser.parse_args()
    if args.telegram_only:
        print(
            "Проверка Telegram без Gmail и OpenRouter. Бот отправит одно тестовое сообщение в привязанный личный чат."
        )
        setup(telegram=True, gemini=False, probe=True)
        return
    if args.check_services:
        print(
            "Проверка без Gmail. С ключом OpenRouter будет один платный запрос к Gemini на вымышленных данных."
        )
        setup(telegram=True, gemini=True, probe=True)
        return
    if not args.reserves:
        check_stock(args.source)
    try:
        account = supplier()
    except ValueError:
        raise SystemExit(
            "[Адрес] Укажите только адрес поставщика вида name@gmail.com. Проверьте также .env.supplier, если он есть."
        ) from None
    print(f"Ящик для входящих и ответов: {account}")
    if args.reserves:
        manage(Book(ROOT, account, args.source, lambda: snapshot(args.source)))
        return
    password = app_password()
    router_key, notify = setup(args.telegram, args.gemini)
    try:
        run_mail(args, account, password, router_key, notify)
    except Exception:
        if notify:
            notify(
                "Ошибка во время проверки Gmail. Проверьте окно программы и папку «Отправленные» перед повтором."
            )
        raise


def preview_notice(notify, args, msg, dialog, account, key):
    if notify:
        if dialog.closed or MANAGER in msg.get_content():
            notify("Нужна ручная проверка заявки. Откройте Gmail и окно программы.")
        elif args.dialog or args.send_once:
            notify("Подготовлен ответ. Проверьте его и подтвердите отправку на компьютере.")
        else:
            notify("Подготовлен текст для просмотра. Отправка отключена.")
    if dialog.closed or MANAGER in msg.get_content():
        print("Открыть письмо для ручной проверки в Gmail")
        print(
            f"https://mail.google.com/mail/u/?authuser={urlquote(account, safe='')}#search/rfc822msgid%3A{urlquote(key[1:-1], safe='')}"
        )


def run_mail(args, account, password, router_key, notify):
    print("Подключаюсь к Gmail…")
    ctx = ssl.create_default_context()
    with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ctx, timeout=20) as box:
        box.login(account, password)
        handle_inbox(box, ctx, args, account, password, router_key, notify)


def send_decision(dialog, notify, ledger, buyer):
    answer = (
        input("Проверьте тестовые адреса. «да» — отправить, Enter — пропустить, «стоп» — выйти. ")
        .strip()
        .lower()
    )
    if answer == "да":
        if dialog.cart.code and not ledger.lookup(buyer, dialog.cart.code)[0]:
            print(
                "Резерв больше не действует. Письмо не отправлено. Свяжитесь с покупателем вручную."
            )
            return "skip"
        return "send"
    print("Отправка письма отменена.")
    if dialog.cart.code:
        print(
            f"Проверьте резерв {dialog.cart.code} в Start-Reserves.cmd. Пропуск письма не отменяет резерв."
        )
    if notify:
        notify("Отправка отменена на компьютере.")
    return "stop" if answer == "стоп" else "skip"


def handle_inbox(box, ctx, args, account, password, router_key, notify):
    mailbox = Mailbox(account)
    ledger = Book(
        ROOT,
        account,
        args.source,
        lambda: snapshot(args.source),
        approve=lambda buyer, lines, requested: staff_approval(buyer, lines, requested, notify),
    )
    book = ledger if args.dialog else None
    if book:
        print(
            "Учебный резерв требует вашего одобрения. Покупатель может отменить свой резерв. Отправка письма подтверждается отдельно."
        )
    while True:
        result = wait_for_mail(box, account, mailbox, notify=notify)
        if result is None:
            print("За 10 минут подходящих писем не найдено.")
            if notify:
                notify("Ожидание писем завершено. Для новой проверки запустите Start-Gmail.cmd.")
            return
        (buyer, subject, key, body), thread = result
        if thread.account != account or thread.buyer != buyer:
            raise ValueError
        dialog = thread.dialog
        references = thread.references
        print(f"Заявка №{thread.number}. Проверяю письмо.")
        msg = response(
            account,
            buyer,
            subject,
            key,
            body,
            args.source,
            router_key,
            dialog=dialog,
            book=book,
            read_stock=ledger.available,
            root=references[0] if references else None,
        )
        preview_notice(notify, args, msg, dialog, account, key)
        references.append(key)
        msg.replace_header("References", " ".join(references[-16:]))
        if not (args.send_once or args.dialog):
            print("Только просмотр. Отправки нет.\n", msg.get_content())
            return
        print(
            f"Заявка №{thread.number}. Отправитель — {account}. Получатель — {buyer}\n{msg.get_content()}"
        )
        decision = send_decision(dialog, notify, ledger, buyer)
        if decision == "stop":
            return
        if decision == "skip":
            if args.dialog:
                continue
            return
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx, timeout=20) as smtp:
            smtp.login(account, password)
            smtp.send_message(msg, from_addr=account, to_addrs=[buyer])
        print("Gmail принял тестовый ответ.")
        if notify:
            notify("Gmail принял тестовый ответ.")
        if not args.dialog:
            return
        mailbox.sent(thread, msg)


if __name__ == "__main__":
    try:
        main()
    except imaplib.IMAP4.error:
        raise SystemExit(
            "Ошибка IMAP. Проверьте адрес Gmail, пароль приложения и доступ к IMAP."
        ) from None
    except smtplib.SMTPAuthenticationError:
        raise SystemExit("Gmail отклонил вход SMTP. Проверьте пароль приложения.") from None
    except SnapshotAgeError as exc:
        raise SystemExit(f"[Склад] {exc}") from None
    except sqlite3.Error:
        raise SystemExit(
            "Ошибка доступа к локальной базе. Проверьте резервы и отправленные письма до повтора."
        ) from None
    except StockConflict:
        raise SystemExit(
            "Остатки и резервы не согласуются. Проверьте склад и локальные резервы."
        ) from None
    except (TimeoutError, ConnectionError):
        raise SystemExit(
            "[Сеть] Связь с Gmail прервана. Перед повтором проверьте отправленные."
        ) from None
    except ValueError:
        raise SystemExit(
            "[Обработка] Ошибка данных при работе с Gmail. Перед повтором проверьте отправленные."
        ) from None
    except (Exception, KeyboardInterrupt):
        raise SystemExit(
            "Тест остановлен. Проверьте ящики, пароль приложения, склад и сеть. До повтора проверьте отправленные."
        ) from None
