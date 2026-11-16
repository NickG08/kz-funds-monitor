"""Freedom Finance: one JSON API for both funds, keyed by category id
(37 Fixed Income USD, 32 GoodWill KZT). value is the unit price in the
fund's currency, income_value the net assets in tenge, income_value_usd
the net assets in dollars. Cloudflare rejects curl's User-Agent."""

from __future__ import annotations

from functools import lru_cache

from kzfunds import http
from kzfunds.sources import frame

API = "https://api.almaty-ffin.kz/api/ipif"


@lru_cache(maxsize=1)
def _payload() -> dict:
    return http.get(API, agent="browser").json()


def parse(payload: dict, key: str, currency: str):
    rows = []
    for r in payload.get(key, []):
        if r.get("is_active") is False:
            continue
        d, m, y = (str(r.get("date", "")).split("-") + ["", "", ""])[:3]
        kzt = r.get("income_value")
        rows.append(
            {
                "date": f"{y}-{m}-{d}",
                "unit_price": r.get("value"),
                "net_assets": r.get("income_value_usd") if currency == "USD" else kzt,
                "net_assets_kzt": kzt,
            }
        )
    # A broken row (01.01.2025 has a date in the price field) turns into NaN here.
    return frame(rows)


def fetch(fund):
    return parse(_payload(), fund.ref, fund.currency)
