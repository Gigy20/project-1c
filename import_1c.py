"""Импорт демонстрационного снимка учебной 1С в отдельный источник."""

import argparse
import os
import tempfile
from pathlib import Path

from sources import MAX_BYTES, ROOT, json_rows


def install(path, folder=ROOT):
    folder.mkdir(exist_ok=True, parents=True)
    with path.open("rb") as f:
        content = f.read(MAX_BYTES + 1)
        stamp = os.fstat(f.fileno()).st_mtime_ns
    count = sum(1 for _ in json_rows(content))
    target = folder / "onec.json"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        temp = Path(f.name)
        f.write(content)
    try:
        os.utime(temp, ns=(stamp, stamp))
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    print("Загружено позиций:", install(parser.parse_args().file))
