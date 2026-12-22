"""Одна консоль для локального сайта и интерактивного испытания почты."""

import getpass
import shutil
import smtplib
import threading
import time
import warnings
import webbrowser
from contextlib import contextmanager
from email.utils import make_msgid
from pathlib import Path

import uvicorn

import demo
import gmail_test
from catalog import snapshot
from sources import ROOT

SAMPLE = Path(__file__).parent / "examples" / "stock.xlsx"
LETTER = "ВВГнг 3×2,5 — 150 м\nВВГнг 3×1,5 — 200 м"
WEB = 8765
SMTP = 1025
URL = f"http://127.0.0.1:{WEB}/manager"


class Status:
    """Только фиксированные статусы для кабинета, без писем и настроек пользователя."""

    def __init__(self):
        self.lock = threading.Lock()
        self.values = dict(
            excel="Проверка…",
            gmail="Выключен",
            telegram="Выключен",
            router="Выключен",
            event="Выберите режим в окне Start-All",
        )

    def update(self, **values):
        with self.lock:
            self.values.update(values)

    def read(self):
        with self.lock:
            return self.values.copy()


def seed(folder):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "stock.xlsx"
    if any(
        (folder / name).exists()
        for name in (
            "stock.xlsx",
            "demo.db",
            "catalog-excel.db",
            "excel-map.json",
            "reservations.db",
        )
    ) or any(folder.glob("mail-*.db")):
        return False
    with SAMPLE.open("rb") as source, target.open("xb") as dest:
        shutil.copyfileobj(source, dest)
    return True


def site(folder, smtp, status):
    app = demo.application(folder, smtp, seed_excel=False)
    app.state.stand = status
    return app


@contextmanager
def serve(app, port):
    config = uvicorn.Config(app, host=demo.HOST, port=port, log_level="error", access_log=False)
    server = uvicorn.Server(config)

    def worker():
        try:
            server.run()
        except SystemExit:
            # Uvicorn сообщает об ошибке привязки порта через SystemExit.
            return

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 15
        while not server.started and thread.is_alive() and time.monotonic() < until:
            thread.join(0.05)
        if not server.started or not thread.is_alive():
            raise SystemExit(
                "Сайт не запустился. Закройте второй Start-Web или Start-All. Проверьте порты 8765 и 1025."
            )
        yield
    finally:
        server.should_exit = True
        thread.join(8)


def trial(folder, smtp):
    key = make_msgid(domain="example.test")
    demo.send(smtp, demo.BUYER, demo.SALES, LETTER, key, "excel")
    rows = demo.Mail(folder, smtp).history()
    return next(row["result"] for row in rows if row["id"] == key)


def live(status):
    status.update(
        gmail="Настройка",
        router="Выключен",
        telegram="Выключен",
        event="Проверьте тестовый адрес в окне Start-All",
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            gmail_test.cli(
                ["--source", "excel", "--dialog", "--continuous", "--gemini", "--telegram"],
                report=status.update,
            )
    finally:
        status.update(
            gmail="Остановлен",
            telegram="Выключен",
            router="Выключен",
            event="Проверка почты завершена. Сайт работает.",
        )


def inspect_stock(folder, status):
    try:
        count = snapshot("excel", folder).size
    except Exception:
        status.update(excel="Проверьте файл")
        print(
            "Проверьте data/stock.xlsx, его возраст до 24 часов и столбцы на странице «Настройка Excel»."
        )
        return False
    status.update(excel=f"{count} поз.")
    print(f"Excel · загружено позиций — {count}.")
    return True


def menu(status):
    while True:
        print("\n1  Учебное письмо через сайт и локальный SMTP без внешних подключений")
        print("2  Тестовый Gmail, Telegram и OpenRouter. Каждую отправку подтверждаете вы")
        print("3  Перепроверить Excel    0  Остановить всё")
        mode = input("Ваш выбор → ").strip()
        if mode == "0":
            return
        if mode not in ("1", "2", "3") or not inspect_stock(ROOT, status):
            continue
        if mode == "1":
            try:
                result = trial(ROOT, SMTP)
            except (OSError, smtplib.SMTPException, StopIteration):
                status.update(event="Не удалось проверить учебное письмо")
                print(
                    "Проверьте состояние склада и локальной почты. Откройте историю перед повтором."
                )
                continue
            print(LETTER, result["answer"], sep="\n")
            status.update(event="Учебное письмо доставлено. Откройте «Заявки».")
            print("Локальная доставка завершена. Нажмите «Обновить» в кабинете.")
        if mode == "2":
            print(
                "Используйте только отдельный тестовый Gmail. Бот отправит статусы в личный чат. Enter пропускает необязательный ключ или токен."
            )
            try:
                live(status)
            except SystemExit as exc:
                print(exc)


def main():
    if seed(ROOT):
        print("Установлен учебный прайс examples/stock.xlsx.")
    status = Status()
    with serve(site(ROOT, SMTP, status), WEB):
        print(f"Сайт и локальная почта запущены. Кабинет — {URL}")
        print("Оставьте окно открытым. Ctrl+C завершает проверку и закрывает сайт.")
        try:
            webbrowser.open(URL)
        except (webbrowser.Error, OSError):
            print("Откройте адрес в браузере вручную.")
        inspect_stock(ROOT, status)
        menu(status)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\nСтенд остановлен. При прерывании отправки проверьте «Отправленные» до повтора.")
    except OSError:
        raise SystemExit("Проверьте доступ к папке data и наличие examples/stock.xlsx.") from None
