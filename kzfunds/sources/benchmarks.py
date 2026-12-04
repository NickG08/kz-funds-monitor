"""Benchmarks for comparison, from the National Bank's open data API
(data.nationalbank.kz/api/v1): the base rate decisions and the daily
indicator board (annual inflation, base rate, TONIA).

The indicator board goes back only to February 2026 and carries annual
inflation, not a monthly price index, so inflation is compared over the
last 12 months only. A full monthly CPI series is at the statistics
bureau (stat.gov.kz) - not connected yet.
"""

from __future__ import annotations

from datetime import date, timedelta

import logging
import re

import pandas as pd

from kzfunds import http

logger = logging.getLogger("kzfunds.benchmarks")

API = "https://data.nationalbank.kz/api/v1/data/"


DECISIONS = "https://nationalbank.kz/ru/news/grafik-prinyatiya-resheniy-po-bazovoy-stavke"
RELEASES = "https://nationalbank.kz/ru/news/press-relizy"
# Public holidays of Kazakhstan with a fixed date; one on a Saturday or Sunday moves to the next working day.
# Kurban ait (lunar) and the government's one-off transfers are not here - see release_effective_date.
_HOLIDAYS = [(1, 1), (1, 2), (3, 8), (3, 21), (3, 22), (3, 23), (5, 1), (5, 7), (5, 9), (7, 6), (8, 30), (10, 25),
             (12, 16)]
_RELEASE = re.compile(r"базов\w*\s+ставк\w*\s+(?:до|на\s+уровне)\s+(\d+(?:,\d+)?)\s*%")


def _yearly_links(page: str) -> dict[int, str]:
    """Year -> rubric id of the yearly sub-pages linked from a section's page."""
    return {int(y): rid for rid, y in re.findall(r'rubrics/(\d+)"[^>]*>\s*(\d{4})\s*<', page)}


def _site_decisions(years: list[int]) -> list[dict]:
    """Decisions from the yearly tables on nationalbank.kz: the date the rate took effect, the rate.
    The 2022 table writes dates with a space before the year («26.04 .2022»)."""
    by_year = _yearly_links(http.get_text(DECISIONS))
    rows = []
    for year in years:
        if year not in by_year:
            continue
        rows += parse_decisions_table(http.get_text(f"{DECISIONS}/rubrics/{by_year[year]}"))
    return rows


