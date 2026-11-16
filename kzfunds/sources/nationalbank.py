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

URL = "https://nationalbank.kz/file/download/138201"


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


def parse(content: bytes) -> pd.DataFrame:
    """One row per fund per reporting date: fund_id, report_date, nb_name, net_assets_kzt."""
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    rows = []
    for ws in wb.worksheets:
        try:
            report_date = datetime.strptime(ws.title.strip(), "%d.%m.%Y").date()
        except ValueError:
            continue
        for r in ws.iter_rows(values_only=True):
            if len(r) < 5 or not r[1] or not isinstance(r[4], int | float):
                continue
            rows.append(
                {
                    "fund_id": match_fund(r[1]),
                    "report_date": report_date,
                    "nb_name": str(r[1]).replace("\xa0", " ").strip(),
                    "net_assets_kzt": float(r[4]) * 1000,
                }
            )
    return pd.DataFrame(rows, columns=["fund_id", "report_date", "nb_name", "net_assets_kzt"])


def fetch() -> pd.DataFrame:
    return parse(http.get(URL).content)
