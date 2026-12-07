"""ForteFinance, TABYS Capital.

The fund page draws its chart from two arrays written into the page's script:
`dataByCurrency` - the unit price in USD for every day since August 2021 - and
`dataByCurrencySecond` - net assets in USD. That is the source.

The monthly PDF reports are the fallback when the chart is gone. Their text
gives the month-end figures only from April 2026 (key figures table, or the
regulator's form "Отчет по инвестиционным фондам"); older reports carry the
form as a picture.
"""

from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from datetime import date, timedelta
from urllib.parse import unquote, urljoin

import pandas as pd

from kzfunds import config, http
from kzfunds.sources import frame, rates

logger = logging.getLogger("kzfunds.forte")

# ['2021-08-01 00:00:00', 996.03503]
_POINT = re.compile(r"\[\s*'(\d{4}-\d{2}-\d{2})[^']*'\s*,\s*(-?\d+(?:[.,]\d+)?)\s*\]")


def _array(page: str, name: str) -> dict[str, float]:
    m = re.search(r"var\s+" + name + r"\s*=\s*\[", page)
    if not m:
        return {}
    end = page.find("];", m.end())
    return {d: float(v.replace(",", ".")) for d, v in _POINT.findall(page[m.end():end])}


# The chart's dates are not always the dates of the figures. The fund's value barely moves on Saturday and Sunday,
# so the quiet days of the week show where a series stands: in the page of 07.12.2026 the unit price was quiet on
# Friday and Saturday up to 12.05.2024 (each figure dated a day early) and on Saturday and Sunday from 13.05.2024;
# net assets were quiet on Thursday and Friday up to 11.05.2024 (two days early), on Friday and Saturday from
# 13.05.2024 to 01.10.2024 (a day early), right from 03.10.2024; the points of 13.05.2024 (price) and 12.05.2024
# (net assets) repeat the day before. Moved back to their days, the units (net assets / price) hold to a millionth
# between redemptions, the redemptions fall on the rules' dates (25.01, 25.04.2024) and the 10.06.2024 notice and
# match the depository (230 units on 25.01.2024), and the year-to-date returns equal the manager's monthly reports
# from 10.2023 on. Before 2023 the lag was longer and changed (2-3 days); those points are not taken (the monitor's
# window starts in 11.2023). (first date, last date, days to add) as the page dates them.
CHART_FROM = "2023-01-01"
PRICE_SHIFTS = [(CHART_FROM, "2024-05-12", 1)]
ASSETS_SHIFTS = [(CHART_FROM, "2024-05-11", 2), ("2024-05-13", "2024-10-01", 1)]
# repeats of the day before, dropped
PRICE_DROP, ASSETS_DROP = {"2024-05-13"}, {"2024-05-12"}


def _redate(points: dict[str, float], shifts, drop) -> dict[str, float]:
    out = {}
    for d, v in sorted(points.items()):
        if d < CHART_FROM or d in drop:
            continue
        k = next((n for a, b, n in shifts if a <= d <= b), 0)
        day = (date.fromisoformat(d) + timedelta(days=k)).isoformat() if k else d
        out.setdefault(day, v)
    return out


def parse_chart(page: str) -> pd.DataFrame:
    """Daily unit price and net assets (both USD) from the page's chart data, each on its own day (see above)."""
    price = _redate(_array(page, "dataByCurrency"), PRICE_SHIFTS, PRICE_DROP)
    assets = _redate(_array(page, "dataByCurrencySecond"), ASSETS_SHIFTS, ASSETS_DROP)
    rows = [{"date": d, "unit_price": p, "net_assets": assets.get(d)} for d, p in sorted(price.items())]
    return frame(rows)


_PDF = re.compile(r'href="[^"]*?(storage/app/media/actives/docs/reports/(\d{4})/[^"]*\.pdf)"')
SITE = "https://finance.forte.kz/"
_ASOF = re.compile(r"на\s+(\d{2})\.(\d{2})\.(\d{4})")


