"""Charts that carry their data in a `data-plot` attribute.

Three dialects:
  Halyk     JSON {"KZT": {"share": [{x: "YYYY-MM-DD", y}], "na": [...]}, "USD": {...}}
  Centras   JSON {"KZT": [{x: unix, y}], "USD": [...]} - unit price only
  Standard, UD Capital
            a compressed form "[Ox<unix>a<unit>b<net assets>C Ox...}]"
            (UD Capital: "Ox<unix>y<unit>C", no net assets)
"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime, timedelta

from kzfunds import http
from kzfunds.sources import frame

_ATTR = re.compile(r'data-plot="([^"]*)"')
_POINT = re.compile(r"x(\d+)((?:[aby][-+0-9.eE]+)+)")
_FIELD = re.compile(r"([aby])([-+0-9.eE]+)")


def extract(page: str) -> str:
    m = _ATTR.search(page)
    if not m:
        raise ValueError("no data-plot attribute on the page")
    return html.unescape(m.group(1))


def unix_day(ts: int | float):
    """Unix time -> calendar day. The sites stamp midnight either in UTC or
    in Almaty time (18:00 UTC the day before); rounding to the nearest
    midnight gives the intended day for both."""
    return (datetime.fromtimestamp(int(ts), UTC) + timedelta(hours=12)).date()


def parse_halyk(raw: str, currency: str):
    data = json.loads(raw)
    block = data.get(currency) or {}
    kzt = data.get("KZT") or {}
    rows: dict = {}
    for p in block.get("share", []):
        rows.setdefault(p["x"], {})["unit_price"] = p["y"]
    for p in block.get("na", []):
        rows.setdefault(p["x"], {})["net_assets"] = p["y"]
    for p in kzt.get("na", []):
        rows.setdefault(p["x"], {})["net_assets_kzt"] = p["y"]
    return frame([{"date": d, **v} for d, v in rows.items()])


def parse_centras(raw: str, currency: str):
    data = json.loads(raw)
    points = data.get(currency) or data.get("KZT") or []
    return frame([{"date": unix_day(p["x"]), "unit_price": p["y"]} for p in points])


def parse_compressed(raw: str):
    rows = []
    for ts, rest in _POINT.findall(raw):
        fields = dict(_FIELD.findall(rest))
        rows.append(
            {
                "date": unix_day(ts),
                "unit_price": fields.get("a", fields.get("y")),
                "net_assets": fields.get("b"),
            }
        )
    return frame(rows)


def fetch_halyk(fund):
    return parse_halyk(extract(http.get_text(fund.ref)), fund.currency)


def fetch_centras(fund):
    return parse_centras(extract(http.get_text(fund.ref)), fund.currency)


def fetch_compressed(fund):
    return parse_compressed(extract(http.get_text(fund.ref)))
