"""Payouts per unit (dividends) - without them a paying fund's return is understated.

Two sources:
  KASE news   managers of KASE-listed funds announce each payout there:
              "Размер дивиденда на один пай – 1,49 доллар США". Older notices
              give only the total sum; the per-unit amount is then derived
              from the units outstanding on the payout day.
  Fund rules  where the fund is not on KASE but its rules fix the payout
              (Standard - Eurobonds: 1.25% of the unit value each quarter).

The payout's ex-date is the day the unit price drops by it. The announcement
comes days later, so the ex-date is taken as the sharpest one-day fall in the
weeks before the notice.
"""

from __future__ import annotations

import logging
import re
from datetime import date

import pandas as pd

from kzfunds import http

logger = logging.getLogger("kzfunds.dividends")

NEWS = "https://kase.kz/api/news/company/{code}"
# KASE issuer codes of the managers whose funds pay out.
MANAGER_CODES = ["BCCI", "FFIN", "HFIN", "STDI", "FHJI", "CSEC"]

_CCY = [(r"доллар|USD", "USD"), (r"тенге|KZT", "KZT"), (r"евро|EUR", "EUR")]
_PER_UNIT = re.compile(r"(?:на один пай|на 1 пай)[^–\-—\d]*[–\-—]?\s*([\d\s ]+(?:[.,]\d+)?)\s*([A-Za-zА-Яа-яё]+(?:\s+США)?)")
_TOTAL = re.compile(r"(?:сумма выплат[ыа]?(?: составила)?|на общую сумму)\s*[–\-—]?\s*([\d\s ]+(?:[.,]\d+)?)\s*([A-Za-zА-Яа-яё]+(?:\s+США)?)")
_ISIN = re.compile(r"KZPF\d{8}")


def _num(text: str) -> float:
    return float(re.sub(r"[\s ]", "", text).replace(",", "."))


def _ccy(word: str) -> str | None:
    for pat, code in _CCY:
        if re.search(pat, word, re.I):
            return code
    return None


_MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
           "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}
_QUARTER = {"перв": 3, "втор": 6, "трет": 9, "четверт": 12}


def _month(word: str) -> int | None:
    w = word.lower()
    for stem in sorted(_MONTHS, key=len, reverse=True):
        if w.startswith(stem):
            return _MONTHS[stem]
    return None


def _month_end(y: int, m: int) -> date:
    return (pd.Timestamp(y, m, 1) + pd.offsets.MonthEnd(0)).date()


def register_date(text: str) -> date | None:
    """The register date, when the notice states it ("дата фиксации реестра ... – 30 ноября 2023 года")."""
    t = re.sub(r"\s+", " ", text)
    m = re.search(r"дата фиксации реестра[^–\-—]*[–\-—]\s*(\d{1,2})\s+([а-я]+)\s+(\d{4})", t, re.I)
    if m and _month(m.group(2)):
        return date(int(m.group(3)), _month(m.group(2)), int(m.group(1)))
    return None


def record_date(text: str) -> date | None:
    """The end of the period the payout is for. The register is fixed on or after
    it - for a yearly payout often weeks later."""
    t = re.sub(r"\s+", " ", text)
    m = re.search(r"за период с \d{1,2}\s+[а-я]+\s+(?:\d{4}\s+(?:года\s+)?)?по (\d{1,2})\s+([а-я]+)\s+(\d{4})", t, re.I)
    if m and _month(m.group(2)):
        return date(int(m.group(3)), _month(m.group(2)), int(m.group(1)))
    m = re.search(r"за\s+(?:[а-я]+\s+)?([а-я]+)\s+квартал[а-я]*\s+(\d{4})", t, re.I)  # "за третий квартал 2024 года"
    if m:
        q = next((v for k, v in _QUARTER.items() if m.group(1).lower().startswith(k)), None)
        if q:
            return _month_end(int(m.group(2)), q)
    m = re.search(r"за\s+[а-я]+\s*(?:\d{4}\s*(?:года)?\s*)?[–\-—]\s*([а-я]+)\s+(\d{4})", t, re.I)  # "за январь–март 2025", "за декабрь 2024 года – февраль 2025"
    if m and _month(m.group(1)):
        return _month_end(int(m.group(2)), _month(m.group(1)))
    m = re.search(r"за\s+(\d{4})\s+год\b", t, re.I)
    if m:
        return date(int(m.group(1)), 12, 31)
    return None


