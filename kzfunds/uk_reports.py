"""Monthly net assets from the managers' own reports, for the funds that publish no daily net assets.

Centras (three funds), UD Capital (UDC Progress) and BCC Invest (five funds) publish a monthly report of
the fund's net assets; the National Bank's monthly figures come about a month later and, for Centras, with
gaps. This module:

  1. finds the reports: Centras lists every file in the fund page's code; UD Capital has a page per year;
     BCC Invest's list is served as ordinary pages (/invoice, /invoice?page=2, ...) with the file links in
     the page data - read as a visitor opening those pages (the list's API behind the page buttons is
     protected by Altcha and is not used).
     A month with no listed file is tried under the name its neighbours use (a report can sit on the
     server without a link - Казначейство on 01.05.2025);
  2. reads each report: the PDF's text, or OCR of the scan in several renderings;
  3. keeps a figure only when the report checks itself - assets - liabilities = net assets to the tiyn
     (Centras) or in both columns (UD Capital, thousands of tenge) - in the text, or in at least two OCR
     renderings that agree; a UD Capital or BCC figure (the regulator's form, with the month's opening
     column) is also taken from the next report's opening column when its own report does not read;
  4. stores the result in the table uk_reports, next to uk_reports.csv (the history checked by hand);
  5. for BCC, also the units in circulation and the unit's value at the month end (table uk_units, next to
     uk_units.csv): BCC's site gives only today's price, and the reports give the history.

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
from urllib.parse import quote

import pandas as pd

from kzfunds import clean, db, http, regform

logger = logging.getLogger("kzfunds.uk_reports")

CENTRAS_FILES = "https://cesec.kz/download/files/"
UDC_YEAR = "https://udcapital.kz/ezhemesyachnye-otchety-o-sostave-aktivov-fonda/year/{year}"
UDC_HOST = "https://udcapital.kz"
BCC_LIST = "https://www.bcc-invest.kz/invoice"
FREEDOM_PAGE = "https://almaty-ffin.kz/ru"  # the fund block lists every report in the page's data
FREEDOM_FILES = "https://almaty-ffin.kz/file"
BCC_PAGES = 4  # reports come out around the 10th; four pages of five hold every fund's latest month

# fund id -> (kind, fund page, file-name pattern of its monthly reports). Centras files are matched by
# name, not by folder: a report can sit in another fund's folder (Казначейство on 01.11.2024 is in the
# Глобальные рынки folder) and the page's link titles can be wrong (the one "на 1 мая 2025" opens 01.06).
FUNDS = {
    "centras_kazn": ("centras", "https://cesec.kz/opif-kaznacheystvo/", r"Kaznachey"),
    "centras_euro": ("centras", "https://cesec.kz/ipif-fond-evroobligaciy/", r"(?:^|[_/])FE[_.]|Evroobligac|_FE_"),
    "centras_global": ("centras", "https://cesec.kz/ipif-sentras-globalnye-rynki/", r"(?:^|[_/])GR[_.]|_GR_|globalnye_rynki_/\d|globalnye_rynki_/20"),
    "udc_progress": ("udc", None, None),
    # BCC: the fund's name as report titles give it, in Russian and Kazakh («KASE Индексі»)
    "bcc_elite": ("bcc", None, r"BCC Elite"),
    "bcc_wardat": ("bcc", None, r"Wardat al hayat"),
    "bcc_kasx": ("bcc", None, r"«Индекс KASE»|«KASE Индекс"),
    "bcc_mbm": ("bcc", None, r"MBM Index KASE"),
    "bcc_euro": ("bcc", None, r"BCC Euro"),
    # Freedom Finance: they publish daily net assets; their monthly reports are a check on those figures
    "ffin_fixed": ("freedom", None, r"Fixed\s*Income\s*USD"),
    "ffin_goodwill": ("freedom", None, r"Good\s*Will"),
}
# A word the report itself prints for the fund; a report naming another fund is not taken.
FUND_WORDS = {"centras_kazn": "азначейств", "centras_euro": "еврооблигац", "centras_global": "лобальные рынки",
              # Freedom lists GoodWill's reports for 01.2024-04.2024 under Fixed Income's name
              "ffin_fixed": "Fixed Income", "ffin_goodwill": "GoodWill"}

_MONTHS = {"январ": 1, "феврал": 2, "март": 3, "апрел": 4, "ма": 5, "июн": 6, "июл": 7, "август": 8,
           "сентябр": 9, "октябр": 10, "ноябр": 11, "декабр": 12,
           # Kazakh, as in BCC's report titles
           "қаңтар": 1, "ақпан": 2, "наурыз": 3, "сәуір": 4, "мамыр": 5, "маусым": 6, "шілде": 7, "тамыз": 8,
           "қыркүйек": 9, "қазан": 10, "қараша": 11, "желтоқсан": 12}
RETRY_DAYS = 30  # a report that did not read is tried again after this many days, not on every run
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


def bcc_listed(objs: list[dict], fund_id: str, name: str) -> list[Report]:
    """BCC's monthly activity reports of the fund - they hold the regulator's form with assets,
    liabilities and net assets: «Ежемесячный отчет о деятельности фонда ... за октябрь 2026 года», in
    Kazakh «... 2026 жылдың Қазан айындағы қызметі туралы айлық есебі». The other monthly entry
    («Ежемесячный отчет ИПИФ «X» за ...») is the fund's fact sheet with net assets rounded to a thousand
    tenge and nothing to check them against - not used. A report for October is the one at 01.11."""
    out = []
    for o in objs:
        t, url = str(o.get("title") or ""), str(o.get("file_path") or "")
        if not re.search(name, t, re.I) or not url.endswith(".pdf") or not re.search(r"деятельност|қызметі туралы", t, re.I):
            continue
        m = (re.search(r"за\s+([а-яё]+)\s+(20\d\d)", t, re.I)
             or re.search(r"(20\d\d)\s+жыл\w*\s+([а-яёәіңғүұқөһ]+)\s+ай", t, re.I))
        if not m:
            continue
        mon, year = (m.group(1), m.group(2)) if m.group(1)[0].isalpha() else (m.group(2), m.group(1))
        if not _month(mon):
            continue
        m = type("M", (), {"group": lambda self, i, g=(None, mon, year): g[i]})()
        nxt = (pd.Period(f"{m.group(2)}-{_month(m.group(1)):02d}", "M") + 1).start_time.date().isoformat()
        out.append(Report(fund_id, nxt, url))
    return out


_bcc_cache: list[dict] | None = None


def bcc_objects() -> list[dict]:
    """The report entries of the first BCC_PAGES list pages (read once per run)."""
    global _bcc_cache
    if _bcc_cache is None:
        from kzfunds.sources.bcc import nuxt_objects
        objs = []
        for n in range(1, BCC_PAGES + 1):
            page = http.get_text(BCC_LIST if n == 1 else f"{BCC_LIST}?page={n}")
            found = nuxt_objects(page, "file_path")
            if not found:
                break
            objs += found
        _bcc_cache = objs
    return _bcc_cache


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
    if kind == "freedom":  # the form in tenge and tiyn; the date as «по состоянию на «01» февраля 2026 г.»
        # A file can set a row's two figures on the lines above its label (Fixed Income on 01.08.2026).
        fixed = re.sub(r"\n[ \t]*(\d[\d ]*,\d{2})[ \t]*\n[ \t]*(\d[\d ]*,\d{2})[ \t]*\n[ \t]*(Итого[^\n\d]*?)[ \t]*\n",
                       r"\n\3    \1    \2\n", text)
        if fixed != text:
            res = regform.parse(fixed) if not res.get("checked") else res
        m = re.search(r"по\s+состоянию\s+на\s+«?\s*(\d{1,2})\s*»?\s*([а-яё]+)\s+(20\d\d)", text, re.I)
        if m and _month(m.group(2)):
            res["as_of"] = date(int(m.group(3)), _month(m.group(2)), int(m.group(1))).isoformat()
        return res
    # The regulator's form (UD Capital, BCC) is in thousands of tenge; OCR can lose the heading that says
    # so, hence no reliance on it - except a report that states another unit, which is not taken.
    if kind != "centras" and res.get("unit") == "валюта фонда":
        return {**res, "checked": False}
    if kind != "centras" and res.get("nav_end") is not None:
        for k in ("nav_end", "nav_start", "assets_end", "liab_end"):
            if res.get(k) is not None:
                res[k] = res[k] * 1000
    return res


def _readings(tok: str) -> list[tuple[float, int]]:
    """A number as printed, with the digits after its decimal mark: '569 416,0000', '255,158,253.0000',
    '1 263,86'. A lone group of three after a comma or point ('350,769') can be either a thousands group or
    decimals - both readings are returned and the check against net assets decides."""
    t = tok.replace(" ", "").replace(" ", "")
    m = re.fullmatch(r"(\d[\d,.]*?)(?:[.,](\d+))?", t)
    if not m or not re.fullmatch(r"\d{1,3}(?:[,.]\d{3})*|\d+", m.group(1)):
        return []
    whole, dec = re.sub(r"[,.]", "", m.group(1)), m.group(2)
    if dec is None:
        return [(float(whole), 0)]
    out = [(float(f"{whole}.{dec}"), len(dec))]
    if len(dec) == 3:
        out.append((float(whole + dec), 0))
    return out


def units_row(text: str, nav_kzt: float) -> dict | None:
    """Units in circulation and the unit's value at the month end from the regulator's form's table
    «Количество паев ... Расчетная стоимость пая» (Kazakh «Айналыстағы пай ... Пайдың есептік құны»).
    The value is taken as net assets / units, and only when it equals the value the report prints, to
    the printed digits: the printed column can be in tenge or thousands of tenge, the units in units or
    thousands, and a report can carry a value copied from the month before (BCC Elite on 01.08.2024) -
    such a row does not check and is not taken. Columns: units, value at the start (of the month or of
    the year - it differs between report versions, so not used), value at the end, yield. When the digits
    can be read more than one way, the reading that checks to the finest tolerance is taken."""
    lines = text.replace(" ", " ").splitlines()
    head = next((i for i, ln in enumerate(lines) if re.search(r"Количество\s+паев|Айналыстағы\s+пай", ln)), None)
    if head is None:
        return None
    for ln in lines[head:head + 30]:
        if re.search(r"пайщик|пайшы", ln, re.I):
            break
        toks = [x for x in re.split(r"\s{2,}", ln.strip()) if re.fullmatch(r"\d[\d ,.]*", x)]
        if len(toks) < 3 or re.fullmatch(r"(\d\s+)*\d", " ".join(toks)):  # the column numbers row 1 2 3 4 5
            continue
        hits = []
        for (u, _) in _readings(toks[0]):
            # Units are printed as units ('569 416,0000') or, in the 2023-24 reports, as thousands
            # ('350.7700' = 350 770): net assets = units x value cannot tell the two apart, so a figure under
            # a thousand is read as thousands (none of these funds has had fewer than a thousand units).
            units = u if u >= 1000 else u * 1000
            for (p, nd) in _readings(toks[2]):
                for ps in (1, 1000):  # the value in tenge or in thousands of tenge
                    printed = p * ps
                    if printed > 0:
                        value = nav_kzt / units
                        # half a unit of the last printed digit, the net assets' rounding to a thousand, and
                        # 0.001% for the manager working the value out from unrounded figures (Elite 01.12.2023:
                        # 1 135,3801 printed, 398 256 thousand / 350 770 units = 1 135,3765)
                        tol = 0.5 * 10 ** -nd * ps + 500 / units + 1e-5 * printed
                        if abs(value - printed) <= tol:
                            hits.append((tol, {"units": units, "price_kzt": value, "printed_kzt": printed}))
        # a number's digits can read more than one way ('350,769'): the reading that checks most tightly wins
        return min(hits, key=lambda h: h[0])[1] if hits else None
    return None


# Lines of the regulator's form's balance (the end of the period is the first figure after the label; a label can
# wrap onto the next line)
_BALANCE = {
    "repo_kzt": r"Обязательства\s+по\s+операциям\s+\W?РЕПО\W?",
    "cash_kzt": r"Денежные\s+средства\s+и\s+эквиваленты(?:\s+денежных\s+средств)?",  # the figures can stand on either line
    "securities_kzt": r"(?<![а-я])Ценные\s+бумаги(?!\s+(?:иностранных|международных))",
    "assets_kzt": r"Итого\s+активы",
    # the liabilities, line by line (the form's own lines; their sum is «Итого обязательства»)
    "redeem_kzt": r"Выкуп\s+ценных\s+бумаг\s+инвестиционного(?:\s+фонда)?",
    "dividends_kzt": r"Дивиденды\s+к\s+выплате",
    "loans_kzt": r"Займы\s+полученные",
    "derivatives_kzt": r"Производные\s+финансовые\s+инструменты",
    "payables_kzt": r"Кредиторская\s+задолженность",
    "other_liab_kzt": r"Прочие\s+обязательства",
    "liab_kzt": r"Итого\s+обязательства",
}
LIAB_LINES = ("redeem_kzt", "dividends_kzt", "loans_kzt", "derivatives_kzt", "payables_kzt", "repo_kzt",
              "other_liab_kzt")


def balance_lines(text: str) -> dict:
    """Money, securities, total assets and the liabilities line by line (REPO borrowing, loans, redemptions and
    dividends due, payables, ...) at the end of the period, as the report prints them (Freedom Finance: tenge).
    The form has two columns, the end of the period and its start; a cell can be empty or «-» (taken as 0), and a
    value only in the start column is not the end's (Fixed Income on 01.08.2025: dividends due 43,6 mln ₸ at the
    start, none at the end), so the cells are told apart by where they stand on the line: the start column begins
    where the second figure of «Итого активы» does."""
    lines = text.replace("\u00a0", " ").splitlines()
    tot = next((i for i, ln in enumerate(lines) if re.search(_BALANCE["assets_kzt"], ln)), None)
    if tot is None:
        return {}
    cells = list(re.finditer(r"\S+(?: \S+)*", lines[tot]))
    nums = [c for c in cells if _readings(c.group(0))]
    if len(nums) < 2:
        return {}
    col2 = nums[1].start()
    out = {}
    for k, label in _BALANCE.items():
        liab = k in LIAB_LINES or k == "liab_kzt"
        rng = range(tot + 1, len(lines)) if liab else range(0, tot + 1)
        for i in rng:
            # the label can wrap onto the next line («Выкуп ценных бумаг инвестиционного / фонда»)
            two = lines[i] + ("\n" + lines[i + 1] if i + 1 < len(lines) else "")
            m = re.match(r"\s*" + label + r"(?![а-яё])", two)
            if not m:
                continue
            j = i + two[:m.end()].count("\n")
            line, start = lines[j], (m.end() - len(lines[i]) - 1 if j > i else m.end())
            vals = [c for c in re.finditer(r"\S+(?: \S+)*", line[start:]) if c.group(0) == "-" or _readings(c.group(0))]
            end = [c for c in vals if c.start() + start < col2]
            if not vals and j == i and i + 1 < len(lines) and re.match(r"\s*[а-яё]", lines[i + 1]):
                # the label's tail on the next line («денежных средств  3 164 190,55 ...»)
                nxt = lines[i + 1]
                vals = [c for c in re.finditer(r"\S+(?: \S+)*", nxt) if c.group(0) == "-" or _readings(c.group(0))]
                end = [c for c in vals if c.start() < col2]
            r = _readings(end[0].group(0)) if end and end[0].group(0) != "-" else [(0.0, 0)]
            out[k] = r[0][0]
            break
    return out


def report_row(text: str) -> dict | None:
    """The regulator's form's row «Количество паев | Расчетная стоимость пая на начало | на конец | Доходность пая, %»
    as printed: units, the value at the start and at the end of the period, the yield. Freedom Finance prints the
    start as the month before's end and the yield as the change of the value over 12 months (checked on 68 reports,
    12.2023-11.2026); other managers differ, so the numbers are stored as printed and metrics.report_rows_check
    decides how to read them."""
    lines = text.replace("\u00a0", " ").splitlines()
    head = next((i for i, ln in enumerate(lines) if re.search(r"Количество\s+паев|Айналыстағы\s+пай", ln)), None)
    if head is None:
        return None
    for ln in lines[head:head + 30]:
        if re.search(r"пайщик|пайшы", ln, re.I):
            break
        toks = [x for x in re.split(r"\s{2,}", ln.strip()) if re.fullmatch(r"-?\d[\d ,.]*", x)]
        if len(toks) < 4 or re.fullmatch(r"(\d\s+)*\d", " ".join(toks)):
            continue
        vals = []
        for t in toks[:4]:
            r = _readings(t.lstrip("-"))
            if not r:
                return None
            vals.append(-r[0][0] if t.startswith("-") else r[0][0])
        return dict(zip(("units", "price_start", "price_end", "yield_pct"), vals))
    return None


def read(kind: str, pdf: str) -> dict:
    """The report's figures. {'checked': True, 'method': ...} when the report checks itself."""
    text = pdf_text(pdf)
    if len(re.sub(r"\s", "", text)) >= 200:
        res = _parse(kind, text)
        if res.get("checked"):
            return {**res, "method": "текст PDF", "text": text}
        if res.get("nav_from_al"):  # no net-assets line: the text's totals, checked by the collector
            return {**res, "method": "текст PDF, активы − обязательства", "text": text}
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

