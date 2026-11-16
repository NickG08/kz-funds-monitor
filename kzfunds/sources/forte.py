"""ForteFinance, TABYS Capital: no chart data, only a monthly PDF report per
month. The report's key figures table gives the unit price and the net
assets in USD and in KZT on the last day of the month."""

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
