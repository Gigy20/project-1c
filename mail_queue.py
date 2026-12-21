"""One local SQLite journal per supplier. Gmail remains the source of message bodies."""

import hashlib
import random
import re
import sqlite3
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path


class Retry(Exception):
    """Retry a known, uncommitted operation. Never retry ambiguous SMTP delivery."""

    def __init__(self, reason, after=None, *, provider=False):
        super().__init__(reason)
        self.after = after
        self.provider = provider


class Throttled(Exception):
    def __init__(self, until):
        self.until = until


def retry_after(value, now):
    if not isinstance(value, str):
        return 0
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,10}", value):
        return now + int(value)
    try:
        date = parsedate_to_datetime(value)
        return date.timestamp() if date.tzinfo else 0
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def backoff(attempt):
    return min(300, 5 * 2 ** min(6, attempt)) + random.uniform(0, 2)


def token(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Journal:
    def __init__(self, folder, account, source, automatic=False):
        self.path = Path(folder) / f"mail-{token(account)}.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=1)
        self.uid = None
        self.mode = f"{source}/{'service' if automatic else 'dialog'}"
        try:
            self.db.executescript("""
            PRAGMA trusted_schema=OFF;
            PRAGMA locking_mode=EXCLUSIVE;
            PRAGMA synchronous=FULL;
            BEGIN EXCLUSIVE;
            CREATE TABLE IF NOT EXISTS inbox(validity INTEGER, cursor INTEGER, mode TEXT);
            CREATE TABLE IF NOT EXISTS jobs(
                uid INTEGER PRIMARY KEY,state TEXT DEFAULT 'queued',due REAL DEFAULT 0,
                attempts INTEGER DEFAULT 0,identity TEXT UNIQUE,owner TEXT,
                parent TEXT UNIQUE,reply TEXT UNIQUE,context BLOB);
            CREATE INDEX IF NOT EXISTS ready ON jobs(state,due,uid);
            CREATE TABLE IF NOT EXISTS limits(
              name TEXT PRIMARY KEY, since REAL, used INTEGER, pause REAL DEFAULT 0);
            COMMIT;
            """)
        except Exception:
            self.close()
            raise

    def close(self):
        self.db.close()

    def start(self, validity, first):
        row = self.db.execute("SELECT validity,cursor,mode FROM inbox").fetchone()
        if row:
            if row[0] != validity or row[2] != self.mode:
                raise SystemExit(
                    "Изменился UIDVALIDITY, режим или источник. Остановлено до ручной сверки очереди."
                )
            return row[1]
        with self.db:
            self.db.execute("INSERT INTO inbox VALUES(?,?,?)", (validity, first, self.mode))
        return first

    def enqueue(self, ids):
        if not ids:
            return
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO jobs(uid) VALUES(?)", ((i,) for i in ids))
            self.db.execute("UPDATE inbox SET cursor=max(cursor,?)", (max(ids) + 1,))

    def ready(self):
        row = self.db.execute(
            "SELECT uid FROM jobs WHERE state='queued' AND due<=? ORDER BY uid LIMIT 1",
            (time.time(),),
        ).fetchone()
        self.uid = row[0] if row else None
        return self.uid

    def pending(self):
        return (
            self.db.execute("SELECT 1 FROM jobs WHERE state='queued' LIMIT 1").fetchone()
            is not None
        )

    def rate(self, name, cap, *, reserve=True):
        now = time.time()
        since, used, pause = self.db.execute(
            "SELECT since,used,pause FROM limits WHERE name=?", (name,)
        ).fetchone() or (now, 0, 0)
        if pause > now:
            raise Throttled(pause)
        if now >= since + 60:
            since, used = now, 0
        if used >= cap:
            raise Throttled(since + 60)
        if not reserve:
            return
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO limits(name,since,used) VALUES(?,?,?)",
                (name, since, used + 1),
            )

            if name.startswith("sender/") and used == 0:
                self.db.execute(
                    "DELETE FROM limits WHERE name LIKE 'sender/%' AND since<?", (now - 120,)
                )

    def claim(self, buyer, key, parent):
        owner = token(buyer.lower())
        identity = token(buyer + "\0" + key)
        previous = self.db.execute("SELECT identity FROM jobs WHERE uid=?", (self.uid,)).fetchone()[
            0
        ]
        if previous:
            return previous == identity
        try:
            self.rate("inbox", 30, reserve=False)
            self.rate("sender/" + owner, 5)
            self.rate("inbox", 30)
            with self.db:
                self.db.execute(
                    "UPDATE jobs SET identity=?,owner=?,parent=? WHERE uid=?",
                    (identity, token(buyer), parent or None, self.uid),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def context(self, parent, buyer):
        row = self.db.execute(
            """SELECT context FROM jobs WHERE state='sent' AND reply=? AND owner=?
            AND NOT EXISTS(SELECT 1 FROM jobs WHERE parent=? AND uid!=?)""",
            (parent, token(buyer), parent, self.uid),
        ).fetchone()
        return row[0] if row else None

    def manual(self, reason):
        print(f"[Менеджеру] UID {self.uid}. {reason}")
        self.finish("review")

    def finish(self, state):
        with self.db:
            self.db.execute("UPDATE jobs SET state=? WHERE uid=?", (state, self.uid))
        self.uid = None

    def sending(self, reply, context):
        with self.db:
            self.db.execute(
                "UPDATE jobs SET state='sending',reply=?,context=? WHERE uid=?",
                (reply, context, self.uid),
            )

    def delay(self, exc):
        if isinstance(exc, Throttled):
            with self.db:
                self.db.execute("UPDATE jobs SET due=? WHERE uid=?", (exc.until, self.uid))
            self.uid = None
            return
        attempts = self.db.execute("SELECT attempts FROM jobs WHERE uid=?", (self.uid,)).fetchone()[
            0
        ]
        now = time.time()
        due = max(now + backoff(attempts), retry_after(exc.after, now))
        state = "review" if attempts >= 4 else "queued"
        with self.db:
            if exc.provider:
                self.db.execute("UPDATE limits SET pause=max(pause,?) WHERE name='model'", (due,))
            self.db.execute(
                """UPDATE jobs SET attempts=attempts+1,due=?,state=?,reply=NULL,context=NULL
                    WHERE uid=?""",
                (due, state, self.uid),
            )
        if state == "review":
            print(f"[Менеджеру] UID {self.uid}. Пять временных ошибок. Проверьте вручную.")
        else:
            print(
                f"[Очередь] UID {self.uid}. {exc}. Повтор не раньше {datetime.fromtimestamp(due):%d.%m %H:%M:%S}."
            )
        self.uid = None

    def reconcile(self, box):
        pending = self.db.execute("SELECT uid,reply FROM jobs WHERE state='sending'").fetchall()
        if pending:
            folder = sent_folder(box)
            selected = folder and box.select(folder, readonly=True)[0] == "OK"
            for uid, reply in pending:
                if selected and in_sent(box, reply):
                    with self.db:
                        self.db.execute("UPDATE jobs SET state='sent' WHERE uid=?", (uid,))
                    print(f"[Очередь] UID {uid}. Письмо найдено в отправленных.")
                else:
                    print(
                        f"[Менеджеру] UID {uid}. Сверьте «Отправленные» по rfc822msgid:{reply[1:-1]}. Автоповтор запрещён."
                    )
        total = self.db.execute("SELECT count(*) FROM jobs WHERE state='review'").fetchone()[0]
        if total:
            print(f"[Менеджеру] В очереди {total} писем для ручной проверки.")


def sent_folder(box):
    status, lines = box.list()
    if status == "OK":
        for line in lines:
            if isinstance(line, bytes) and b"\\sent" in line.lower().split(b")")[0]:
                match = re.match(rb'^\([^)]*\)\s+(?:"[^"]*"|NIL)\s+(.+)$', line)
                if match:
                    return match[1]


def in_sent(box, reply):
    if not re.fullmatch(r"<[0-9.]+@gmail\.com>", reply):
        return False
    status, ids = box.uid("search", None, "HEADER", "Message-ID", f'"{reply}"')
    return status == "OK" and bool(ids and ids[0])
