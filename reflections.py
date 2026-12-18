"""Index completed trade outcomes by audit hash for repeatable reviews."""
import sqlite3
from pathlib import Path
import audit

DATABASE = Path(__file__).with_name("reflections.sqlite")

def sync():
    events = audit.get_trade_history()
    if not audit.verify_chain()["chain_valid"]:
        raise ValueError("Audit verification failed")
    with sqlite3.connect(DATABASE) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS reflections (
            audit_hash TEXT PRIMARY KEY, occurred_at TEXT, trade_number INTEGER,
            structure TEXT, exit_reason TEXT, realized_pnl REAL
        )""")
        db.executemany("INSERT OR IGNORE INTO reflections VALUES (?,?,?,?,?,?)", [
            (e["hash"],e["timestamp"],e.get("trade_number"),e.get("structure"),e.get("exit_reason"),e.get("pnl"))
            for e in events if e.get("event")=="EXIT"
        ])

def recent(limit=5):
    if not DATABASE.is_file():
        return []
    with sqlite3.connect(DATABASE.as_uri()+"?mode=ro",uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM reflections ORDER BY occurred_at DESC LIMIT ?", (limit,))
        return [dict(row) for row in rows]

if __name__ == "__main__":
    sync()
