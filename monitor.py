"""Личный монитор расходов. Отдельный процесс, без доступа к почте и складу."""

import argparse
import getpass
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, token=None, *, timeout_seconds=35, **payload):
    headers = (
        {"Authorization": f"Bearer {token}"} if token else {"Content-Type": "application/json"}
    )
    body = None if token else json.dumps(payload).encode()
    req = Request(url, data=body, headers=headers)
    with build_opener(NoRedirect()).open(req, timeout=timeout_seconds) as response:
        return json.loads(response.read(4000000), parse_float=Decimal)


def keys(get):
    seen = set()
    while True:
        page = get(f"keys?offset={len(seen)}")["data"]
        if not isinstance(page, list):
            raise ValueError
        if not page:
            return
        for row in page:
            uid = row["hash"]
            if not uid or uid in seen:
                raise ValueError
            seen.add(uid)
            if row["disabled"] is False:
                yield row


def period(reset, now):
    if reset == "daily":
        return now.strftime("%Y-%m-%d")
    if reset == "weekly":
        return now.strftime("%G-W%V")
    if reset == "monthly":
        return now.strftime("%Y-%m")
    if reset is not None:
        raise ValueError
    return "all"


def safe_name(row):
    name = " ".join(str(row.get("name") or "Без названия").split())[:80]
    if "sk-" in name.lower() or re.search(r"[a-zA-Z0-9_-]{32,}", name):
        name = "Скрытое название"
    return name


def assess(row, now):
    title = f"OpenRouter · {safe_name(row)}"
    if row["limit"] is None:
        return (
            "unlimited",
            "none",
            f"{title}\nЛимит не задан. Установите его для предупреждений по процентам.",
        )
    cap = Decimal(row["limit"])
    stamp = f"{period(row.get('limit_reset'), now)}:{cap.normalize()}"
    if cap == 0:
        return stamp, "zero", f"{title}\nЛимит равен $0. Проверьте настройки ключа."
    remaining = Decimal(row["limit_remaining"])
    if cap < 0 or remaining > cap or not remaining.is_finite() or not cap.is_finite():
        raise ValueError
    used = cap - remaining
    percent = int(100 * used / cap)
    level = next((str(mark) for mark in (100, 90, 80) if percent >= mark), "")
    text = (
        f"{title}\nИспользовано {percent}% · ${used:.4f} из ${cap:.4f}\n"
        f"Осталось ${max(remaining, Decimal(0)):.4f}. Проверьте лимит ключа.\n"
        "https://openrouter.ai/settings/keys"
    )
    return stamp, level, text


def record(db, send, uid, stamp, level, text):
    previous = db.execute("SELECT stamp,level FROM alerts WHERE id=?", (uid,)).fetchone()
    if previous == (stamp, level):
        return
    if (
        previous
        and previous[0] == stamp
        and previous[1].isdigit()
        and int(previous[1]) >= int(level or 0)
    ):
        return
    if level:
        send(text)
    with db:
        db.execute("INSERT OR REPLACE INTO alerts VALUES(?,?,?)", (uid, stamp, level))


def list_error(exc):
    # Не выводить тело ответа, URL или заголовки запроса.
    if isinstance(exc, HTTPError):
        hint = {
            401: "проверьте срок действия и тип Management Key",
            403: "проверьте права Management Key на чтение ключей в рабочем пространстве",
            429: "слишком много запросов, повтор через 5 минут при постоянном запуске",
        }.get(exc.code, "ошибка запроса к OpenRouter")
        return f"Список ключей недоступен (HTTP {exc.code}) — {hint}."
    if isinstance(exc, (URLError, TimeoutError)):
        return "Не удалось получить список ключей. Проверьте соединение с OpenRouter."
    return "Проверка списка ключей не завершена. Проверьте формат ответа API."


