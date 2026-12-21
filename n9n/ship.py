"""Verify an operator-generated archive before optional installation over OpenSSH."""

import argparse
import re
import subprocess
from pathlib import Path
from zipfile import ZipFile

from .hub import FILES, ROOT
from .schema import Profile


def verify(archive: Path) -> Profile:
    with ZipFile(archive) as z:
        if (
            sorted(z.namelist()) != sorted([*FILES, "company.json"])
            or z.getinfo("company.json").file_size > 4096
        ):
            raise ValueError("Неизвестный состав пакета")
        for path in FILES:
            source = (ROOT / path).read_bytes()
            if z.getinfo(path).file_size != len(source) or z.read(path) != source:
                raise ValueError(f"Файл {path} отличается от текущей версии. Скачайте новый архив.")
        return Profile.model_validate_json(z.read("company.json"))


def install(target: str, archive: Path) -> None:
    if not re.fullmatch(r"(?:[a-z_][a-z0-9_-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]{0,239}", target):
        raise ValueError("Укажите псевдоним из SSH config или user@host")
    ssh = ["ssh", "-o", "StrictHostKeyChecking=yes", target]
    # The remote directory is private. No company input is interpolated into shell commands.
    tmp = subprocess.run(
        [*ssh, "umask 077; mktemp -d /var/tmp/metrazh.XXXXXXXXXX"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if not re.fullmatch(r"/var/tmp/metrazh\.[a-zA-Z0-9]{10}", tmp):
        raise ValueError("Не удалось проверить рабочий каталог")
    print("Временная папка на VPS", tmp)
    with archive.open("rb") as stream:
        subprocess.run([*ssh, f"umask 077; cat > {tmp}/node.zip"], stdin=stream, check=True)
    subprocess.run(
        [
            "ssh",
            "-t",
            *ssh[1:],
            f"cd {tmp} && /usr/bin/python3.12 -m zipfile -e node.zip . && "
            "sudo bash n9n/install.sh --install",
        ],
        check=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--install", metavar="USER@HOST", help="Загрузить и установить на чистом VPS"
    )
    args = parser.parse_args()
    p = verify(args.archive)
    print(f"Компания {p.code} · склад {p.warehouse} · {p.source} · центр {p.hub}")
    if args.install:
        if input(f"Установить на {args.install}? Введите код компании: ").strip() != p.code:
            raise SystemExit("Отмена")
        install(args.install, args.archive)
    else:
        print("Пакет проверен локально. Подключения по SSH не было.")


if __name__ == "__main__":
    main()
