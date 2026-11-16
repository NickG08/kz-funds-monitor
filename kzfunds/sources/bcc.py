"""BCC Invest: a Nuxt site whose data sits in the __NUXT_DATA__ script.

Nuxt serialises the payload as one flat array; objects hold indexes into
that array instead of values. The two oldest funds' pages (/l/val, /l/rb)
carry the full daily history (date, cost_currency, assets_currency,
assets_kzt). The other funds publish only today's unit price, on the
/ipif listing - their history is built up by storing a snapshot each run.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache

from kzfunds import http
from kzfunds.sources import frame

LISTING = "https://www.bcc-invest.kz/ipif"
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
