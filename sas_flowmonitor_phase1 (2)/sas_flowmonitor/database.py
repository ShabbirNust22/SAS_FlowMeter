"""SQLite + daily CSV logging."""
import csv
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).parent
DB_FILE = BASE / "data" / "flowmonitor.db"
CSV_DIR = BASE / "data"


def _conn():
    DB_FILE.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(DB_FILE)
    c.execute("""CREATE TABLE IF NOT EXISTS readings(
        ts TEXT NOT NULL, tag TEXT, flow_m3h REAL, totalizer_m3 REAL,
        current_mA REAL, status_word INTEGER, source TEXT)""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_ts ON readings(ts)")
    return c


def log_reading(tag: str, v: dict, source: str):
    ts = datetime.now().astimezone().isoformat(timespec="seconds")
    row = (ts, tag, v.get("flow_m3h"), v.get("totalizer_m3"), v.get("current_mA"),
           int(v.get("status_word") or 0), source)
    with _conn() as c:
        c.execute("INSERT INTO readings VALUES (?,?,?,?,?,?,?)", row)
    f = CSV_DIR / f"{tag}_{ts[:10]}.csv"
    new = not f.exists()
    with f.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["timestamp", "tag", "flow_m3h", "totalizer_m3", "current_mA", "status_word", "source"])
        w.writerow(row)


def read_history(limit: int = 5000) -> pd.DataFrame:
    with _conn() as c:
        df = pd.read_sql_query("SELECT * FROM readings ORDER BY ts DESC LIMIT ?", c, params=(limit,))
    return df.iloc[::-1].reset_index(drop=True)
