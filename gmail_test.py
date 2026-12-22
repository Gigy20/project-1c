"""Gmail demo. Interactive approval by default, unattended test service by explicit opt-in."""

import argparse
import getpass
import imaplib
import re
import smtplib
import socket
import sqlite3
import ssl
import time
from collections.abc import Callable
from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import make_msgid
from pathlib import Path
from urllib.parse import quote as urlquote

from pydantic import TypeAdapter

from catalog import INTERVAL, snapshot, watching
from dialogue import Dialogue
from gemini import active_queue, clarify
from mail_queue import Duplicate, Journal, Retry, Throttled, backoff
from n9n.metrics import queue
from options import fresh_text, request_specs
from quotes import MANAGER, quote
from reservations import Book, Line, StockConflict, manage, staff_approval
from services import setup
from sources import ROOT, SnapshotAgeError, init
from spam_review import SpamReview, candidate
from vps_credentials import CONFIG_ERROR, ServiceKey, credential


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


class InboxUnavailable(RuntimeError):
    """Stop reading until the intended folder has been selected again."""


def inbox(box):
    if box.select("INBOX", readonly=True)[0] != "OK":
        raise InboxUnavailable("inbox")
    return int(box.response("UIDVALIDITY")[1][0])


@dataclass
class Conversation:
    number: int
    account: str
    buyer: str
    dialog: Dialogue = field(default_factory=Dialogue)
    references: list[str] = field(default_factory=list)


# Retain the state needed for the next turn, excluding the subject, body and addresses.
STATE = TypeAdapter(tuple[int, Dialogue, list[str]])


def save_context(thread, msg):
    d = thread.dialog
    if not d.keeps_context:
        return None
    ids = thread.references
    return STATE.dump_json((thread.number, d, [ids[0], *ids[1:][-14:], str(msg["Message-ID"])]))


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
    journal: Journal | None = None
    automatic: bool = False
    report: Callable | None = None

    def resume(self, msg, parent):
        if not self.journal:
            return self.waiting.get(parent)
        if not parent:
            return None
        buyer = sender(msg, self.account)
        if buyer and (data := self.journal.context(parent, buyer)):
            number, dialog, refs = STATE.validate_json(data)
            return Conversation(number, self.account, buyer, dialog, refs)
        return None

    def receive(self, raw, metadata=b""):
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        parent = str(msg.get("In-Reply-To", ""))
        thread = self.resume(msg, parent)
        pending = (thread.buyer, parent) if thread else None
        mail = extract_message(msg, self.account, pending)
        if not mail:
            if thread:
                print("[Менеджеру] Ответ не прошёл проверки. Проверьте цепочку в Gmail.")
            return None
        buyer, _, key, _ = mail
        if self.journal and self.journal.uid:
            if self.automatic and not thread and not candidate(msg):
                return None
            manual = thread is not None and thread.dialog.partial_offer
            if not self.journal.claim(mail, parent, metadata, manual=manual):
                return None
            return mail, thread or Conversation(self.journal.uid, self.account, buyer)
        if (buyer, key) in self.seen or key in self.waiting:
            print("Повторный идентификатор письма. Пропускаю.")
            return None
        self.seen.add((buyer, key))
        if thread:
            if not thread.dialog.partial_offer:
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
        if thread.dialog.keeps_context:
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
        if mailbox.journal:
            mailbox.cursor = mailbox.journal.start(validity, mailbox.cursor)
            mailbox.journal.reconcile(box)
        if mailbox.report:
            mailbox.report(
                gmail="Приём включён", event="Отправьте новое тестовое письмо с другого адреса"
            )
        if mailbox.automatic:
            print("Тестовая служба готова. Автоответы включены.")
        else:
            print(
                f"Отправьте новое письмо с другого адреса на {account}. Тема любая, можно оставить пустой. Проверяю также «Спам» за сутки.",
                flush=True,
            )
    elif validity != mailbox.validity:
        raise RuntimeError("UIDVALIDITY")
    else:
        print("Проверяю очередь и новые письма.", flush=True)
    until = time.monotonic() + 600
    while time.monotonic() < until:
        review.check(box)
        # Даже после сбоя проверки спама читаем заявки только из заново открытых входящих.
        if inbox(box) != validity:
            raise RuntimeError
        result = poll(box, mailbox, review)
        if mailbox.automatic:
            queue(mailbox.journal)
        if result:
            return result
        time.sleep(10)
    return None


