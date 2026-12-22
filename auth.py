"""Доступ к локальному стенду одной организации. Учётные записи создаёт оператор."""

import argparse
import getpass
import hashlib
import re
import secrets
import sqlite3
import time
import warnings
from base64 import b64encode
from contextlib import closing, contextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from sources import ROOT

COOKIE = "metrazh_session"
LIFETIME = 8 * 60 * 60
MAX_FAILURES = 8
WINDOW = 300
ROLES = ("manager", "admin")
PAGES = ("/", "/manager", "/excel")
STATIC = Path(__file__).parent


@contextmanager
def _database(folder):
    with closing(sqlite3.connect(folder / "auth.db")) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        yield db


def _init(folder):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    (folder / "auth.db").touch(mode=0o600, exist_ok=True)
    with _database(folder) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('admin','manager')),
                salt BLOB NOT NULL, digest BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash BLOB PRIMARY KEY,
                username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS failures (created INTEGER NOT NULL);
        """)


def _digest(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64 * 1024**2, dklen=32
    )


def _credentials(password):
    if not 12 <= len(password) <= 256 or not password.strip():
        raise ValueError("Введите пароль длиной от 12 до 256 символов.")
    salt = secrets.token_bytes(16)
    return salt, _digest(password, salt)


def create_user(folder: Path, username: str, password: str, role: str):
    username = username.strip().lower()
    if not re.fullmatch(r"[a-zа-яё0-9][a-zа-яё0-9_.@-]{0,63}", username) or role not in ROLES:
        raise ValueError("Проверьте логин (1–64 символа) и роль.")
    _init(folder)
    with _database(folder) as db:
        try:
            db.execute(
                "INSERT INTO users VALUES (?,?,?,?)", (username, role, *_credentials(password))
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Этот логин уже занят.") from exc


def _change_user(folder, username, password=None):
    """Смена пароля или удаление с отзывом всех сеансов."""
    _init(folder)
    with _database(folder) as db:
        if password is None:
            result = db.execute("DELETE FROM users WHERE username=?", (username,))
        else:
            result = db.execute(
                "UPDATE users SET salt=?,digest=? WHERE username=?",
                (*_credentials(password), username),
            )
            db.execute("DELETE FROM sessions WHERE username=?", (username,))
        if not result.rowcount:
            raise ValueError("Логин не найден.")


def _token_hash(request):
    token = request.cookies.get(COOKIE, "")
    return hashlib.sha256(token.encode()).digest()


def _session(folder, token_hash):
    with _database(folder) as db:
        user = db.execute(
            """SELECT username, role FROM sessions JOIN users USING (username)
               WHERE token_hash=? AND expires>?""",
            (token_hash, int(time.time())),
        ).fetchone()
        return dict(username=user[0], role=user[1]) if user else None


def _error(code, message, **headers):
    return JSONResponse({"detail": message}, status_code=code, headers=headers)


def _login(folder, username, password, previous, secure):
    # Один локальный стенд. Сериализация ограничивает также расход памяти на scrypt.
    with _database(folder) as db:
        db.execute("BEGIN IMMEDIATE")
        now = int(time.time())
        db.execute("DELETE FROM failures WHERE created<=?", (now - WINDOW,))
        count, oldest = db.execute("SELECT COUNT(*), MIN(created) FROM failures").fetchone()
        if count >= MAX_FAILURES:
            return _error(
                429,
                "Слишком много попыток входа. Попробуйте позже.",
                **{"Retry-After": str(oldest + WINDOW - now)},
            )
        row = db.execute(
            "SELECT role, salt, digest FROM users WHERE username=?", (username,)
        ).fetchone()
        role, salt, expected = row or ("", bytes(16), bytes(32))
        if not secrets.compare_digest(_digest(password, salt), expected) or not row:
            db.execute("INSERT INTO failures VALUES (?)", (now,))
            return _error(401, "Неверный логин или пароль.")
        token = secrets.token_urlsafe(32)
        db.execute("DELETE FROM sessions WHERE expires<=? OR token_hash=?", (now, previous))
        db.execute(
            "INSERT INTO sessions VALUES (?,?,?)",
            (hashlib.sha256(token.encode()).digest(), username, now + LIFETIME),
        )
    response = JSONResponse(dict(username=username, role=role))
    response.set_cookie(
        COOKIE, token, max_age=LIFETIME, httponly=True, secure=secure, samesite="strict"
    )
    return response


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    username: str = Field(max_length=64)
    password: str = Field(max_length=256, repr=False)


async def _read_login(request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return _error(415, "Ожидается JSON.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            return _error(413, "Слишком длинные данные входа.")
        body.extend(chunk)
    try:
        fields = Credentials.model_validate_json(body)
    except ValidationError:
        # Стандартный ответ валидации FastAPI может повторять пароль.
        return _error(400, "Проверьте формат логина и пароля.")
    return fields.username.strip().lower(), fields.password


def _same_origin(request):
    origins = request.headers.getlist("origin")
    if origins:
        return origins == [f"{request.url.scheme}://{request.headers['host']}"]
    return request.headers.getlist("x-metrazh") == ["1"]


def _policy():
    # Только поставляемые скрипты. При изменении HTML требуется перезапуск.
    hashes = []
    for name in ("index", "excel", "manager", "login"):
        path = STATIC / f"{name}.html"
        if path.is_file():
            for script in re.findall(
                r"<script\b[^>]*>(.*?)</script>", path.read_text("utf-8"), re.S | re.I
            ):
                digest = b64encode(hashlib.sha256(script.encode()).digest()).decode()
                hashes.append(f"'sha256-{digest}'")
    return (
        "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
        "connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src " + " ".join(hashes)
    )


async def _authorize(folder, request, call_next):
    path = request.scope["path"]
    if path != "/login":
        user = await run_in_threadpool(_session, folder, _token_hash(request))
        if not user:
            if request.method == "GET" and path in PAGES:
                return RedirectResponse("/login?next=" + path, status_code=303)
            return _error(401, "Войдите в систему.")
        request.state.user = user
        if path.startswith(("/api/excel", "/excel", "/stock.xlsx")) and user["role"] != "admin":
            return _error(403, "Требуются права администратора.")
    if request.method not in ("GET", "HEAD", "OPTIONS") and not _same_origin(request):
        return _error(403, "Запрос отклонён. Откройте страницу на этом сервере.")
    return await call_next(request)


def install_auth(app: FastAPI, folder: Path):
    _init(folder)
    policy = _policy()

    @app.middleware("http")
    async def protect(request: Request, call_next):
        response = await _authorize(folder, request, call_next)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": policy,
                "Referrer-Policy": "same-origin",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            }
        )
        return response

    @app.get("/login")
    def page():
        return FileResponse(STATIC / "login.html")

    @app.post("/login")
    async def login(request: Request):
        values = await _read_login(request)
        if isinstance(values, JSONResponse):
            return values
        return await run_in_threadpool(
            _login, folder, *values, _token_hash(request), request.url.scheme == "https"
        )

    @app.get("/api/session")
    def session(request: Request):
        return request.state.user

    @app.post("/api/logout")
    def logout(request: Request):
        with _database(folder) as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(request),))
        response = JSONResponse({"ok": True})
        response.delete_cookie(
            COOKIE, httponly=True, samesite="strict", secure=request.url.scheme == "https"
        )
        return response


def _prompt():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Новый пароль: ")
        if password != getpass.getpass("Повторите пароль: "):
            raise ValueError("Пароли не совпадают.")
        return password


def main():
    parser = argparse.ArgumentParser(description="Сотрудники «Метража»")
    parser.add_argument("--folder", type=Path, default=ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bootstrap", help="Первый вход на пустом стенде")
    create = commands.add_parser("create", help="Добавить сотрудника")
    create.add_argument("username")
    create.add_argument("--role", required=True, choices=ROLES)
    commands.add_parser("password", help="Сменить пароль").add_argument("username")
    commands.add_parser("remove", help="Удалить сотрудника").add_argument("username")
    args = parser.parse_args()
    try:
        if args.command == "bootstrap":
            _init(args.folder)
            with _database(args.folder) as db:
                if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                    return
            print("Первый запуск. Придумайте отдельный пароль для owner (12–256 символов).")
            create_user(args.folder, "owner", _prompt(), "admin")
        elif args.command == "create":
            create_user(args.folder, args.username, _prompt(), args.role)
        else:
            password = _prompt() if args.command == "password" else None
            _change_user(args.folder, args.username.strip().lower(), password)
    except ValueError as exc:
        parser.error(str(exc))
    except (getpass.GetPassWarning, EOFError):
        parser.error("Нужен терминал со скрытым вводом пароля.")
    print("Готово.")


if __name__ == "__main__":
    main()
