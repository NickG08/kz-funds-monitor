"""Consumer price index of Kazakhstan, monthly, from the Bureau of National Statistics (stat.gov.kz).

The table «Индекс потребительских цен и его составляющие за 2022-2026гг.» on the prices' dynamic tables page
gives, for each month: the index to the previous month, to December of the previous year and to the same month
a year before, in percent. The file's link is found on that page by the table's title (its number can change
when a year is added).

The month-to-month figures are rounded to 0.1, so chaining twelve of them can miss the published annual figure by
up to 0.35 point; cumulative inflation is therefore built from the «to December» figures, which do not compound
that rounding. Checked 02.12.2026 against the Bureau's 2008-2025 monthly table (48 months), its 2026 regional table
(11 months), the National Bank's indicator board (10 months of 2026) and the Bureau's November 2026 release: all equal.
"""

from __future__ import annotations

import io
import re

import openpyxl
import pandas as pd

from kzfunds import http

PAGE = "https://stat.gov.kz/ru/industries/economy/prices/dynamic-tables/?period=month"
TITLE = r"Индекс потребительских цен и его составляющие"
_MONTHS = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
           "ноябрь", "декабрь"]


def file_url(page: str) -> str:
    """The link of the table titled TITLE: the first file link after the title on the page."""
    m = re.search(TITLE, page)
    if not m:
        raise ValueError("no CPI table on the Bureau's page")
    f = re.search(r"/api/iblock/element/(\d+)/file/ru/", page[m.end():])
    if not f:
        raise ValueError("no link for the CPI table")
    return f"https://stat.gov.kz/api/iblock/element/{f.group(1)}/file/ru/"


def parse(content: bytes) -> pd.DataFrame:
    """month (YYYY-MM), mom, dec, yoy - indexes in percent (100.8 = +0.8%), all goods and services."""
    ws = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True).worksheets[0]
    year, rows = None, []
    for r in ws.iter_rows(values_only=True):
        if not r or r[0] is None:
            continue
        s = str(r[0]).strip().lower()
        if re.fullmatch(r"20\d\d", s):
            year = int(s)
            continue
        if year and s in _MONTHS and len(r) > 9 and r[1] is not None:
            rows.append({"month": f"{year}-{_MONTHS.index(s) + 1:02d}", "mom": float(r[1]), "dec": float(r[5]),
                         "yoy": float(r[9])})
    if not rows:
        raise ValueError("no months in the CPI table")
    return pd.DataFrame(rows)


def fetch() -> pd.DataFrame:
    return parse(http.get(file_url(http.get_text(PAGE))).content)


def index_levels(df: pd.DataFrame) -> dict[str, float]:
    """Month -> price level at the month's end, December before the first year = 100. Within a year from the
    «to December» figure, across years by chaining the Decembers - no compounding of the monthly rounding."""
    df = df.sort_values("month")
    out, dec_level = {}, 100.0
    for year, g in df.groupby(df["month"].str[:4]):
        for m, d in zip(g["month"], g["dec"]):
            out[m] = dec_level * d / 100
        if (g["month"].str[5:] == "12").any():
            dec_level = out[f"{year}-12"]
    return out
