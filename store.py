"""SQLite storage. One file, no server, nothing to install."""
import datetime as dt
import pathlib
import sqlite3

DB = pathlib.Path(__file__).parent / "rfqs.db"

SCHEMA = """
create table if not exists rfqs (
  id integer primary key,
  sol text not null, nsn text not null, pr text not null,
  fsc text, item text, qty integer, ui text, due text, posted text,
  pdf text, buyer text, amsc text, item_type text, setaside text, setaside_pct integer,
  status text not null default '',          -- '', 'star' or 'dismiss': the vendor's triage
  unique (sol, nsn, pr)
);
-- The high-water mark: which posting days we already hold, so a pull only fetches new days.
create table if not exists pulls (day text primary key, row_count integer, source text, fetched_at text);
create table if not exists kv (key text primary key, value text);
"""

COLS = ["sol", "nsn", "pr", "fsc", "item", "qty", "ui", "due", "posted",
        "pdf", "buyer", "amsc", "item_type", "setaside", "setaside_pct"]


def connect():
    db = sqlite3.connect(str(DB))
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def save_day(db, day, rows, source):
    """Idempotent: pulling a day twice updates rows in place and keeps the vendor's triage."""
    updates = ", ".join("%s=excluded.%s" % (c, c) for c in COLS[3:] if c != "item")
    # The live list carries the full item name and the index file a cut one: keep the longer.
    updates += ", item = case when length(excluded.item) >= length(rfqs.item) then excluded.item else rfqs.item end"
    db.executemany(
        "insert into rfqs (%s) values (%s) on conflict (sol, nsn, pr) do update set %s"
        % (", ".join(COLS), ", ".join(":" + c for c in COLS), updates),
        rows,
    )
    db.execute(
        "insert or replace into pulls values (?, ?, ?, ?)",
        (day.isoformat(), len(rows), source, dt.datetime.now().isoformat(timespec="seconds")),
    )
    db.commit()


def pulled_days(db):
    return {r["day"]: dict(r) for r in db.execute("select * from pulls")}


def visible_rfqs(db, today):
    """Open RFQs, plus anything the vendor starred or dismissed. Closed, untouched rows stay on disk."""
    return [dict(r) for r in db.execute("select * from rfqs where due >= ? or status != ''", (today,))]


def set_status(db, rfq_id, status):
    db.execute("update rfqs set status = ? where id = ?", (status, rfq_id))
    db.commit()


def get(db, key, default=""):
    row = db.execute("select value from kv where key = ?", (key,)).fetchone()
    return row["value"] if row else default


def put(db, key, value):
    db.execute("insert or replace into kv values (?, ?)", (key, value))
    db.commit()
