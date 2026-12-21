"""Личный Telegram и проверка ключа для теста. Без доступа к почтовым данным."""

import getpass
import re
import socket
import sqlite3
import ssl
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError

from gemini import MODEL, extract, product
from mail_queue import backoff, retry_after
from monitor import pair, request, telegram_client

DATA = Path(__file__).parent / "data"


def key_metadata(key):
    for attempt in range(3):
        try:
            return request("https://openrouter.ai/api/v1/key", token=key, timeout_seconds=10)[
                "data"
            ]
        except HTTPError as exc:
            if attempt == 2 or not (exc.code == 429 or 500 <= exc.code < 600):
                raise
            now = time.time()
            pause = max(
                backoff(attempt),
                retry_after(exc.headers.get("Retry-After"), now) - now,
            )
            if pause > 60:
                raise SystemExit(
                    f"OpenRouter HTTP {exc.code}. Повторите вход через {int(pause) + 1} с или запустите без ИИ."
                ) from None
            print(f"OpenRouter HTTP {exc.code}. Повтор проверки ключа через {int(pause) + 1} с.")
            time.sleep(pause)
    raise RuntimeError


def check_key(key):
    try:
        info = key_metadata(key)
        if info["limit"] is None:
            return "OpenRouter принял ключ. Лимит ключа не задан."
        cap, left = Decimal(info["limit"]), Decimal(info["limit_remaining"])
        if not cap.is_finite() or not left.is_finite() or left > cap:
            raise ValueError
        if left <= 0:
            raise SystemExit("Лимит ключа OpenRouter исчерпан. Проверьте настройки ключа.")
        percent = int((cap - left) * 100 / cap)
        return f"OpenRouter принял ключ. Использовано {percent}% лимита этого ключа."
    except HTTPError as exc:
        raise SystemExit(
            f"OpenRouter HTTP {exc.code}. Проверьте обычный API-ключ и права доступа."
        ) from None
    except Exception:
        raise SystemExit(
            "Не удалось проверить ключ OpenRouter. Проверьте сеть и доступ к API."
        ) from None


class TelegramError(ValueError):
    """Только безопасные сообщения. В URL Telegram есть токен."""


def telegram_hint(method, exc):
    if isinstance(exc, HTTPError):
        hints = {
            400: "Откройте личный чат с ботом и нажмите Start."
            if method == "getChat"
            else "Проверьте параметры запроса.",
            401: "Telegram отклонил авторизацию. Проверьте токен в BotFather.",
            403: "Проверьте, не заблокирован ли бот в личном чате.",
            404: "Проверьте токен в BotFather и доступ к Bot API.",
            409: "Возможно, уже работает monitor.py или настроен webhook. Для привязки остановите второй опрос.",
            429: "Слишком много запросов. Повторите позже.",
        }
        return f"HTTP {exc.code}. " + hints.get(exc.code, "Повторите позже.")
    reason = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, socket.gaierror):
        return "Ошибка DNS. Не удалось определить адрес api.telegram.org."
    if isinstance(reason, ssl.SSLError):
        return "Ошибка TLS. Проверьте системное время и сертификаты."
    if isinstance(reason, TimeoutError):
        return "Истекло время ожидания api.telegram.org. Проверьте соединение."
    if isinstance(exc, (URLError, OSError)):
        return "Нет соединения с api.telegram.org. Проверьте сеть и системный прокси."
    return "Некорректный ответ Telegram. Повторите проверку позже."


def diagnose(tg):
    def checked(method, **params):
        try:
            return tg(method, **params)
        except Exception as exc:
            raise TelegramError(f"[Telegram · {method}] " + telegram_hint(method, exc)) from None

    return checked


def database_code(exc):
    if isinstance(exc, sqlite3.Error):
        return getattr(exc, "sqlite_errorname", "SQLite")
    if getattr(exc, "winerror", None) is not None:
        return f"WinError {exc.winerror}"
    return f"OS {exc.errno}"


def saved_chat(bot_id, directory, monitor_dir):
    for folder in dict.fromkeys((directory, monitor_dir)):
        path = folder / "monitor.db"
        try:
            if not path.is_file():
                continue
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner'"
                ).fetchone():
                    continue
                row = db.execute("SELECT chat FROM owner WHERE bot=?", (bot_id,)).fetchone()
            if row:
                return row[0]
        except (sqlite3.Error, OSError) as exc:
            location = "проект" if folder == directory else "домашняя папка"
            print(
                f"[Telegram · monitor.db · чтение · {location}] {database_code(exc)}. Проверяю другие способы привязки."
            )
    return None