def poll(box, mailbox, review):
    journal = mailbox.journal
    if journal:
        # Не загружать повторно всю очередь, пока отправка ограничена.
        try:
            journal.rate("smtp", 20, reserve=False)
        except Throttled:
            return None
    if journal and journal.ready():
        return fetch_ready(box, mailbox, review)
    query = f"UID {mailbox.cursor}:* SMALLER 65536"
    code, ids = box.uid("search", None, query)
    if code != "OK":
        raise imaplib.IMAP4.abort("search")
    batch = sorted(i for i in map(int, ids[0].split()) if i >= mailbox.cursor)[:100]
    if journal:
        if journal.single:
            batch = batch[:1]
        journal.enqueue(batch)
        if batch:
            mailbox.cursor = batch[-1] + 1
        journal.ready()
        return fetch_ready(box, mailbox, review)
    for uid in batch:
        mailbox.cursor = uid + 1
        result = fetch_one(box, mailbox, review, uid)
        if result:
            return result
    return None


def fetch_ready(box, mailbox, review):
    journal = mailbox.journal
    for _ in range(25):
        if not journal.uid:
            break
        try:
            result = fetch_one(box, mailbox, review, journal.uid)
            if result:
                return result
            journal.finish("ignored")
        except Duplicate:
            journal.finish("ignored")
        except Throttled as exc:
            journal.delay(exc)
        except (ValueError, LookupError, RecursionError):
            print(f"[Менеджеру] Не удалось разобрать письмо UID {journal.uid}.")
            journal.finish("review")
        journal.ready()
    return None


def fetch_one(box, mailbox, review, uid):
    code, data = box.uid("fetch", str(uid), "(X-GM-THRID X-GM-MSGID INTERNALDATE BODY.PEEK[])")
    if code != "OK":
        raise imaplib.IMAP4.abort("fetch")
    if not data or not isinstance(data[0], tuple):
        raise ValueError("UID больше недоступен")
    meta, raw = data[0]
    result = mailbox.receive(raw, meta)
    if not result:
        review.review(raw, meta, "inbox")
    return result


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
    if state.product_question:
        body = fresh_text(body)
    result = quote(body, load, router_key=router_key)
    state.product_question = result.get("product_question", False)
    lines = result["lines"]
    state.partial_offer = result.get("partial", False)
    if book and result["total"] and not state.partial_offer:
        state.cart.choices = (
            tuple(
                Line(row["name"], row["want"], row["price"], row["single"], row["unit"], row["sku"])
                for row in lines
            ),
        )
        result["answer"] += state.cart.instruction()
    if facts and result["status"] == "К менеджеру":
        material = {"медь": "медный ", "алюминий": "алюминиевый ", "": ""}[facts.material]
        result["answer"] = (
            f"Здравствуйте! Правильно понимаю, вам нужен {material}кабель длиной {facts.meters} м (число жил — {facts.cores})? Уточните, пожалуйста, сечение каждой жилы в мм²."
        )
    if router_key and not result["lines"] and not state.product_question:
        result["answer"] = clarify(
            body, router_key, result["answer"], on_section_question=state.remember_section_question
        )
    elif router_key and lines:
        print("Цена и доступное количество рассчитаны локально.")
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


def check_stock(source, *, seed_excel=True):
    try:
        init(seed_excel=seed_excel)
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


def check_config(gemini):
    _, _, key = service_credentials(gemini)
    if isinstance(key, ServiceKey):
        try:
            key.authorization()
        except Retry as exc:
            raise SystemExit(str(exc)) from None
    print("Настройки проверены. Вход в Gmail и отправка не выполнялись.")


def warehouse_watch(source):
    return watching(ROOT, [source]) if source in INTERVAL else nullcontext()


def progress(args, **values):
    if report := getattr(args, "report", None):
        report(**values)


