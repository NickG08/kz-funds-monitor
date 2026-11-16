"""Official NBRK exchange rates (tenge per unit), from the rates report page.

One request covers a date range; the page lists a row per calendar day.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import pandas as pd

from kzfunds import http

URL = "https://nationalbank.kz/ru/exchangerates/ezhednevnye-oficialnye-rynochnye-kursy-valyut/report"
# The site's ids for the currencies.
IDS = {"USD": 5, "EUR": 6}


def _cells(row: str) -> list[str]:
    return [re.sub(r"<[^>]+>|\s+", " ", c).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]


def parse(page: str, currencies: list[str]) -> pd.DataFrame:
    start = page.find("<table")
    table = page[start : page.find("</table>", start)]
    rows = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table, re.S):
        cells = _cells(row)
        if not cells or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", cells[0]):
            continue
        # date, then (quantity, rate) per requested currency
        rec = {"date": cells[0]}
        for i, cur in enumerate(currencies):
            qty, rate = float(cells[1 + 2 * i]), float(cells[2 + 2 * i])
            rec[cur] = rate / qty
        rows.append(rec)
    df = pd.DataFrame(rows)
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"]).dt.date
    return df


def fetch(begin: date, end: date, currencies=("USD", "EUR")) -> pd.DataFrame:
    """Rates for every day from begin to end, fetched a year at a time."""
    parts = []
    cur = begin
    while cur <= end:
        stop = min(end, cur + timedelta(days=365))
        params = [("beginDate", cur.strftime("%d.%m.%Y")), ("endDate", stop.strftime("%d.%m.%Y"))]
        params += [("rates[]", IDS[c]) for c in currencies]
        r = http.get(URL, params=params)
        parts.append(parse(r.text, list(currencies)))
        cur = stop + timedelta(days=1)
    out = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    return out.drop_duplicates("date").sort_values("date").reset_index(drop=True)
