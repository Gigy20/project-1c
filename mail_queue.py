"""One local SQLite journal per supplier. Gmail remains the source of message bodies."""

import hashlib
import json
import random
import re
import sqlite3
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

COPY_WINDOW = 300


class Duplicate(Exception):
    """Already handled. Do not turn this into a manual-review notification."""


def received_at(metadata):
    # INTERNALDATE comes from Gmail. Never use a sender-controlled Date header.
    match = re.search(rb'INTERNALDATE "([^"]+)"', metadata)
    if match:
        try:
            date = parsedate_to_datetime(match[1].decode("ascii").replace("-", " ", 2))
            if date.tzinfo:
                return date.timestamp()
        except (ValueError, TypeError, OverflowError, OSError):
            pass
    return time.time()


def fingerprint(buyer, subject, body, parent):
    lines = [" ".join(line.split()) for line in body.splitlines() if line.strip()]
    return token(json.dumps([buyer, subject, lines, parent]))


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
    def __init__(self, folder, account, source, automatic=False, *, single=False):
        self.single = single
        self.minimum = 0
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
            CREATE TABLE IF NOT EXISTS requests(
                uid INTEGER PRIMARY KEY, digest TEXT NOT NULL, received REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS copies ON requests(digest,received);
            CREATE TABLE IF NOT EXISTS notices(
                uid INTEGER, event TEXT, PRIMARY KEY(uid,event));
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
        if row and (row[0] != validity or row[2] != self.mode):
            raise SystemExit(
                "Изменился UIDVALIDITY, режим или источник. Остановлено до ручной сверки очереди."
            )
        # One-shot runs see only fresh mail and never advance the dialog cursor.
        if self.single:
            self.minimum = self.minimum or first
        with self.db:
            if not row:
                self.db.execute(
                    "INSERT INTO inbox VALUES(?,?,?)",
                    (validity, None if self.single else first, self.mode),
                )
            elif row[1] is None and not self.single:
                self.db.execute("UPDATE inbox SET cursor=?", (first,))
        return self.minimum or (row[1] if row and row[1] is not None else first)

    def enqueue(self, ids):
        if not ids:
            return
        with self.db:
            self.db.executemany("INSERT OR IGNORE INTO jobs(uid) VALUES(?)", ((i,) for i in ids))
            if not self.single:
                self.db.execute("UPDATE inbox SET cursor=max(cursor,?)", (max(ids) + 1,))

    def ready(self):
        row = self.db.execute(
            "SELECT uid FROM jobs WHERE state='queued' AND due<=? AND uid>=? ORDER BY uid LIMIT 1",
            (time.time(), self.minimum),
        ).fetchone()
        self.uid = row[0] if row else None
        return self.uid

    def pending(self):
        return (
            self.db.execute(
                "SELECT 1 FROM jobs WHERE state='queued' AND uid>=? LIMIT 1", (self.minimum,)
            ).fetchone()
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

    def is_copy(self, identity, digest, received):
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE identity=? AND uid!=?", (identity, self.uid)
        ).fetchone():
            return True
        return (
            self.db.execute(
                """SELECT 1 FROM requests r JOIN jobs j ON j.uid=r.uid
               WHERE r.digest=? AND r.uid!=? AND r.received BETWEEN ? AND ?
               AND j.state IN ('queued','sending','sent','review') LIMIT 1""",
                (digest, self.uid, received - COPY_WINDOW, received + COPY_WINDOW),
            ).fetchone()
            is not None
        )

    def claim(self, mail, parent, metadata, *, manual=False):
        buyer, subject, key, body = mail
        identity = token(buyer + "\0" + key)
        previous = self.db.execute("SELECT identity FROM jobs WHERE uid=?", (self.uid,)).fetchone()[
            0
        ]
        if previous:
            return previous == identity
        digest = fingerprint(buyer, subject, body, parent)
        received = received_at(metadata)
        if self.is_copy(identity, digest, received):
            # Remember the copy's Message-ID as well, without extending the time window.
            with self.db:
                self.db.execute(
                    "UPDATE OR IGNORE jobs SET identity=?,state='ignored' WHERE uid=?",
                    (identity, self.uid),
                )
            raise Duplicate
        self.rate("inbox", 30, reserve=False)
        self.rate("sender/" + token(buyer.lower()), 5)
        self.rate("inbox", 30)
        try:
            with self.db:
                self.db.execute(
                    "UPDATE jobs SET identity=?,owner=?,parent=? WHERE uid=?",
                    # Only automated turns consume the unique parent. Distinct manual
                    # replies share an offer but still pass both duplicate checks.
                    (identity, token(buyer), None if manual else parent or None, self.uid),
                )
                self.db.execute("INSERT INTO requests VALUES(?,?,?)", (self.uid, digest, received))
        except sqlite3.IntegrityError:
            return False
        return True

    def notifier(self, send):
        # Capture the event before SMTP clears self.uid. A Telegram timeout can
        # happen after delivery, so commit the marker before the external call.
        uid = self.uid
        if not send or not uid:
            return send

        def once(text):
            with self.db:
                first = self.db.execute(
                    "INSERT OR IGNORE INTO notices VALUES(?,?)", (uid, token(text))
                ).rowcount
            if first:
                return send(f"Письмо №{uid} · {text}")
            return False

        return once

    def context(self, parent, buyer):
        row = self.db.execute(
            """SELECT context FROM jobs WHERE state='sent' AND reply=? AND owner=?""",
            (parent, token(buyer)),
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
            return (
                self.db.execute(
                    "UPDATE jobs SET state='sending',reply=?,context=? WHERE uid=? AND state='queued'",
                    (reply, context, self.uid),
                ).rowcount
                == 1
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