def main(argv=None, *, report=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=["onec", "excel", "bitrix", "export"], default="onec")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send-once", action="store_true", help="Разрешить один тестовый ответ")
    mode.add_argument("--dialog", action="store_true", help="Подтверждать каждый ответ в цепочке")
    mode.add_argument(
        "--reserves", action="store_true", help="Управлять тестовыми резервами локально"
    )
    mode.add_argument(
        "--service",
        action="store_true",
        help="Автоответы в выделенном тестовом ящике, без резервов",
    )
    parser.add_argument(
        "--continuous", action="store_true", help="Продолжать опрос после десяти минут ожидания"
    )
    mode.add_argument(
        "--check-config",
        action="store_true",
        help="Проверить настройки службы без входа в Gmail и без отправки писем",
    )
    parser.add_argument("--gemini", action="store_true")
    parser.add_argument("--telegram", action="store_true")
    parser.add_argument("--check-services", action="store_true")
    parser.add_argument("--telegram-only", action="store_true")
    args = parser.parse_args(argv)
    args.report = report
    if args.check_config:
        check_config(args.gemini)
        return
    if args.service:
        args.continuous = True
        args.dialog = True
        if args.telegram or args.telegram_only or args.check_services:
            parser.error("Служба работает без интерактивной настройки.")
        account, password, key = service_credentials(args.gemini)
        init(seed_excel=False)
        with warehouse_watch(args.source):
            run_mail(args, account, password, key, None)
        return
    if args.continuous and not args.dialog:
        parser.error("--continuous требует --dialog")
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
        check_stock(args.source, seed_excel=report is None)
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
    progress(
        args,
        router="Ключ принят" if router_key else "Без ключа",
        telegram="Тест принят" if notify else "Не подключён",
        event="Ждите приглашения отправить письмо в окне Start-All",
    )
    try:
        with warehouse_watch(args.source):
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
        review_link(account, key)


def review_link(account, key):
    print("Открыть письмо для ручной проверки в Gmail")
    print(
        f"https://mail.google.com/mail/u/?authuser={urlquote(account, safe='')}#search/rfc822msgid%3A{urlquote(key[1:-1], safe='')}"
    )


def service_credentials(gemini):
    account = address(credential("supplier"))
    password = credential("gmail-password").replace(" ", "")
    if not re.fullmatch("[a-zA-Z0-9]{16}", password):
        raise SystemExit(CONFIG_ERROR)
    key = ServiceKey(credential("openrouter")) if gemini else ""
    return account, password, key


def run_mail(args, account, password, router_key, notify):
    ctx = ssl.create_default_context()
    storage = (
        closing(Journal(ROOT, account, args.source, args.service, single=args.send_once))
        if args.dialog or args.send_once
        else nullcontext()
    )
    with storage as journal:
        failures = 0
        while True:
            try:
                progress(args, gmail="Подключение…")
                print("Подключаюсь к Gmail…")
                with imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=ctx, timeout=20) as box:
                    box.login(account, password)
                    progress(args, gmail="Вход выполнен")
                    action = handle_inbox(
                        box, ctx, args, account, password, router_key, notify, journal
                    )
                if action != "reconnect":
                    return
                failures = 0
            except (
                imaplib.IMAP4.abort,
                InboxUnavailable,
                TimeoutError,
                ConnectionError,
                ssl.SSLEOFError,
                socket.gaierror,
            ) as exc:
                if not journal or (failures >= 4 and not args.continuous):
                    raise SystemExit("Связь с Gmail прервана. Очередь диалогов сохранена.") from exc
                progress(args, gmail="Повтор подключения")
                print("Нет связи с Gmail. Повторяю подключение.")
                time.sleep(backoff(failures))
                failures += 1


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


def handle_inbox(box, ctx, args, account, password, router_key, notify, journal):
    mailbox = Mailbox(
        account, journal=journal, automatic=args.service, report=getattr(args, "report", None)
    )
    if args.dialog and not args.service:
        print("Учебный резерв требует одобрения. Отправка письма подтверждается отдельно.")
    while True:
        result = wait_for_mail(box, account, mailbox, notify=notify)
        if result is None:
            if args.continuous or (journal and journal.pending()):
                return "reconnect"
            print("За 10 минут подходящих писем не найдено.")
            if notify:
                notify("Ожидание писем завершено. Для новой проверки запустите Start-Gmail.cmd.")
            return
        current = journal if journal and journal.uid else None
        alert = current.notifier(notify) if current else notify
        ledger = Book(
            ROOT,
            account,
            args.source,
            lambda: snapshot(args.source),
            approve=lambda buyer, lines, requested, alert=alert: staff_approval(
                buyer, lines, requested, alert
            ),
        )
        action = attempt(result, mailbox, ledger, args, router_key, alert, current, ctx, password)
        if action == "stop" or not args.dialog:
            return


def attempt(result, mailbox, ledger, args, router_key, notify, current, ctx, password):
    try:
        return process(result, mailbox, ledger, args, router_key, notify, current, ctx, password)
    except (Retry, Throttled) as exc:
        if not current:
            raise
        progress(args, event="Обработка отложена. Проверьте очередь в окне Start-All.")
        current.delay(exc)
        return None
    except SnapshotAgeError:
        if not current:
            raise
        print(
            "[Склад] Данные изменились или недоступны. Заявка остаётся в очереди для повторного расчёта."
        )
        current.delay(Throttled(time.time() + 300))
        return None
    except (ValueError, LookupError, RecursionError):
        if not current or not current.uid:
            raise
        current.manual("Не удалось безопасно подготовить ответ. Проверьте заявку.")
        return None