def parse_notice(subject: str, body: str) -> dict | None:
    text = re.sub(r"\s+", " ", f"{subject} {body}")
    if not re.search(r"дивиденд", text, re.I):
        return None
    isin = _ISIN.search(text)
    if not isin:
        return None
    rd, reg = record_date(text), register_date(text)
    rec = {"isin": isin.group(0), "per_unit": None, "total": None, "ccy": None,
           "record_date": rd.isoformat() if rd else None, "register_date": reg.isoformat() if reg else None}
    m = _PER_UNIT.search(text)
    if m:
        rec["per_unit"], rec["ccy"] = _num(m.group(1)), _ccy(m.group(2))
    t = _TOTAL.search(text)
    if t:
        rec["total"] = _num(t.group(1))
        rec["ccy"] = rec["ccy"] or _ccy(t.group(2))
    return rec if (rec["per_unit"] or rec["total"]) and rec["ccy"] else None


def fetch_kase(since: date, codes=MANAGER_CODES) -> pd.DataFrame:
    rows = []
    for code in codes:
        # 100 news a page: a big manager publishes thousands of notices.
        for page in range(1, 200):
            try:
                res = http.get(NEWS.format(code=code), params={"language": "ru", "page": page, "per_page": 100}).json().get("results") or []
            except Exception as e:
                logger.warning("KASE news %s page %d: %s", code, page, e)
                break
            if not res:
                break
            for it in res:
                rec = parse_notice(it.get("subject") or "", it.get("body") or "")
                if rec:
                    rows.append(rec | {"news_date": it["create_datetime"][:10], "news_id": it["id"], "source": "KASE"})
            if res[-1]["create_datetime"][:10] < since.isoformat():
                break
    return pd.DataFrame(rows, columns=["isin", "per_unit", "total", "ccy", "record_date", "register_date", "news_date", "news_id", "source"])


def keep_old_notices(new: pd.DataFrame, old: pd.DataFrame) -> pd.DataFrame:
    """The notices read now plus every notice stored before that is not among them. A notice is never withdrawn,
    so one missing now means KASE did not answer for that page (19.12.2026: 504 on BCC Invest's news dropped 21 of
    44 notices, and with them every payout of Валютный and Разумный баланс). A notice read again replaces its old
    copy (same news id), so a fixed parser still takes effect."""
    if old.empty or "source" not in old:
        return new
    prev = old[old["source"] == "KASE"]
    if not new.empty:
        prev = prev[~prev["news_id"].isin(set(new["news_id"]))]
    return pd.concat([new, prev], ignore_index=True) if not prev.empty else new


# Funds whose manager lists past payouts on the fund page, not on KASE:
# fund id -> (page, ISIN, currency). UD Capital renders the list in the HTML:
# <div class="dividends__item_date">24.02.2026</div>
# <div class="dividends__item_value">270.00 долларов США за пай</div>
SITE_PAYOUTS = {
    "udc_progress": ("https://udcapital.kz/intervalnyy-paevoy-investitsionnyy-fond-udc-progress/", "KZPF00000751", "USD"),
}
_UDC_ITEM = re.compile(r'dividends__item_date">\s*(\d{2})\.(\d{2})\.(\d{4})\s*<.*?dividends__item_value">\s*([\d\s ]+(?:[.,]\d+)?)', re.S)
COLUMNS = ["isin", "per_unit", "total", "ccy", "record_date", "register_date", "news_date", "news_id", "source"]


def parse_udc(page: str, isin: str, ccy: str) -> pd.DataFrame:
    """The payout list on a UD Capital fund page: register date and amount per unit."""
    rows = []
    for d, m, y, amount in _UDC_ITEM.findall(page):
        day = f"{y}-{m}-{d}"
        rows.append({"isin": isin, "per_unit": _num(amount), "total": None, "ccy": ccy, "record_date": None,
                     "register_date": day, "news_date": day, "news_id": None, "source": "UD Capital"})
    return pd.DataFrame(rows, columns=COLUMNS)


def fetch_sites() -> pd.DataFrame:
    frames = [parse_udc(http.get_text(url), isin, ccy) for url, isin, ccy in SITE_PAYOUTS.values()]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLUMNS)


# Payouts fixed by a fund's rules, for funds whose payouts are not announced on KASE.
# share of the unit value, payout days (month, day)
RULES = {
    "std_euro": {"share": 0.0125, "days": [(2, 20), (5, 20), (8, 20), (11, 20)],
                 "note": "по правилам фонда: 1,25% каждый квартал (20.02, 20.05, 20.08, 20.11); падения пая в эти даты 1,15–1,34%"},
}
