"""The National Bank's monthly file: net assets of every open, interval and
exchange-traded fund, one sheet per reporting date ("01.10.2026").

Figures are in thousands of tenge. Rows are matched to funds by name; the
file renames funds now and then, hence the aliases in funds.Fund.nb.
"""

from __future__ import annotations

import io
import re
from datetime import datetime

import openpyxl
import pandas as pd

from kzfunds import http
from kzfunds.funds import FUNDS

# The section page redirects to the current year's page, which links that year's file. The file is
# re-uploaded under a new number with each publication (138201 until 26.11.2026, then 139911), so the link
# is read from the page on every run.
PAGE = "https://nationalbank.kz/ru/news/investicionnaya-struktura-aktivov-fondov"
FILE = "https://nationalbank.kz/file/download/{id}"


def file_url(page: str) -> str:
    """The file's link on the section page."""
    m = re.search(r"/file/download/(\d+)", page)
    if not m:
        raise ValueError("no file link on the National Bank's page")
    return FILE.format(id=m.group(1))


def _norm(text: str) -> str:
    text = str(text).replace("\xa0", " ").lower()
    text = re.sub(r"[«»\"'“”]", "", text)
    text = text.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", text).strip()


def match_fund(name: str):
    n = _norm(name)
    for fund in FUNDS:
        if any(_norm(alias) in n for alias in fund.nb):
            return fund.id
    return None


# Asset structure, % of total assets: classes summed from the sheet's columns.
# Columns are found by their header, so a sheet with another layout gets none.
STRUCT = ["bonds", "equity", "units", "money", "other"]
_HEADERS = {
    "cash": "наличные деньги", "gov": "государственные ценные бумаги рк", "ifo": "международных финансовых",
    "gov_f": "государственные ценные бумаги иностранных", "kz": "негосударственные ценные бумаги эмитентов рк",
    "dr": "депозитарные расписки", "f": "негосударственные ценные бумаги иностранных", "units": "паи",
    "dep": "вклады в бву", "repo": "обратное репо", "cap": "в капитал юридических", "oth": "прочие активы",
}


def _layout(rows: list[tuple]) -> dict | None:
    """Column index of every class, plus the shares/bonds split of the two non-government groups."""
    for i, r in enumerate(rows[:12]):
        cells = [_norm(c) if c else "" for c in r]
        if not any("наименование" in c for c in cells):
            continue
        col = {}
        for key, head in _HEADERS.items():
            # the government headers are also substrings of the non-government ones
            hits = [j for j, c in enumerate(cells) if (c.startswith(head) if "государствен" in head else head in c)]
            if key == "gov":
                hits = [j for j in hits if "иностран" not in cells[j]]
            if hits:
                col[key] = hits[0]
        sub = [_norm(c) if c else "" for c in rows[i + 1]]
        for key in ("kz", "f"):
            if key in col:  # "- акции" and "- облигации" right after the group column
                col[key + "_eq"] = next((j for j in range(col[key] + 1, col[key] + 3) if "акции" in sub[j]), None)
                col[key + "_bd"] = next((j for j in range(col[key] + 1, col[key] + 3) if "облигации" in sub[j]), None)
        need = ["cash", "gov", "kz", "f", "units", "repo"]
        return col if all(k in col for k in need) and col.get("kz_eq") and col.get("f_eq") else None
    return None


def _structure(r: tuple, col: dict) -> dict:
    v = lambda k: float(r[col[k]]) if col.get(k) is not None and isinstance(r[col[k]], int | float) else 0.0
    return {
        "bonds": v("gov") + v("ifo") + v("gov_f") + v("kz_bd") + v("f_bd"),
        "equity": v("kz_eq") + v("f_eq") + v("dr"),
        "units": v("units"),
        "money": v("cash") + v("dep") + v("repo"),
        "other": v("cap") + v("oth"),
    }


def _sheets(content: bytes):
    """(title, rows) of every sheet: the current file is .xlsx, the years before 2026 are the old .xls format."""
    if content[:4] == b"\xd0\xcf\x11\xe0":  # an OLE2 compound file: Excel 97-2003
        import xlrd

        wb = xlrd.open_workbook(file_contents=content)
        for sh in wb.sheets():
            rows = []
            for i in range(sh.nrows):
                rows.append(tuple(None if c.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK) else c.value
                                  for c in sh.row(i)))
            yield sh.name, rows
        return
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    for ws in wb.worksheets:
        yield ws.title, list(ws.iter_rows(values_only=True))


def parse(content: bytes) -> pd.DataFrame:
    """One row per fund per reporting date: fund_id, report_date, nb_name,
    net_assets_kzt and the asset structure (STRUCT, % of total assets)."""
    rows = []
    for title, sheet in _sheets(content):
        try:
            report_date = datetime.strptime(title.strip(), "%d.%m.%Y").date()
        except ValueError:
            continue
        col = _layout(sheet)
        for r in sheet:
            if len(r) < 5 or not r[1] or not isinstance(r[4], int | float):
                continue
            rows.append(
                {
                    "fund_id": match_fund(r[1]),
                    "report_date": report_date,
                    "nb_name": str(r[1]).replace("\xa0", " ").strip(),
                    "net_assets_kzt": float(r[4]) * 1000,
                    "assets_kzt": float(r[2]) * 1000 if isinstance(r[2], int | float) else None,
                    "liabilities_kzt": float(r[3]) * 1000 if isinstance(r[3], int | float) else None,
                    **(_structure(r, col) if col else {}),
                }
            )
    return pd.DataFrame(rows, columns=["fund_id", "report_date", "nb_name", "net_assets_kzt",
                                       "assets_kzt", "liabilities_kzt", *STRUCT])


# The years before: one section page per year, each linking its year's file (.xls, 12 sheets 01.01-01.12), found
# 11.12.2026 among the section's rubric links. The monitor's history starts in 10.2023, so 2023 onwards.
ARCHIVE = {2023: PAGE + "/rubrics/1894", 2024: PAGE + "/rubrics/2155", 2025: PAGE + "/rubrics/2276"}


def fetch() -> pd.DataFrame:
    """The current year's file and the archive years'. Rows of a fund not yet working (net assets 0 or below: S&Pif
    08.2024-02.2025, KZ-Облигации 01.11.2023) are left out."""
    parts = [parse(http.get(file_url(http.get_text(PAGE))).content)]
    for _, page in sorted(ARCHIVE.items()):
        parts.append(parse(http.get(file_url(http.get_text(page))).content))
    df = pd.concat(parts, ignore_index=True)
    df = df[df["net_assets_kzt"] > 0]
    return df.drop_duplicates(["nb_name", "report_date"], keep="first").reset_index(drop=True)
