"""Proposal ledger. Revalidate inside an exclusive writer transaction before claiming."""

import os, sqlite3, time, json, uuid
from contextlib import contextmanager
from pathlib import Path

DB = Path(__file__).with_name("consent.sqlite")
TTL = int(os.getenv("BULLRUN_PROPOSAL_TTL_SECONDS", "300"))


class Denied(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


@contextmanager
def ledger():
    db = sqlite3.connect(DB, timeout=10)
    try:
        db.execute(
            "CREATE TABLE IF NOT EXISTS proposals(id INTEGER PRIMARY KEY AUTOINCREMENT,created REAL,payload TEXT,state TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS control(id INTEGER PRIMARY KEY,paused INTEGER)"
        )
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


def pause(value):
    with ledger() as db:
        db.execute("INSERT OR REPLACE INTO control VALUES(1,?)", (int(value),))


def stage(p):
    p["proposal_id"] = uuid.uuid4().hex
    with ledger() as db:
        return db.execute(
            "INSERT INTO proposals(created,payload,state) VALUES(?,?,'PENDING')",
            (time.time(), json.dumps(p, allow_nan=False)),
        ).lastrowid


def claim(n, decision, validate):
    if decision not in ("APPROVE", "REJECT"):
        raise Denied(400, "Invalid decision")
    with ledger() as db:
        row = db.execute(
            "SELECT created,payload FROM proposals WHERE id=? AND state='PENDING'", (n,)
        ).fetchone()
        if not row:
            raise Denied(409, "Unknown or already claimed")
        created, raw = row
        p = json.loads(raw)
        if decision == "APPROVE":
            if (
                db.execute("SELECT 1 FROM control WHERE paused=1").fetchone()
                or db.execute(
                    "SELECT 1 FROM proposals WHERE state IN ('SUBMITTING','RECONCILE')"
                ).fetchone()
            ):
                raise Denied(409, "Entries paused or reconciliation pending")
            if time.time() - created > TTL:
                raise Denied(410, "Expired")
            p = validate(p)
            if time.time() - created > TTL:
                raise Denied(410, "Expired during validation")
        db.execute(
            "UPDATE proposals SET state=?,payload=? WHERE id=?",
            ("SUBMITTING" if decision == "APPROVE" else "REJECT", json.dumps(p), n),
        )
        return p


def finish(n, status):
    with ledger() as db:
        db.execute("UPDATE proposals SET state=? WHERE id=?", (status, n))
