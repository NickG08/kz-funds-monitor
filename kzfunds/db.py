"""SQLite storage (SQLAlchemy, like the bond monitor).

nav      one row per fund per date. A run replaces the rows for the dates it
         fetched and leaves the rest - so funds that publish only today's
         price (BCC) build up a history run by run.
nb_nav   the National Bank's monthly net assets, replaced whole each run.
rates    NBRK rates per day.
quotes   KASE quotes, appended each run.
runs     per-fund outcome of each run.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
from sqlalchemy import create_engine, inspect, text

from kzfunds import config

_engine = None


def engine():
    global _engine
    if _engine is None:
        _engine = create_engine(config.DB_URL)
        with _engine.begin() as c:
            c.execute(text(
                "CREATE TABLE IF NOT EXISTS nav (fund_id TEXT, date TEXT, unit_price REAL, net_assets REAL, "
                "net_assets_kzt REAL, fetched_at TEXT, PRIMARY KEY (fund_id, date))"
            ))
            c.execute(text("CREATE TABLE IF NOT EXISTS rates (date TEXT PRIMARY KEY, USD REAL, EUR REAL)"))
    return _engine


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def upsert_nav(fund_id: str, df: pd.DataFrame, fetched_at: str) -> None:
    if df.empty:
        return
    out = df.copy()
    out["date"] = out["date"].astype(str)
    out.insert(0, "fund_id", fund_id)
    out["fetched_at"] = fetched_at
    rows = out.to_dict("records")
    with engine().begin() as c:
        c.execute(
            text(
                "INSERT OR REPLACE INTO nav (fund_id, date, unit_price, net_assets, net_assets_kzt, fetched_at) "
                "VALUES (:fund_id, :date, :unit_price, :net_assets, :net_assets_kzt, :fetched_at)"
            ),
            [{k: (None if pd.isna(v) else v) for k, v in r.items()} for r in rows],
        )


def upsert_rates(df: pd.DataFrame) -> None:
    if df.empty:
        return
    rows = [{"date": str(r["date"]), "USD": r.get("USD"), "EUR": r.get("EUR")} for r in df.to_dict("records")]
    with engine().begin() as c:
        c.execute(text("INSERT OR REPLACE INTO rates (date, USD, EUR) VALUES (:date, :USD, :EUR)"), rows)


def replace(table: str, df: pd.DataFrame) -> None:
    df.to_sql(table, engine(), if_exists="replace", index=False)


def append(table: str, df: pd.DataFrame) -> None:
    if df.empty:
        return
    eng = engine()
    if inspect(eng).has_table(table):
        # A column added since the table was made (e.g. runs.fixed): add it first.
        have = {c["name"] for c in inspect(eng).get_columns(table)}
        with eng.begin() as con:
            for col in df.columns:
                if col not in have:
                    con.execute(text(f'ALTER TABLE "{table}" ADD COLUMN "{col}" TEXT'))
    df.to_sql(table, eng, if_exists="append", index=False)


def read(table: str) -> pd.DataFrame:
    if not inspect(engine()).has_table(table):
        return pd.DataFrame()
    return pd.read_sql_table(table, engine())


def load_nav(fund_id: str | None = None) -> pd.DataFrame:
    sql = "SELECT * FROM nav" + (" WHERE fund_id = :f" if fund_id else "") + " ORDER BY fund_id, date"
    df = pd.read_sql(text(sql), engine(), params={"f": fund_id} if fund_id else None)
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df
