"""Monthly net assets from the managers' own reports, for the funds that publish no daily net assets.

Centras (three funds) and UD Capital (UDC Progress) publish a monthly report of the fund's net assets;
the National Bank's monthly figures come about a month later and, for Centras, with gaps. This module:

  1. finds the reports: Centras lists every file in the fund page's code; UD Capital has a page per year.
     A month with no listed file is tried under the name its neighbours use (a report can sit on the
     server without a link - Казначейство on 01.05.2025);
  2. reads each report: the PDF's text, or OCR of the scan in several renderings;
  3. keeps a figure only when the report checks itself - assets - liabilities = net assets to the tiyn
     (Centras) or in both columns (UD Capital, thousands of tenge) - in the text, or in at least two OCR
     renderings that agree; a UD Capital figure that does not check is kept when the next report's
     opening column gives the same number;
  4. stores the result in the table uk_reports, next to uk_reports.csv (the history checked by hand).

The date of a report is the date printed in it ("на 01.05.2025"), not the one in the file name.
"""

from __future__ import annotations

import html
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date

import pandas as pd

from kzfunds import clean, db, http, regform

logger = logging.getLogger("kzfunds.uk_reports")

CENTRAS_FILES = "https://cesec.kz/download/files/"
UDC_YEAR = "https://udcapital.kz/ezhemesyachnye-otchety-o-sostave-aktivov-fonda/year/{year}"
UDC_HOST = "https://udcapital.kz"

# fund id -> (kind, fund page, file-name pattern of its monthly reports). Centras files are matched by
# name, not by folder: a report can sit in another fund's folder (Казначейство on 01.11.2024 is in the
# Глобальные рынки folder) and the page's link titles can be wrong (the one "на 1 мая 2025" opens 01.06).
FUNDS = {
    "centras_kazn": ("centras", "https://cesec.kz/opif-kaznacheystvo/", r"Kaznachey"),
    "centras_euro": ("centras", "https://cesec.kz/ipif-fond-evroobligaciy/", r"(?:^|[_/])FE[_.]|Evroobligac|_FE_"),
    "centras_global": ("centras", "https://cesec.kz/ipif-sentras-globalnye-rynki/", r"(?:^|[_/])GR[_.]|_GR_|globalnye_rynki_/\d|globalnye_rynki_/20"),
    "udc_progress": ("udc", None, None),
}
# A word the report itself prints for the fund; a report naming another fund is not taken.
FUND_WORDS = {"centras_kazn": "азначейств", "centras_euro": "еврооблигац", "centras_global": "лобальные рынки"}

_MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
           "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12}
# OCR renderings tried for a scan, cheapest first: (dpi, tesseract page segmentation mode).
OCR_VARIANTS = [(300, 4), (400, 4), (400, 6), (500, 6), (300, 6), (600, 4)]


@dataclass
class Report:
    fund_id: str
    report_date: str | None  # the 1st of the month the report is "на", as listed (checked against the text)
    url: str
    guessed: bool = False  # found under a neighbour's file name, not linked on the manager's page


# ---------- finding the reports ----------

def _month(word: str) -> int | None:
    w = word.lower()
    for stem in sorted(_MONTHS, key=len, reverse=True):
        if w.startswith(stem):
            return _MONTHS[stem]
    return None


def _date_in(text: str) -> str | None:
    """'на 1 апреля 2025 г.' or a date in a file name: dd.mm.yyyy, dd_mm_yyyy, yyyymmdd, yyyy_mm."""
    m = re.search(r"на\s+(\d{1,2})\s+([а-яё]+)\s+(20\d\d)", text, re.I)
    if m and _month(m.group(2)):
        return date(int(m.group(3)), _month(m.group(2)), int(m.group(1))).isoformat()
    m = re.search(r"(\d\d)[._](\d\d)[._](20\d\d)", text)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.search(r"(?<!\d)(20\d\d)(\d\d)(\d\d)(?!\d)", text)
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 31:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = re.search(r"(20\d\d)[._](\d\d)(?:\D|$)", text)
    if m:
        return f"{m.group(1)}-{m.group(2)}-01"
    return None


