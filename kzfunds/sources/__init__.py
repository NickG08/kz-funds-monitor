"""One parser per site format. Each `fetch(fund)` returns a frame with the
columns of COLUMNS, one row per date, in the fund's currency."""

from __future__ import annotations

import pandas as pd

COLUMNS = ["date", "unit_price", "net_assets", "net_assets_kzt"]


def frame(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=COLUMNS)
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    for c in COLUMNS[1:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def fetch(fund) -> pd.DataFrame:
    from kzfunds.sources import alatau, bcc, dataplot, forte, freedom

    parsers = {
        "halyk": dataplot.fetch_halyk,
        "centras": dataplot.fetch_centras,
        "standard": dataplot.fetch_compressed,
        "udc": dataplot.fetch_compressed,
        "bcc_history": bcc.fetch_history,
        "bcc_current": bcc.fetch_current,
        "bcc_graph": bcc.fetch_graph,
        "alatau": alatau.fetch,
        "freedom": freedom.fetch,
        "forte": forte.fetch,
    }
    return parsers[fund.source](fund)