def remember_chat(directory, bot_id, chat):
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(directory / "monitor.db", timeout=2)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("CREATE TABLE IF NOT EXISTS owner(bot INTEGER PRIMARY KEY,chat INTEGER)")
            db.execute("INSERT INTO owner VALUES(?,?)", (bot_id, chat))
    except (sqlite3.Error, OSError) as exc:
        print(
            f"[Telegram · monitor.db · запись] {database_code(exc)}. Чат подтверждён только до закрытия программы. Старая привязка не заменена."
        )


def owner(tg, directory, monitor_dir):
    print("[Telegram · getMe] Проверяю токен…", flush=True)
    bot = tg("getMe")
    print("[Telegram · getMe] Токен принят. Ищу привязку личного чата.", flush=True)
    chat = saved_chat(bot["id"], directory, monitor_dir)
    new = chat is None
    if new:
        print(
            "Для первой привязки остановите отдельный монитор этого бота. Ссылку никому не пересылайте."
        )
        if not re.fullmatch(r"[a-zA-Z0-9_]{3,32}", bot["username"]):
            raise ValueError
        try:
            chat = pair(tg, bot["username"])
        except TimeoutError:
            raise TelegramError(
                "[Telegram · привязка] За 5 минут чат не подтверждён. Повторите проверку и нажмите Start по новой ссылке."
            ) from None
    if type(chat) is not int or chat <= 0:
        raise TelegramError("[Telegram · monitor.db] Некорректный идентификатор личного чата.")
    checked = tg("getChat", chat_id=chat)
    if checked["type"] != "private" or checked["id"] != chat:
        raise TelegramError(
            "[Telegram · getChat] Не удалось подтвердить личный чат. Уведомления отключены."
        )
    if new:
        remember_chat(directory, bot["id"], chat)
    return chat


def notifier(tg, chat):
    enabled = True

    def send(text):
        nonlocal enabled
        if enabled:
            try:
                tg(
                    "sendMessage",
                    chat_id=chat,
                    text="Метраж · ТЕСТ\n" + text,
                    protect_content=True,
                    link_preview_options={"is_disabled": True},
                )
                return True
            except Exception as exc:
                if isinstance(exc, TelegramError):
                    print(str(exc))
                enabled = False
                print("Уведомления Telegram недоступны. Следите за окном программы.")
        return False

    return send


def setup(telegram, gemini, probe=False):
    key = ""
    status = "Локальный режим без Gemini."
    if gemini:
        print(
            f"OpenRouter · {MODEL}. Только тестовые заявки. Передаются отобранные слова и параметры товара."
        )
        key = getpass.getpass("Обычный API-ключ OpenRouter (скрыт, Enter без ИИ): ").strip()
        if key:
            if not re.fullmatch(r"sk-or-[A-Za-z0-9_-]{20,}", key):
                raise SystemExit("Проверьте API-ключ OpenRouter. Ключ управления не используйте.")
            status = check_key(key)
        print(status)
    if probe and key:
        print("Проверка Gemini на вымышленной заявке. Один платный запрос через OpenRouter.")
        tokens, facts = product("Нужен медный кабель 3 жилы 20 м")
        try:
            ok = extract(tokens, key) == facts
        except Exception:
            ok = False
        result = (
            "Gemini верно определила параметры."
            if ok
            else "Gemini не подтвердила параметры. Проверьте баланс и доступ к модели."
        )
        print(result)
        status += "\n" + result
    if not telegram:
        return key, None
    notify = connect_bot(status)
    if not notify and not probe:
        print("Продолжаю без Telegram. Следите за окном программы.")
    return key, notify


def connect_bot(status):
    print("В личный чат бота придут только статусы теста. Используется привязка monitor.py.")
    token = getpass.getpass("Токен Telegram от BotFather (скрыт, Enter без бота): ").strip()
    if not token:
        return None
    if not re.fullmatch("[0-9]+:[A-Za-z0-9_-]{20,}", token):
        print("[Telegram · ввод] Неверный формат токена. Вставьте только токен BotFather.")
        return None
    try:
        tg = diagnose(telegram_client(token))
        notify = notifier(tg, owner(tg, DATA, Path.home() / "data"))
    except TelegramError as exc:
        print(str(exc))
    except (sqlite3.Error, OSError) as exc:
        print(f"[Telegram · привязка] Системная ошибка {database_code(exc)}.")
    except (TypeError, KeyError, ValueError, AttributeError):
        print("[Telegram · привязка] Неожиданные данные бота или чата.")
    else:
        if notify("Бот подключён. " + status):
            print("Telegram принял тестовое сообщение.")
            return notify
    return None