def held_nav(fund_id: str, report_date: str) -> float | None:
    """Net assets of a month already held: the checked history (uk_reports.csv), the loader's table, the National
    Bank's sheet."""
    from pathlib import Path

    h = pd.read_csv(Path(__file__).with_name("uk_reports.csv"))
    for df in (h, db.read("uk_reports"), db.read("nb_nav")):
        if df.empty:
            continue
        m = df[(df["fund_id"] == fund_id) & (df["report_date"].astype(str) == report_date)]
        if not m.empty:
            return float(m["net_assets_kzt"].iloc[0])
    return None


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


def units_confirm(fid: str, d: str, nav: float, ctx) -> str | None:
    """A Centras figure that did not check itself (OCR misread another line) is still kept when it gives
    the same number of units as a neighbouring month's checked figure, to 0.01 unit, and the Central
    Depository shows no placement or redemption in between: units cannot change without them.
    Returns the explanation to store, or None. ctx: metrics.load(), with refresh_uk_reports applied."""
    from kzfunds import metrics
    from kzfunds.funds import FUNDS as ALL

    f = next(x for x in ALL if x.id == fid)
    if f.isin not in metrics.CSD_MONTHS:
        return None
    ops, last = metrics.CSD_MONTHS[f.isin]
    s = ctx.nav[ctx.nav["fund_id"] == fid][["date", "unit_price"]].dropna()
    s = s.assign(date=pd.to_datetime(s["date"]).dt.date).set_index("date")["unit_price"].sort_index()
    known = dict(metrics.UK_REPORTS.get(fid, {}))
    nb = ctx.nb[ctx.nb["fund_id"] == fid] if not ctx.nb.empty else pd.DataFrame()
    known.update({r: float(v) for r, v in zip(nb.get("report_date", []), nb.get("net_assets_kzt", []))})

    def units(rd: str, v: float) -> float | None:
        day = date.fromisoformat(rd) - pd.Timedelta(days=1)
        day = day.date() if hasattr(day, "date") else day
        p = s[s.index <= day]
        if p.empty or (day - p.index[-1]).days > 4:
            return None
        rate = metrics.rate_on(ctx, f.currency, p.index[-1])
        return v / (float(p.iloc[-1]) * rate) if rate else None

    u = units(d, nav)
    if u is None:
        return None
    this_m = pd.Period(d, "M") - 1  # the month the report closes
    for other, quiet in (((pd.Period(d, "M") - 1).start_time.date().isoformat(), this_m),  # previous report
                         ((pd.Period(d, "M") + 1).start_time.date().isoformat(), this_m + 1)):  # next report
        if other not in known or str(quiet) > last or str(quiet) in ops:
            continue
        uo = units(other, known[other])
        if uo is not None and abs(uo - u) < 0.01:
            return (f"строка отчёта распознана с ошибкой; СЧА подтверждена числом паёв {u:.3f}".replace(".", ",") + f" — как в отчёте на "
                    f"{date.fromisoformat(other):%d.%m.%Y}; операций с паями за {quiet.strftime('%m.%Y')} по ЦД не было")
    return None