def review_partial_reply(thread, key, service, notify, journal):
    reason = (
        f"Покупатель ответил на частичное предложение по заявке №{thread.number}. "
        "Проверьте письмо в Gmail. Резерв не оформлен."
    )
    if journal:
        journal.manual(reason)
    else:
        print("[Менеджеру] " + reason)
    if not service:
        review_link(thread.account, key)
    if notify:
        notify(reason)


def process(result, mailbox, ledger, args, router_key, notify, journal, ctx, password):
    (buyer, subject, key, body), thread = result
    account = mailbox.account
    if thread.account != account or thread.buyer != buyer:
        raise ValueError
    dialog = thread.dialog
    references = thread.references
    print(f"Заявка №{thread.number}. Проверяю письмо.")
    if dialog.partial_offer:
        review_partial_reply(thread, key, args.service, notify, journal)
        return
    scope = active_queue.set(journal)
    try:
        msg = response(
            account,
            buyer,
            subject,
            key,
            body,
            args.source,
            router_key,
            dialog=dialog,
            book=ledger if args.dialog and not args.service else None,
            read_stock=ledger.available,
            root=references[0] if references else None,
        )
    finally:
        active_queue.reset(scope)
    references.append(key)
    msg.replace_header("References", " ".join(references[-16:]))
    if args.service:
        if dialog.closed or MANAGER in msg.get_content():
            print(f"[Менеджеру] UID {journal.uid}. Проверьте письмо в Gmail.")
            journal.finish("review")
            return
    else:
        progress(args, event="Ответ подготовлен. Проверьте текст в окне Start-All.")
        preview_notice(notify, args, msg, dialog, account, key)
        if not (args.send_once or args.dialog):
            print("Только просмотр. Отправки нет.\n", msg.get_content())
            return
        print(
            f"Заявка №{thread.number}. Отправитель — {account}. Получатель — {buyer}\n{msg.get_content()}"
        )
        decision = send_decision(dialog, notify, ledger, buyer)
        if decision != "send":
            progress(args, event="Отправка отменена")
            if journal and (decision == "skip" or args.send_once):
                journal.finish("skipped")
            return decision
    if journal:
        journal.rate("smtp", 20)
    ledger.verify_quote()
    if not deliver(ctx, account, password, buyer, msg, thread, journal, ledger):
        progress(args, event="Проверьте статус отправки в консоли и Gmail")
        return
    progress(args, event="Gmail принял тестовый ответ")
    print("Gmail принял тестовый ответ.")
    if notify:
        notify("Gmail принял тестовый ответ.")
    if args.dialog and not journal:
        mailbox.sent(thread, msg)


def deliver(ctx, account, password, buyer, msg, thread, journal, ledger):
    started = False
    accepted = False
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx, timeout=20) as smtp:
            smtp.login(account, password)
            ledger.verify_quote()
            if journal and not journal.sending(str(msg["Message-ID"]), save_context(thread, msg)):
                print("Отправка уже зарегистрирована. Повтор пропущен.")
                return False
            started = True
            smtp.send_message(msg, from_addr=account, to_addrs=[buyer])
            accepted = True
            if journal:
                journal.finish("sent")
    except (OSError, smtplib.SMTPException) as exc:
        if accepted:
            return True
        if not journal or (
            isinstance(exc, smtplib.SMTPAuthenticationError) and exc.smtp_code >= 500
        ):
            raise
        code = getattr(exc, "smtp_code", None)
        if isinstance(exc, smtplib.SMTPRecipientsRefused):
            code = exc.recipients.get(buyer, (550,))[0]
        if code is not None:
            if 400 <= code < 500:
                raise Retry(f"SMTP {code}") from exc
            print(f"[Менеджеру] UID {journal.uid}. Gmail отказал в отправке.")
            journal.finish("review")
            return False
        if not started:
            raise Retry("Нет связи с SMTP") from exc
        raise ConnectionError("Неизвестен статус SMTP") from exc
    return True


def cli(argv=None, *, report=None):
    try:
        main(argv, report=report)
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
    except Exception:
        raise SystemExit(
            "Тест остановлен. Проверьте ящики, пароль приложения, склад и сеть. До повтора проверьте отправленные."
        ) from None


if __name__ == "__main__":
    try:
        cli()
    except KeyboardInterrupt:
        raise SystemExit("Проверка остановлена. Перед повтором проверьте отправленные.") from None