def _number(text: str) -> float | None:
    text = text.replace("\xa0", " ").replace(" ", "").replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return None


def _figure(text: str, label: str) -> float | None:
    # Numbers use spaces between thousands; stop at the end of the line.
    m = re.search(re.escape(label) + r"[ \xa0]+(\d{1,3}(?:[ \xa0]\d{3})*(?:,\d+)?)", text)
    return _number(m.group(1)) if m else None


# The regulator's form "Отчет по инвестиционным фондам": the fund's row holds
# units outstanding, then the unit price in thousands of tenge at the start
# and at the end of the period, then the yield.
_FORM_ROW = re.compile(r"ИПИФ\s*«TABYS[^\n]*\n[ \t]*(\d+\.\d+)[ \t]+(\d+\.\d+)[ \t]+(\d+\.\d+)[ \t]+(-?\d+\.\d+)")


def parse_report(text: str) -> dict | None:
    """Two text layouts. Since mid-2026: a key figures table in USD and KZT.
    Before that: the regulator's form, prices in tenge only. Reports whose
    pages are pictures have no text and give nothing."""
    asof = _ASOF.search(text)
    if not asof:
        return None
    day = f"{asof.group(3)}-{asof.group(2)}-{asof.group(1)}"
    price = _figure(text, "Стоимость пая, USD")
    if price is not None:
        return {
            "date": day,
            "unit_price": price,
            "net_assets": _figure(text, "СЧА, USD"),
            "net_assets_kzt": _figure(text, "СЧА, KZT"),
        }
    m = _FORM_ROW.search(text)
    if m:
        units, end_price = float(m.group(1)), float(m.group(3)) * 1000
        # "на 01.06.2026" is the start of 1 June: the figures are May's close.
        close = date.fromisoformat(day) - timedelta(days=1)
        return {"date": close.isoformat(), "unit_price_kzt": end_price, "net_assets_kzt": units * end_price}
    return None


def report_links(page: str, base: str, since_year: int) -> list[str]:
    links = []
    for href, year in _PDF.findall(page):
        if int(year) >= since_year:
            links.append(urljoin(SITE, href))
    return list(dict.fromkeys(links))


def _pdf_text(url: str) -> str:
    content = http.get(url).content
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(content)
        f.flush()
        out = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, timeout=60)
    return out.stdout.decode("utf-8", errors="replace")


def fetch(fund):
    page = http.get_text(fund.ref)
    chart = parse_chart(page)
    if len(chart) > 30:
        return chart
    logger.warning("TABYS: no chart data on the page, falling back to the monthly reports")
    since = date.today().year - config.HISTORY_YEARS
    rows = []
    for url in report_links(page, fund.ref, since):
        try:
            row = parse_report(_pdf_text(url))
        except Exception as e:  # one unreadable report must not cost the rest
            logger.warning("TABYS report %s: %s", unquote(url), e)
            continue
        if row:
            rows.append(row)
        else:
            logger.info("TABYS report %s: no text figures (pages are pictures)", unquote(url.rsplit("/", 1)[-1]))
    return frame(_to_usd(rows))


def _to_usd(rows: list[dict]) -> list[dict]:
    """The older reports give tenge only; convert at the NBRK rate of the day."""
    need = [r for r in rows if "unit_price_kzt" in r]
    if not need:
        return rows
    days = [date.fromisoformat(r["date"]) for r in need]
    usd = rates.fetch(min(days) - timedelta(days=7), max(days), ("USD",))
    usd["date"] = pd.to_datetime(usd["date"])
    usd = usd.set_index("date")["USD"].sort_index()
    for r in need:
        rate = usd[: pd.Timestamp(r["date"])].iloc[-1]
        r["unit_price"] = r.pop("unit_price_kzt") / rate
        r["net_assets"] = r["net_assets_kzt"] / rate
    return rows
