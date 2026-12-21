"""Личный Telegram и проверка ключа для теста. Без доступа к почтовым данным."""

import getpass
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError

from gemini import MODEL, extract, product
from monitor import pair, request, telegram_client

DATA = Path(__file__).parent / "data"


def check_key(key):
    try:
        info = request("https://openrouter.ai/api/v1/key", token=key, timeout_seconds=10)["data"]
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


def owner(tg, directory, monitor_dir):
    bot = tg("getMe")
    chat = None
    for folder in dict.fromkeys((directory, monitor_dir)):
        path = folder / "monitor.db"
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                row = db.execute("SELECT chat FROM owner WHERE bot=?", (bot["id"],)).fetchone()
            if row:
                chat = row[0]
                break
    new = chat is None
    if new:
        print(
            "Для первой привязки остановите отдельный монитор этого бота. Ссылку никому не пересылайте."
        )
        if not re.fullmatch(r"[a-zA-Z0-9_]{3,32}", bot["username"]):
            raise ValueError
        chat = pair(tg, bot["username"])
    if type(chat) is not int or chat <= 0:
        raise ValueError
    checked = tg("getChat", chat_id=chat)
    if checked["type"] != "private" or checked["id"] != chat:
        raise ValueError
    if new:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(directory / "monitor.db")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS owner(bot INTEGER PRIMARY KEY,chat INTEGER)")
            db.execute("INSERT INTO owner VALUES(?,?)", (bot["id"], chat))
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
            except Exception:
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
    if telegram:
        print("В личный чат бота придут только статусы теста. Используется привязка monitor.py.")
        token = getpass.getpass("Токен Telegram от BotFather (скрыт, Enter без бота): ").strip()
        if token:
            if not re.fullmatch("[0-9]+:[A-Za-z0-9_-]{20,}", token):
                raise SystemExit("Неверный формат токена Telegram.")
            try:
                tg = telegram_client(token)
                notify = notifier(tg, owner(tg, DATA, Path.home() / "data"))
            except Exception:
                raise SystemExit(
                    "Ошибка Telegram. Проверьте токен, сеть и привязку личного чата."
                ) from None
            if notify("Бот подключён. " + status):
                print("Telegram принял тестовое сообщение.")
            return key, notify
    return key, None
