"""BCC Invest: a Nuxt site whose data sits in the __NUXT_DATA__ script.

Nuxt serialises the payload as one flat array; objects hold indexes into
that array instead of values. The two oldest funds' pages (/l/val, /l/rb)
carry the full daily history (date, cost_currency, assets_currency,
assets_kzt) - /l/val no longer does: since 12.2026 its chart loads it
after a bot check. The other funds' pages and the /ipif listing give only
today's unit price.

The chart page /graph ("Толығырақ" on /ipif) carries every fund's daily
price and net assets for the period in its address, rendered on the
server: fund=1 Валютный, 2 Разумный баланс, 5 Elite, 7 Wardat, 8 Индекс
KASE, 9 MBM, 10 Euro. Checked on 17.12.2026 against the funds' monthly
reports (net assets to 0,02%) and the prices stored before. Prices of
Wardat, Euro and the two ETF carry two decimals there, as on the listing.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache

from kzfunds import http
from kzfunds.sources import frame

LISTING = "https://www.bcc-invest.kz/ipif"
GRAPH = "https://www.bcc-invest.kz/graph"
GRAPH_FUND = {"bcc_val": 1, "bcc_rb": 2, "bcc_elite": 5, "bcc_wardat": 7, "bcc_kasx": 8, "bcc_mbm": 9, "bcc_euro": 10}
_SCRIPT = re.compile(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', re.S)


def nuxt_objects(page: str, key: str) -> list[dict]:
    """Every object in the payload that has `key`, with indexes resolved one level."""
    m = _SCRIPT.search(page)
    if not m:
        raise ValueError("no __NUXT_DATA__ on the page")
    data = json.loads(m.group(1))

    def value(v):
        return data[v] if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < len(data) else v

    return [{k: value(v) for k, v in obj.items()} for obj in data if isinstance(obj, dict) and key in obj]


def _day(text: str) -> str | None:
    """'15-11-2026' -> '2026-11-15'."""
    m = re.fullmatch(r"(\d{2})-(\d{2})-(\d{4})", str(text))
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def parse_history(page: str):
    rows = [
        {
            "date": _day(o.get("date")),
            "unit_price": o.get("cost_currency"),
            "net_assets": o.get("assets_currency"),
            "net_assets_kzt": o.get("assets_kzt"),
        }
        for o in nuxt_objects(page, "cost_currency")
    ]
    return frame(rows).drop_duplicates("date")


def parse_listing(page: str) -> dict[str, dict]:
    """Fund page path ('/l/bcc-elite') -> {'date', 'unit_price'}."""
    return {
        o["url"]: {"date": _day(o.get("date")), "unit_price": o.get("price")}
        for o in nuxt_objects(page, "price")
        if o.get("url")
    }


@lru_cache(maxsize=1)
def _listing() -> dict[str, dict]:
    return parse_listing(http.get_text(LISTING))


def fetch_history(fund):
    return parse_history(http.get_text(fund.ref))


def fetch_current(fund):
    row = _listing().get(fund.ref)
    return frame([row] if row else [])


def parse_graph(page: str):
    """The chart page's rows: a price of 0 (an ETF before its start) is no price; net assets of 0 - none."""
    rows = []
    for o in nuxt_objects(page, "cost_currency"):
        p = o.get("cost_currency")
        if not p:
            continue
        na, nk = o.get("assets_currency"), o.get("assets_kzt")
        rows.append({"date": _day(o.get("date")), "unit_price": p,
                     "net_assets": na or None, "net_assets_kzt": nk or None})
    return frame(rows).drop_duplicates("date", keep="last")


def fetch_graph(fund):
    """The daily history from the chart page over the window, plus today's price from the listing if the chart
    does not have that day yet."""
    from datetime import date, timedelta

    from kzfunds import clean

    start = clean.window_start() - timedelta(days=7)
    page = http.get_text(f"{GRAPH}?fund={GRAPH_FUND[fund.id]}&date_from={start}&date_to={date.today()}")
    df = parse_graph(page)
    if fund.source == "bcc_graph" and fund.ref in _listing():
        cur = fetch_current(fund)
        if not cur.empty and not cur["date"].isin(df["date"]).any():
            df = frame(df.to_dict("records") + cur.to_dict("records"))
    return df