def poll(db, get, send, low, now):
    db.execute("CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY,stamp TEXT,level TEXT)")
    problems = []
    count = 0
    try:
        for row in keys(get):
            count += 1
            try:
                record(db, send, "key:" + row["hash"], *assess(row, now))
            except Exception:
                problems.append("Ошибка обработки ключа или доставки уведомления.")
    except Exception as exc:
        count = None
        problems.append(list_error(exc))
    if low > 0:
        try:
            data = get("credits")["data"]
            balance = Decimal(data["total_credits"]) - Decimal(data["total_usage"])
            record(
                db,
                send,
                "balance",
                "all",
                "low" if balance <= low else "",
                f"OpenRouter · На общем счёте ${balance:.2f}. Пора пополнить баланс.\nhttps://openrouter.ai/settings/credits",
            )
        except Exception:
            problems.append("Ошибка проверки баланса или доставки уведомления.")
    return count, sorted(set(problems))


def pair(tg, username):
    code = secrets.token_urlsafe(24)
    print(
        f"Откройте лично в Telegram и нажмите Start (5 минут): https://t.me/{username}?start={code}",
        flush=True,
    )
    offset = 0
    end = time.monotonic() + 300
    while time.monotonic() < end:
        for update in tg("getUpdates", offset=offset, timeout=20, allowed_updates=["message"]):
            offset = update["update_id"] + 1
            msg = update.get("message", {})
            chat = msg.get("chat", {})
            if (
                chat.get("type") == "private"
                and chat.get("id") == msg.get("from", {}).get("id")
                and msg.get("text") == f"/start {code}"
            ):
                return chat["id"]
    raise TimeoutError


def recipient(db, tg):
    bot = tg("getMe")
    db.execute("CREATE TABLE IF NOT EXISTS owner(bot INTEGER PRIMARY KEY,chat INTEGER)")
    row = db.execute("SELECT chat FROM owner WHERE bot=?", (bot["id"],)).fetchone()
    if row:
        return row[0]
    chat = pair(tg, bot["username"])
    tg("sendMessage", chat_id=chat, text="Личный чат привязан. Проверяю лимиты OpenRouter.")
    with db:
        db.execute("INSERT INTO owner VALUES(?,?)", (bot["id"], chat))
    return chat


COMMANDS = {
    "start": "Главное меню",
    "balance": "Баланс OpenRouter",
    "keys": "Активные ключи и расходы",
    "stats": "Расходы за день, неделю и месяц",
    "limits": "Лимиты и остатки по ключам",
    "status": "Последняя проверка",
    "help": "Помощь",
}


def install_menu(tg, chat):
    tg(
        "setMyCommands",
        scope={"type": "chat", "chat_id": chat},
        commands=[{"command": key, "description": label} for key, label in COMMANDS.items()],
    )
    tg("setChatMenuButton", chat_id=chat, menu_button={"type": "commands"})


def key_line(row, limits):
    name = safe_name(row)
    if not limits:
        usage = row.get("usage")
        return f"{name} · " + (
            f"${Decimal(usage):.4f}" if usage is not None else "расход неизвестен"
        )
    if row["limit"] is None:
        return f"{name} · без лимита"
    reset = {"daily": "сутки", "weekly": "неделя", "monthly": "месяц", None: "без сброса"}.get(
        row.get("limit_reset"), ""
    )
    cap = Decimal(row["limit"])
    if cap == 0:
        return f"{name} · лимит $0"
    left = Decimal(row["limit_remaining"])
    return f"{name} · {int(100 * (cap - left) / cap)}% из ${cap:g} ({reset}), осталось ${max(left, 0):.4f}"


def answer(command, get, status):
    if command in ("start", "help"):
        return "OpenRouter · Нажмите «Меню» или выберите команду.\n" + "\n".join(
            f"/{k} — {v}" for k, v in COMMANDS.items()
        )
    if command == "status":
        return status + "\nАвтопроверка каждые 5 минут."
    if command == "balance":
        data = get("credits")["data"]
        balance = Decimal(data["total_credits"]) - Decimal(data["total_usage"])
        return f"Баланс OpenRouter · ${balance:.4f}\nhttps://openrouter.ai/settings/credits"
    rows = list(keys(get))
    if not rows:
        return "Нет активных ключей."
    if command == "stats":
        lines = ["Расходы активных ключей по данным OpenRouter"]
        for field, label in (
            ("usage_daily", "Сегодня"),
            ("usage_weekly", "Эта неделя"),
            ("usage_monthly", "Этот месяц"),
        ):
            amount = "нет полных данных"
            if all(row.get(field) is not None for row in rows):
                amount = f"${sum(Decimal(row[field]) for row in rows):.4f}"
            lines.append(f"{label} · {amount}")
    else:
        lines = ["Лимиты" if command == "limits" else "Расход за всё время по активным ключам"]
        lines.extend(key_line(row, command == "limits") for row in rows)
    return "\n".join(lines)


