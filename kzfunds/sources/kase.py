"""KASE quotes for listed funds: last deal price, best bid and offer.

KASE's API gives mutual fund units only their current card
(/api/instruments/mifs/{code}); there is no deal history for them.
"""

from __future__ import annotations

import logging

from kzfunds import http

logger = logging.getLogger("kzfunds.kase")

URL = "https://kase.kz/api/instruments/mifs/{code}"


def parse(card: dict) -> dict:
    return {
        "kase": card.get("code"),
        "price": card.get("price"),
        "best_bid": card.get("best_bid"),
        "best_offer": card.get("best_offer"),
        "quote_currency": card.get("currency_type"),
        "last_deal_at": card.get("date0"),
        "isin": (card.get("ticker") or {}).get("nin"),
    }


def fetch(code: str) -> dict | None:
    try:
        return parse(http.get(URL.format(code=code)).json())
    except Exception as e:
        logger.warning("KASE %s: %s", code, e)
        return None