def centras_listed(page: str, fund_id: str, name_re: str) -> list[Report]:
    """The fund's monthly reports listed in the page code: {"title": ..., "filename": "<folder>/<file>",
    "category_title": "Отчеты о составе и стоимости активов фонда"}. The date is taken from the file
    name first (link titles can be wrong), else from the title; each file once."""
    t = html.unescape(page).replace("\\/", "/")
    out, seen = [], set()
    for m in re.finditer(r'\{[^{}]*"filename":"([^"]+)"[^{}]*\}', t):
        obj, fn = m.group(0), m.group(1)
        if fn in seen or not fn.lower().endswith(".pdf") or "составе" not in obj or not re.search(name_re, fn, re.I):
            continue
        seen.add(fn)
        title = re.search(r'"title":"([^"]*)"', obj)
        d = _date_in(fn.rsplit("/", 1)[-1]) or _date_in(title.group(1) if title else "")
        out.append(Report(fund_id, d, CENTRAS_FILES + fn))
    return out


def udc_listed(pages: dict[int, str]) -> list[Report]:
    out = []
    for _, page in sorted(pages.items()):
        for h in sorted(set(re.findall(r'/downloads/files/Progress_ezhemesyachnye_otchety_ot_BEK/[^"\']+\.pdf', page))):
            out.append(Report("udc_progress", _date_in(h), UDC_HOST + h))
    return out


def _months(first: str, last: str) -> list[str]:
    p, end = pd.Period(first, "M"), pd.Period(last, "M")
    out = []
    while p <= end:
        out.append(p.start_time.date().isoformat())
        p += 1
    return out


def guessed(listed: list[Report], months: list[str]) -> list[Report]:
    """For each month with no listed report: the URL a neighbour's file name gives with this month's date
    (dd.mm.yyyy / dd_mm_yyyy written the same way). Only tried, never trusted without the report's own date."""
    have = {r.report_date for r in listed if r.report_date}
    out = []
    for mth in months:
        if mth in have:
            continue
        d = date.fromisoformat(mth)
        for r in sorted(listed, key=lambda r: abs((date.fromisoformat(r.report_date) - d).days) if r.report_date else 10**6)[:4]:
            name = r.url.rsplit("/", 1)[-1]
            m = re.search(r"(\d\d)([._])(\d\d)\2(20\d\d)", name)
            m8 = None if m else re.search(r"(?<!\d)20\d{6}(?!\d)", name)
            if m:
                new = name.replace(m.group(0), f"{d.day:02d}{m.group(2)}{d.month:02d}{m.group(2)}{d.year}")
            elif m8:
                new = name.replace(m8.group(0), f"{d.year}{d.month:02d}{d.day:02d}")
            else:
                continue
            folder = r.url[: r.url.rfind("/") + 1]
            # UD Capital keeps a folder per year
            folder = re.sub(r"/20\d\d/$", f"/{d.year}/", folder)
            url = folder + new
            if url not in {x.url for x in out} and url not in {x.url for x in listed}:
                out.append(Report(r.fund_id, mth, url, guessed=True))
    return out


# ---------- reading a report ----------

def pdf_text(pdf: str) -> str:
    return subprocess.run(["pdftotext", "-layout", pdf, "-"], capture_output=True, text=True).stdout


