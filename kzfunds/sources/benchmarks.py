"""Benchmarks for comparison, from the National Bank's open data API
(data.nationalbank.kz/api/v1): the base rate decisions and the daily
indicator board (annual inflation, base rate, TONIA).

The indicator board goes back only to February 2026 and carries annual
inflation, not a monthly price index, so inflation is compared over the
last 12 months only. A full monthly CPI series is at the statistics
bureau (stat.gov.kz) - not connected yet.
"""

from __future__ import annotations

from datetime import date

import logging
import re

import pandas as pd

from kzfunds import http

logger = logging.getLogger("kzfunds.benchmarks")

API = "https://data.nationalbank.kz/api/v1/data/"


DECISIONS = "https://nationalbank.kz/ru/news/grafik-prinyatiya-resheniy-po-bazovoy-stavke"


def _site_decisions(years: list[int]) -> list[dict]:
    """Decisions from the yearly tables on nationalbank.kz (the API starts in 2025)."""
    page = http.get_text(DECISIONS)
    links = dict(re.findall(r'rubrics/(\d+)"[^>]*>\s*(\d{4})\s*<', page))
    by_year = {int(y): rid for rid, y in links.items()}
    rows = []
    for year in years:
        if year not in by_year:
            continue
        html = http.get_text(f"{DECISIONS}/rubrics/{by_year[year]}")
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
            cells = [re.sub(r"<[^>]+>|&nbsp;|\s+", " ", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
            if len(cells) > 1 and re.fullmatch(r"\d\d\.\d\d\.\d{4}", cells[0]) and re.fullmatch(r"[\d,.]+", cells[1]):
                d, m, y = cells[0].split(".")
                rows.append({"date": f"{y}-{m}-{d}", "rate": float(cells[1].replace(",", "."))})
    return rows


def base_rate(since: date | None = None) -> pd.DataFrame:
    """Every base rate decision: effective date, rate in % a year. From the open data API; when the API does not
    answer (it dropped connections for days in 11.2026), from the yearly tables on nationalbank.kz alone - the two
    agree on every decision since 2023 (checked 02.12.2026)."""
    try:
        rows = [{"date": r["effectiveDate"], "rate": float(r["rate"])} for r in http.get(API + "base-rate").json()]
    except Exception as e:
        logger.warning("Base rate API failed (%s); taking the decisions from nationalbank.kz", e)
        first = (since or date(date.today().year - 3, 1, 1)).year - 1
        rows = _site_decisions(list(range(first, date.today().year + 1)))
        if not rows:
            raise
    first_api = min(r["date"] for r in rows) if rows else "9999"
    if since and since.isoformat() < first_api:
        rows += [r for r in _site_decisions(list(range(since.year - 1, int(first_api[:4]) + 1))) if r["date"] < first_api]
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def indicators(since: date) -> pd.DataFrame:
    rows = http.get(API + "indicators", params={"from": since.isoformat(), "to": date.today().isoformat()}).json()
    df = pd.DataFrame(rows)
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"]).dt.date
    return df.sort_values("date").reset_index(drop=True) if not df.empty else df
