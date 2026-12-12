"""Single writer, one durable reservation per physical attempt and immutable raw replies."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import sqlite3
import time
import zlib

from monopoly_arena import financing

from .funding import check_endpoint, require
from .prepare import digest


def utc():
    return datetime.now(timezone.utc).isoformat()


def initialize(path, plan_sha):
    # The containing directory was created exclusively. Never silently create a
    # replacement database after interrupted collection or missing evidence.
    with path.open("xb"):
        pass
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE opening (plan TEXT PRIMARY KEY, directory TEXT NOT NULL);
            CREATE TABLE checks (id INTEGER PRIMARY KEY, route TEXT, checked TEXT, body BLOB, sha TEXT);
            CREATE TABLE prompts (sha TEXT PRIMARY KEY, body BLOB NOT NULL);
            CREATE TABLE attempts (
                seq INTEGER PRIMARY KEY, slot INTEGER NOT NULL, route TEXT NOT NULL,
                step INTEGER NOT NULL, decision TEXT NOT NULL UNIQUE, reserve TEXT NOT NULL,
                prompt TEXT NOT NULL REFERENCES prompts, price_check INTEGER NOT NULL REFERENCES checks,
                started TEXT NOT NULL, UNIQUE(slot, route, step)
            );
            CREATE TABLE receipts (
                seq INTEGER PRIMARY KEY REFERENCES attempts, code INTEGER NOT NULL, body BLOB NOT NULL,
                sha TEXT NOT NULL, error TEXT, elapsed_ns INTEGER NOT NULL, finished TEXT NOT NULL
            );
            CREATE TABLE closure (id INTEGER PRIMARY KEY CHECK (id = 1), reason TEXT, closed TEXT, replay TEXT);
        """)
        db.execute("INSERT INTO opening VALUES (?, ?)", (plan_sha, str(path.resolve().parent)))


@contextmanager
def locked(path, plan_sha, *, writer=False):
    mode = "rw" if writer else "ro"
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True, timeout=0)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        if writer:
            db.execute("PRAGMA synchronous = FULL")
            db.execute("PRAGMA locking_mode = EXCLUSIVE")
            db.execute("BEGIN EXCLUSIVE")
            db.commit()  # Keep the exclusive OS lock across commits, including during each POST.
        opening, = db.execute("SELECT plan, directory FROM opening")
        require(opening["plan"] == plan_sha, "Ledger does not belong to this plan")
        if writer:
            require(opening["directory"] == str(path.resolve().parent), "Refusing to send from a copied ledger")
        yield db


def is_closed(db):
    row = db.execute("SELECT reason FROM closure").fetchone()
    return row["reason"] if row else None


def check_catalog(db, routes):
    """Verify saved pricing evidence once per snapshot, including on replay."""
    checked = {}
    for row in db.execute("SELECT * FROM checks"):
        raw = zlib.decompress(row["body"])
        require(digest(raw) == row["sha"], "Corrupt pricing snapshot")
        check_endpoint(routes[row["route"]], raw)
        checked[row["id"]] = row["route"]
    return checked


class Sender:
    """All routes must clear preflight before the first request or an hourly refresh."""

    def __init__(self, db, client, routes):
        self.db = db
        self.client = client
        self.routes = routes
        self.expires = 0
        self.checks = {}

    def refresh(self):
        if time.monotonic() < self.expires:
            return
        for route in self.routes:
            raw = financing.endpoints(self.client, route["model"])
            check_endpoint(route, raw)
            with self.db:
                cursor = self.db.execute("INSERT INTO checks(route,checked,body,sha) VALUES (?,?,?,?)",
                                         (route["name"], utc(), zlib.compress(raw), digest(raw)))
            self.checks[route["name"]] = cursor.lastrowid
        self.expires = time.monotonic() + 3600

    def send(self, key, body):
        self.refresh()
        seq, _, route, _, _, _, sha = key
        with self.db:
            if self.db.execute("SELECT 1 FROM prompts WHERE sha=?", (sha,)).fetchone() is None:
                self.db.execute("INSERT INTO prompts VALUES (?, ?)", (sha, zlib.compress(body)))
            self.db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?)",
                            (*key, self.checks[route], utc()))
        start = time.monotonic_ns()
        code, raw, error = financing.complete(self.client, body)
        elapsed = time.monotonic_ns() - start
        with self.db:
            self.db.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?,?)",
                            (seq, code, zlib.compress(raw), digest(raw), error, elapsed, utc()))
        return code, raw, error


def records(db):
    """An inner join could silently hide a missing response or request blob."""
    require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "Broken ledger reference")
    yield from db.execute("""
        SELECT a.*, p.body AS request, r.code, r.body AS response, r.sha AS receipt_sha,
               r.error, r.elapsed_ns, r.finished
        FROM attempts a LEFT JOIN prompts p ON p.sha=a.prompt LEFT JOIN receipts r ON a.seq=r.seq
        ORDER BY a.seq
    """)


def unpack(row, key, body, checked):
    actual = tuple(row[k] for k in ("seq", "slot", "route", "step", "decision", "reserve", "prompt"))
    require(actual == key and row["price_check"] in checked
            and checked[row["price_check"]] == row["route"], "Attempt is out of order or changed")
    require(row["request"] is not None and zlib.decompress(row["request"]) == body,
            "Request differs from replay")
    if row["response"] is None:
        return b""
    raw = zlib.decompress(row["response"])
    require(digest(raw) == row["receipt_sha"] and row["elapsed_ns"] >= 0, "Corrupt receipt")
    return raw