def ocr_text(pdf: str, dpi: int, psm: int, pages: int) -> str:
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["pdftoppm", "-r", str(dpi), "-gray", "-png", "-f", "1", "-l", str(pages), pdf, f"{d}/p"],
                       check=True, capture_output=True)
        parts = []
        for png in sorted(f for f in os.listdir(d) if f.endswith(".png")):
            r = subprocess.run(["tesseract", f"{d}/{png}", "-", "-l", "rus", "--psm", str(psm)],
                               capture_output=True, text=True, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
            parts.append(r.stdout)
        return "\n\f\n".join(parts)


def _parse(kind: str, text: str) -> dict:
    res = regform.parse_composition(text) if kind == "centras" else regform.parse(text)
    if kind == "udc" and res.get("nav_end") is not None:  # the UD Capital form is in thousands of tenge
        for k in ("nav_end", "nav_start", "assets_end", "liab_end"):
            if res.get(k) is not None:
                res[k] = res[k] * 1000
    return res


def read(kind: str, pdf: str) -> dict:
    """The report's figures. {'checked': True, 'method': ...} when the report checks itself."""
    text = pdf_text(pdf)
    if len(re.sub(r"\s", "", text)) >= 200:
        res = _parse(kind, text)
        if res.get("checked"):
            return {**res, "method": "текст PDF", "text": text}
    pages = 1 if kind == "centras" else 3
    good, last = [], {}
    for dpi, psm in OCR_VARIANTS:
        txt = ocr_text(pdf, dpi, psm, pages)
        res = {**_parse(kind, txt), "text": txt}
        last = res if res.get("nav_end") is not None else last
        if res.get("checked"):
            good.append(res)
            same = [g for g in good if g["nav_end"] == res["nav_end"]]
            if len(same) >= 2:  # two renderings agree to the tiyn
                return {**res, "method": f"OCR, {len(same)} варианта распознавания совпали"}
    return {**last, "checked": False, "method": "не сошлось"}


# ---------- the run ----------

def known_months(fund_id: str) -> set[str]:
    """Report dates already held: the checked-by-hand history (uk_reports.csv) and earlier runs."""
    have = set()
    path = os.path.join(os.path.dirname(__file__), "uk_reports.csv")
    if os.path.exists(path):
        csv = pd.read_csv(path)
        have |= set(csv.loc[csv["fund_id"] == fund_id, "report_date"])
    old = db.read("uk_reports")
    if not old.empty:
        have |= set(old.loc[old["fund_id"] == fund_id, "report_date"])
    return have


def discover(fund_id: str) -> list[Report]:
    kind, page_url, folder = FUNDS[fund_id]
    if kind == "centras":
        listed = centras_listed(http.get_text(page_url), fund_id, folder)
    else:
        years = range(clean.window_start().year, date.today().year + 1)
        listed = udc_listed({y: http.get_text(UDC_YEAR.format(year=y)) for y in years})
    listed = [r for r in listed if r.report_date and r.report_date > clean.window_start().isoformat()]
    if not listed:
        return []
    months = _months(min(r.report_date for r in listed), date.today().replace(day=1).isoformat())
    return listed + guessed(listed, months)


def collect(fund_ids=None, fetched_at: str | None = None) -> pd.DataFrame:
    """New monthly reports of the funds, checked; appended to the table uk_reports. Returns what was added."""
    fetched_at = fetched_at or db.now()
    rows = []
    for fid in fund_ids or FUNDS:
        kind = FUNDS[fid][0]
        try:
            reports = discover(fid)
        except Exception as e:
            logger.error("%s: report list failed: %s", fid, e)
            continue
        have = known_months(fid)
        found = {}
        for r in sorted(reports, key=lambda r: r.report_date):
            if r.report_date in have or found.get(r.report_date, (None, {}))[1].get("checked"):
                continue
            with tempfile.NamedTemporaryFile(suffix=".pdf") as tmp:
                try:
                    resp = http.get(r.url, attempts=1)
                except Exception:
                    continue  # a guessed name that does not exist
                if not resp.content.startswith(b"%PDF"):
                    continue
                tmp.write(resp.content)
                tmp.flush()
                res = read(kind, tmp.name)
            words = FUND_WORDS.get(fid)
            if words and res.get("text") and words not in res["text"] and any(
                    w in res["text"] for k, w in FUND_WORDS.items() if k != fid):
                logger.warning("%s: %s names another fund - skipped", fid, r.url)
                continue
            as_of = res.get("as_of")
            if as_of and as_of != r.report_date:
                logger.warning("%s: %s says %s, listed as %s - skipped", fid, r.url, as_of, r.report_date)
                continue
            found[r.report_date] = (r, res)
            logger.info("%s %s: %s (%s)", fid, r.report_date, res.get("nav_end"), res["method"])
        # UD Capital's form also prints the net assets at the start of the month - the previous month's end.
        # A month whose own report is missing or does not read takes it from the next report, when that
        # report checked itself in both columns (as the history in uk_reports.csv was filled by hand).
        if kind == "udc":
            for d in sorted(found):
                r, res = found[d]
                prev = (pd.Period(d, "M") - 1).start_time.date().isoformat()
                if prev in have or prev <= clean.window_start().isoformat():
                    continue
                if res.get("checked") and res.get("nav_start") is not None and not found.get(prev, (None, {}))[1].get("checked"):
                    found[prev] = (Report(fid, prev, r.url, r.guessed), {
                        "nav_end": res["nav_start"], "checked": True,
                        "method": f"графа «на начало периода» отчёта на {date.fromisoformat(d):%d.%m.%Y}"})
        for d in sorted(found):
            r, res = found[d]
            if not res.get("checked"):
                logger.warning("%s %s: report did not check (%s) - not stored", fid, d, r.url)
                continue
            rows.append({"fund_id": fid, "report_date": d, "net_assets_kzt": res["nav_end"],
                         "assets_kzt": res.get("assets_end"), "liabilities_kzt": res.get("liab_end"),
                         "source": r.url, "linked": not r.guessed,
                         "method": res["method"], "fetched_at": fetched_at})
    out = pd.DataFrame(rows, columns=["fund_id", "report_date", "net_assets_kzt", "assets_kzt", "liabilities_kzt",
                                      "source", "linked", "method", "fetched_at"])
    if not out.empty:
        db.append("uk_reports", out)
    return out