def parse_decisions_table(html: str) -> list[dict]:
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S):
        cells = [re.sub(r"<[^>]+>|&nbsp;|\s+", " ", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(cells) < 2:
            continue
        day = re.sub(r"\s", "", cells[0])
        if re.fullmatch(r"\d\d\.\d\d\.\d{4}", day) and re.fullmatch(r"\d+(?:[,.]\d+)?", cells[1]):
            d, m, y = day.split(".")
            rows.append({"date": f"{y}-{m}-{d}", "rate": float(cells[1].replace(",", "."))})
    return rows


def _days_off(year: int) -> set[date]:
    hol = {date(year, m, d) for m, d in _HOLIDAYS if (m, d) != (10, 25) or year >= 2025}  # Republic Day since 2025
    out = set(hol)
    for h in sorted(hol):
        if h.weekday() >= 5:
            x = h
            while x.weekday() >= 5 or x in out:
                x += timedelta(days=1)
            out.add(x)
    return out


def release_effective_date(announced: date) -> date:
    """A decision takes effect on the next working day after its press release. Checked on the 32 decisions of
    2022-2025 against the yearly tables: 29 agree; off are the emergency rise of 24.02.2022 (same day), 05.07.2023
    (a transferred day off) and 05.06.2025 (Kurban ait) - a day or two late. So the date is provisional: a table
    or the API replace it (merge_decisions)."""
    d = announced + timedelta(days=1)
    while d.weekday() >= 5 or d in _days_off(d.year):
        d += timedelta(days=1)
    return d


def parse_release_list(html: str) -> list[dict]:
    """Base rate decisions from one page of the press releases' list: announcement date, rate, link."""
    rows = []
    for item in re.split(r'<div class="posts__item">', html)[1:]:
        title = re.search(r'posts__title">\s*<a href="([^"]+)"[^>]*>(.*?)</a>', item, re.S)
        day = re.search(r"(\d\d)\.(\d\d)\.(20\d\d)", item)
        m = title and _RELEASE.search(re.sub(r"\s+", " ", title.group(2)))
        if m and day:
            rows.append({"announced": f"{day[3]}-{day[2]}-{day[1]}", "rate": float(m[1].replace(",", ".")),
                         "url": title.group(1)})
    return rows


def _release_decisions(years: list[int]) -> list[dict]:
    """Decisions from the press releases of the given years, dated by release_effective_date."""
    by_year = _yearly_links(http.get_text(RELEASES))
    rows = []
    for year in years:
        if year not in by_year:
            continue
        for n in range(1, 20):
            page = http.get_text(f"{RELEASES}/rubrics/{by_year[year]}?page={n}")
            rows += parse_release_list(page)
            if f"page={n + 1}" not in page:
                break
    return [{"date": release_effective_date(date.fromisoformat(r["announced"])).isoformat(), "rate": r["rate"],
             "source": "release"} for r in rows]


def merge_decisions(held: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Decisions held so far plus the ones just read. A source that answers with less (the NB took its 2026 table
    down on 04.12.2026 and the whole year was lost) never removes a held decision; a decision read again replaces
    the held one of that date; one from a table or the API drops a press release's provisional date within a week
    of it (the same decision, dated from the release)."""
    cols = ["date", "rate", "source"]
    def norm(d):
        d = d.reindex(columns=cols).astype({"source": object})
        return d.fillna({"source": "table"})
    held, new = norm(held), norm(new)
    df = pd.concat([held, new], ignore_index=True).astype({"date": str, "rate": float})
    df = df.drop_duplicates("date", keep="last")
    official = pd.to_datetime(df.loc[df["source"] != "release", "date"])
    def superseded(r):
        return r["source"] == "release" and ((official - pd.Timestamp(r["date"])).abs() <= pd.Timedelta(days=7)).any()
    df = df[~df.apply(superseded, axis=1)] if len(df) else df
    return df.sort_values("date").reset_index(drop=True)


def base_rate(since: date | None = None) -> pd.DataFrame:
    """Base rate decisions: effective date, rate in % a year, source (api, table, release). From the open data
    API; when the API does not answer (it dropped connections for days in 11.2026), from the yearly tables on
    nationalbank.kz - the two agree on every decision since 2023 (checked 02.12.2026). A year whose table is empty
    (2026 on 04.12.2026), and any decision announced after the last one read, come from the press releases."""
    today = date.today()
    first = (since or date(today.year - 3, 1, 1)).year - 1
    try:
        rows = [{"date": r["effectiveDate"], "rate": float(r["rate"]), "source": "api"}
                for r in http.get(API + "base-rate").json()]
    except Exception as e:
        logger.warning("Base rate API failed (%s); taking the decisions from nationalbank.kz", e)
        rows = []
    first_api = min((r["date"] for r in rows), default="9999")
    if first_api[:4] > str(first):
        site = [dict(r, source="table") for r in _site_decisions(list(range(first, min(int(first_api[:4]), today.year) + 1)))]
        rows += [r for r in site if r["date"] < first_api]
    years_held = {int(r["date"][:4]) for r in rows}
    last = max((r["date"] for r in rows), default="")
    missing = [y for y in range(max(first, 2022), today.year + 1) if y not in years_held or y == today.year]
    try:
        released = _release_decisions(missing)
    except Exception as e:
        logger.warning("Base rate press releases failed: %s", e)
        released = []
    for r in released:
        if int(r["date"][:4]) not in years_held or r["date"] > last:
            rows.append(r)
    if not rows:
        raise RuntimeError("no base rate decisions from the API, the tables or the press releases")
    df = merge_decisions(pd.DataFrame(), pd.DataFrame(rows))
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df


def indicators(since: date) -> pd.DataFrame:
    rows = http.get(API + "indicators", params={"from": since.isoformat(), "to": date.today().isoformat()}).json()
    df = pd.DataFrame(rows)
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"]).dt.date
    return df.sort_values("date").reset_index(drop=True) if not df.empty else df