def handle_message(msg, chat, get, send, status):
    target = msg.get("chat", {})
    if (
        target.get("type") != "private"
        or target.get("id") != chat
        or msg.get("from", {}).get("id") != chat
    ):
        return
    text = msg.get("text", "").strip()
    if not text.startswith("/") or text[1:] not in COMMANDS:
        return
    try:
        reply = answer(text[1:], get, status)
    except Exception:
        reply = "Не удалось получить данные OpenRouter. Проверьте доступы и повторите запрос."
    while len(reply) > 1900:
        cut = reply.rfind("\n", 0, 1900)
        if cut <= 0:
            cut = 1900
        send(reply[:cut])
        reply = reply[cut:].lstrip("\n")
    send(reply)


def listen(tg, chat, get, send, status, offset):
    deadline = time.monotonic() + 300
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            updates = tg(
                "getUpdates",
                offset=offset,
                timeout=min(20, max(1, int(remaining))),
                allowed_updates=["message"],
            )
            for update in updates:
                offset = update["update_id"] + 1
                handle_message(update.get("message", {}), chat, get, send, status)
                if time.monotonic() >= deadline:
                    break
        except Exception:
            print("Ошибка Telegram. Повтор через 5 секунд.", flush=True)
            time.sleep(5)
    return offset


def run(db, get, tg, low, once):
    chat = recipient(db, tg)

    def send(text):
        time.sleep(1.05)
        tg(
            "sendMessage",
            chat_id=chat,
            text=text,
            link_preview_options={"is_disabled": True},
            protect_content=True,
        )

    previous = None
    offset = 0
    installed = False
    while True:
        if not once and not installed:
            try:
                install_menu(tg, chat)
                installed = True
            except Exception:
                print(
                    "Не удалось обновить меню Telegram. Повтор при следующей проверке.", flush=True
                )
        count, errors = poll(db, get, send, low, datetime.now(UTC))
        status = (
            "OpenRouter · Число активных ключей неизвестно."
            if count is None
            else f"OpenRouter · Активных ключей найдено: {count}."
        )
        if errors:
            status += " " + " ".join(errors)
        print(status, flush=True)
        if previous != errors:
            try:
                send(status)
                previous = errors
            except Exception:
                print("Не удалось уведомить Telegram.", flush=True)
        if once:
            return
        status += datetime.now(UTC).strftime("\nПроверено %d.%m.%Y в %H:%M UTC.")
        offset = listen(tg, chat, get, send, status, offset)


def telegram_client(token):
    def tg(method, **params):
        result = request(f"https://api.telegram.org/bot{token}/{method}", **params)
        if result.get("ok") is not True:
            raise RuntimeError
        return result["result"]

    return tg


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--balance", type=Decimal, default=Decimal(5))
    args = parser.parse_args()
    if not args.balance.is_finite() or args.balance < 0:
        parser.error("Некорректный порог")
    token = os.getenv("TELEGRAM_BOT_TOKEN") or getpass.getpass("Токен BotFather: ").strip()
    key = (
        os.getenv("OPENROUTER_MANAGEMENT_KEY")
        or getpass.getpass("Management Key OpenRouter: ").strip()
    )
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not key:
        raise ValueError

    tg = telegram_client(token)

    def get(path):
        return request("https://openrouter.ai/api/v1/" + path, token=key)

    folder = Path(__file__).parent / "data"
    folder.mkdir(mode=0o700, exist_ok=True)
    with sqlite3.connect(folder / "monitor.db") as db:
        run(db, get, tg, args.balance, args.once)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Монитор остановлен.")
    except Exception:
        raise SystemExit(
            "Монитор остановлен. Проверьте токены, сеть и привязку отдельного бота."
        ) from None