def recently_failed() -> set[str]:
    """URLs of reports that did not read in the last RETRY_DAYS days (table uk_reports_failed)."""
    t = db.read("uk_reports_failed")
    if t.empty:
        return set()
    cut = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=RETRY_DAYS)).isoformat()
    return set(t.loc[t["fetched_at"] >= cut, "source"])


_freedom_cache: list[dict] | None = None


def freedom_listed(objs: list[dict], fund_id: str, name: str) -> list[Report]:
    """Freedom Finance's monthly reports of the fund, as the fund block of almaty-ffin.kz lists them in the page
    data: «Отчет ИПИФ "FixedIncome USD" за Январь 2026 года» -> /documents/<title>-<uuid>.pdf. The listed month can be
    wrong (two October 2026 files are named after November 2025, and an entry «за Ноябрь 2026» opens October's
    report), so the date printed in the report decides; a report for January is the one at 01.02."""
    out = []
    for o in objs:
        t, f = str(o.get("title") or ""), str(o.get("file") or "")
        if not re.search(name, t, re.I) or not f.endswith(".pdf") or not re.search(r"Отчет\s+ИПИФ", t, re.I):
            continue
        m = re.search(r"за\s+([а-яё]+)\s+(20\d\d)", t, re.I)
        if not m or not _month(m.group(1)):
            continue
        nxt = (pd.Period(f"{m.group(2)}-{_month(m.group(1)):02d}", "M") + 1).start_time.date().isoformat()
        out.append(Report(fund_id, nxt, FREEDOM_FILES + quote(f)))
    return out


