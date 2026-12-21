"""Офлайн-проверка 100 тысяч позиций. Временный Excel и SQLite, без отправки писем."""

import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from catalog import snapshot
from gmail_test import response
from quotes import quote
from reservations import Book
from sources import ROOT
from test_catalog import workbook


def run(folder):
    start = time.perf_counter()
    workbook(folder / "stock.xlsx", 100000)
    print(f"Создание XLSX {time.perf_counter() - start:.2f} с", flush=True)
    start = time.perf_counter()
    view = snapshot("excel", folder)
    assert view.size == 100000
    print(
        f"Импорт {time.perf_counter() - start:.2f} с, SQLite {view.path.stat().st_size / 1024**2:.1f} МиБ",
        flush=True,
    )
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "from catalog import snapshot;from pathlib import Path;import sys;"
            "from unittest.mock import patch;patch('sources.load_workbook',side_effect=AssertionError).start();"
            "assert snapshot('excel',Path(sys.argv[1])).page(99999,1)[0].name=='Товар 99999'",
            str(folder),
        ],
        check=True,
    )
    print("После перезапуска последняя строка доступна без чтения XLSX.")
    body = "Товар 99999 2 шт"

    def query(i):
        start = time.perf_counter()
        result = quote(f"Товар {i} 2 шт", lambda: snapshot("excel", folder))
        assert result["total"] == 25000 and result["lines"][0]["name"] == f"Товар {i}"
        return 1000 * (time.perf_counter() - start)

    with (
        patch("sources.load_workbook", side_effect=AssertionError),
        patch("gemini.http.client.HTTPSConnection", side_effect=AssertionError),
    ):
        times = [query(99999) for _ in range(100)]
        print(f"Повторный поиск с расчётом, медиана {statistics.median(times):.2f} мс")
        with ThreadPoolExecutor(max_workers=8) as pool:
            concurrent = list(pool.map(query, range(99900, 100000)))
        print(f"100 расчётов, 8 потоков, p95 {sorted(concurrent)[94]:.2f} мс")
        book = Book(folder, "sales@example.test", "excel", lambda: snapshot("excel", folder))
        msg = response(
            "sales@example.test",
            "buyer@example.test",
            "Заказ",
            "<test@example.test>",
            body,
            "excel",
            "dummy",
            book=book,
        )
        assert "250 ₽" in msg.get_content()
        book.verify_quote()
        print("Контрольное письмо подготовлено без OpenRouter и повторного чтения файла.")


if __name__ == "__main__":
    ROOT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        run(Path(folder))
