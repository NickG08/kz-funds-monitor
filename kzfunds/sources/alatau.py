"""Alatau City Invest: a Next.js site. The daily history (historicalData:
date, costAmount, netAmount) arrives in the self.__next_f.push([1, "..."])
chunks of the page. Its Cloudflare rejects a browser User-Agent."""

from __future__ import annotations

import json
import re

from kzfunds import http
from kzfunds.sources import frame

_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.S)
_OBJ = re.compile(r'\{[^{}]*"costAmount"[^{}]*\}')


def parse(page: str):
    flight = "".join(json.loads(f'"{c}"') for c in _CHUNK.findall(page))
    rows = []
    for raw in _OBJ.findall(flight):
        o = json.loads(raw)
        rows.append(
            {"date": str(o.get("date", ""))[:10], "unit_price": o.get("costAmount"), "net_assets": o.get("netAmount")}
        )
    if not rows:
        raise ValueError("no historicalData on the page")
    return frame(rows).drop_duplicates("date", keep="last")


def fetch(fund):
    return parse(http.get_text(fund.ref, agent="curl"))