def freedom_objects() -> list[dict]:
    global _freedom_cache
    if _freedom_cache is None:
        from kzfunds.sources.bcc import nuxt_objects  # the same Nuxt page data as BCC's site
        _freedom_cache = nuxt_objects(http.get_text(FREEDOM_PAGE), "file")
    return _freedom_cache


def discover(fund_id: str) -> list[Report]:
    kind, page_url, folder = FUNDS[fund_id]
    if kind == "freedom":
        return [r for r in freedom_listed(freedom_objects(), fund_id, folder) if r.report_date > clean.window_start().isoformat()]
    if kind == "centras":
        listed = centras_listed(http.get_text(page_url), fund_id, folder)
    elif kind == "bcc":
        return [r for r in bcc_listed(bcc_objects(), fund_id, folder) if r.report_date > clean.window_start().isoformat()]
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
    rows, failed, units, report_rows = [], [], [], []
    skip = recently_failed()
    ctx = None  # metrics context for the units check, loaded when first needed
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
            if r.report_date in have or r.url in skip or found.get(r.report_date, (None, {}))[1].get("checked"):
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
            if res.get("nav_from_al") and not res.get("checked") and res.get("nav_start") is not None:
                prev = held_nav(fid, (pd.Period(r.report_date, "M") - 1).start_time.date().isoformat())
                if prev is not None and abs(prev - res["nav_start"]) <= 1000:
                    res = {**res, "checked": True,
                           "method": "строки «Итого чистые активы» в отчёте нет: активы − обязательства; графа "
                                     "«на начало» равна СЧА на прошлый месяц"}
            if kind == "centras" and not res.get("checked") and res.get("nav_end") is not None:
                if ctx is None:
                    from kzfunds import metrics
                    ctx = metrics.load()
                    metrics.refresh_uk_reports(ctx.nb)
                why = units_confirm(fid, r.report_date, res["nav_end"], ctx)
                if why:
                    res = {**res, "checked": True, "method": why, "assets_end": None, "liab_end": None}
            found[r.report_date] = (r, res)
            logger.info("%s %s: %s (%s)", fid, r.report_date, res.get("nav_end"), res["method"])
        # UD Capital's form also prints the net assets at the start of the month - the previous month's end.
        # A month whose own report is missing or does not read takes it from the next report, when that
        # report checked itself in both columns (as the history in uk_reports.csv was filled by hand).
        if kind in ("udc", "bcc"):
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
                failed.append({"fund_id": fid, "report_date": d, "source": r.url, "method": res.get("method"),
                               "fetched_at": fetched_at})
                continue
            if kind == "freedom" and res.get("text"):
                rr = report_row(res["text"])
                if rr:
                    report_rows.append({"fund_id": fid, "report_date": d, **rr, **balance_lines(res["text"]),
                                        "source": r.url, "fetched_at": fetched_at})
            if kind == "bcc" and res.get("text"):
                ur = units_row(res["text"], res["nav_end"])
                if ur:
                    units.append({"fund_id": fid, "report_date": d, "units": ur["units"],
                                  "price_kzt": round(ur["price_kzt"], 6), "printed_kzt": ur["printed_kzt"],
                                  "source": r.url, "fetched_at": fetched_at})
                else:
                    logger.warning("%s %s: the units table did not check - no unit value stored", fid, d)
            rows.append({"fund_id": fid, "report_date": d, "net_assets_kzt": res["nav_end"],
                         "assets_kzt": res.get("assets_end"), "liabilities_kzt": res.get("liab_end"),
                         "source": r.url, "linked": not r.guessed,
                         "method": res["method"], "fetched_at": fetched_at})
    out = pd.DataFrame(rows, columns=["fund_id", "report_date", "net_assets_kzt", "assets_kzt", "liabilities_kzt",
                                      "source", "linked", "method", "fetched_at"])
    if not out.empty:
        db.append("uk_reports", out)
    if failed:
        db.append("uk_reports_failed", pd.DataFrame(failed))
    if units:  # BCC: the unit's value at the month end (net assets / units), see units_row
        db.append("uk_units", pd.DataFrame(units))
    if report_rows:  # Freedom: the units / value / yield row, checked against the daily prices (metrics)
        db.append("uk_report_rows", pd.DataFrame(report_rows))
    return out
