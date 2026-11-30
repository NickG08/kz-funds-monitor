"""Alatau City Invest's notices of extraordinary redemptions of units («Внеочередной выкуп паев ...»).

The manager may redeem units of its interval funds outside the quarterly windows at its own discretion (rules,
ch. 5, p. 54) and announces each such redemption in the news on its site a day or two before. A fall in the
fund's units on the announced day is then an extraordinary redemption, not an unexplained one.

The news list is ordinary pages (/news?page=N, newest first); each notice is read from its own page. The fund
and the day are taken from the notice's text, not its title: the notice of 03.06.2026 is titled «harMONEY» and
announces a redemption of doSTAR (the data agree with the text). The site's Cloudflare rejects a browser
User-Agent, as for the fund pages (see sources/alatau.py).
"""

from __future__ import annotations

import html
import logging
import re
from datetime import date

import pandas as pd

from kzfunds import http

logger = logging.getLogger("kzfunds.alatau_news")

SITE = "https://alataucityinvest.kz"
LIST = SITE + "/news?page={n}"
MAX_PAGES = 60
# Fund names as the notices print them -> fund id
FUND_NAMES = {"dostar": "alatau_dostar", "allga": "alatau_allga", "allem": "alatau_allem", "harmoney": "alatau_harmoney"}
_MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
           "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}
_ITEM = re.compile(r'(\d{2}\.\d{2}\.20\d\d)(?:(?!\d{2}\.\d{2}\.20\d\d).){0,3000}?href="(/news/[^"]+)"', re.S)


def listed(page: str) -> list[tuple[str, str]]:
    """(notice date ISO, link) of the news on one list page, each link with the date shown before it."""
    out = []
    for d, slug in _ITEM.findall(page):
        iso = f"{d[6:]}-{d[3:5]}-{d[:2]}"
        if (iso, slug) not in out:
            out.append((iso, slug))
    return out


def _text(page: str) -> str:
    page = re.sub(r"(?s)<(script|style|header|footer|nav)[^>]*>.*?</\1>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


def parse_notice(text: str) -> list[tuple[str, str]] | None:
    """[(fund id, redemption day ISO)] from a notice's text:
    «... уведомляет пайщиков ... о том, что «18» июля 2025 г. пройдет внеочередной выкуп паев ИПИФ «allEM» и «allGA».»"""
    m = re.search(r"«\s*(\d{1,2})\s*»\s+([а-яё]+)\s+(20\d\d)\s*г?\.?\s*(?:пройд[её]т|состоится)\s+внеочередн\w*\s+выкуп\w*"
                  r"\s+па[её]в([^.]*)", text, re.I)
    if not m:
        return None
    month = next((n for stem, n in sorted(_MONTHS.items(), key=lambda x: -len(x[0])) if m.group(2).lower().startswith(stem)), None)
    if not month:
        return None
    day = date(int(m.group(3)), month, int(m.group(1))).isoformat()
    funds = [FUND_NAMES[n.lower()] for n in re.findall(r"«\s*([A-Za-z]+)\s*»", m.group(4)) if n.lower() in FUND_NAMES]
    return [(f, day) for f in dict.fromkeys(funds)] or None


def fetch(since: str, known: set[str] = frozenset()) -> pd.DataFrame:
    """Notices of extraordinary redemptions dated since `since`, except the links in `known`.
    Columns: fund_id, redeem_date, notice_date, url."""
    rows = []
    for n in range(1, MAX_PAGES + 1):
        items = listed(http.get_text(LIST.format(n=n), agent="curl"))
        if not items:
            break
        for notice_date, slug in items:
            if notice_date < since or "vneocherednoi-vikup-paev" not in slug or SITE + slug in known:
                continue
            got = parse_notice(_text(http.get_text(SITE + "/ru" + slug, agent="curl")))
            if not got:
                logger.warning("Alatau notice %s: no fund or day in the text", slug)
                continue
            rows += [{"fund_id": f, "redeem_date": d, "notice_date": notice_date, "url": SITE + slug} for f, d in got]
        if min(d for d, _ in items) < since:
            break
    return pd.DataFrame(rows, columns=["fund_id", "redeem_date", "notice_date", "url"])


def collect(fetched_at: str) -> pd.DataFrame:
    """New notices, appended to the table alatau_notices; the ones in alatau_notices.csv (read by hand) and in the
    table are not read again. The list is walked back to a month before the newest notice already held."""
    from pathlib import Path

    from kzfunds import db

    held = []
    path = Path(__file__).resolve().parent.parent / "alatau_notices.csv"
    if path.exists():
        held.append(pd.read_csv(path))
    auto = db.read("alatau_notices")
    if not auto.empty:
        held.append(auto)
    held = pd.concat(held, ignore_index=True) if held else pd.DataFrame(columns=["notice_date", "url"])
    since = (pd.Timestamp(held["notice_date"].max()) - pd.Timedelta(days=30)).date().isoformat() if len(held) else "2023-10-01"
    new = fetch(since, set(held["url"]))
    if not new.empty:
        db.append("alatau_notices", new.assign(fetched_at=fetched_at))
    return new
