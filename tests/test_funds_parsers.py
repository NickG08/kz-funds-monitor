"""Parsers of kzfunds.sources on small samples cut from the real pages."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd

from kzfunds import clean
from kzfunds.sources import alatau, bcc, dataplot, forte, freedom, nationalbank


def test_halyk_picks_fund_currency_and_kzt_assets():
    raw = json.dumps(
        {
            "KZT": {"share": [{"x": "2026-11-15", "y": 508.57}], "na": [{"x": "2026-11-15", "y": 9.65e9}]},
            "USD": {"share": [{"x": "2026-11-15", "y": 1.14466}], "na": [{"x": "2026-11-15", "y": 21725048.6}]},
        }
    )
    page = f'<div data-plot="{raw.replace(chr(34), "&quot;")}"></div>'
    df = dataplot.parse_halyk(dataplot.extract(page), "USD")
    row = df.iloc[0]
    assert row["date"] == date(2026, 11, 15)
    assert row["unit_price"] == 1.14466
    assert row["net_assets"] == 21725048.6
    assert row["net_assets_kzt"] == 9.65e9


def test_unix_day_handles_utc_and_almaty_midnight():
    assert dataplot.unix_day(1678924800) == date(2023, 3, 16)  # 00:00 UTC
    assert dataplot.unix_day(1794682800) == date(2026, 11, 15)  # 18:00 UTC = 00:00 Almaty


def test_compressed_standard_and_udc():
    std = "[Ox1709078400a1b19999.2832COx1709164800a0.99b19799.62305C}]"
    df = dataplot.parse_compressed(std)
    assert list(df["unit_price"]) == [1.0, 0.99]
    assert list(df["net_assets"]) == [19999.2832, 19799.62305]
    udc = "[Ox1678924800y10000COx1679011200y9999.81C}]"
    df = dataplot.parse_compressed(udc)
    assert list(df["unit_price"]) == [10000.0, 9999.81]
    assert df["net_assets"].isna().all()


def _nuxt(objects: list[dict]) -> str:
    """Encode objects the way Nuxt does: values replaced by indexes into one array."""
    flat: list = [None]
    refs = []
    for obj in objects:
        ref = {}
        for k, v in obj.items():
            flat.append(v)
            ref[k] = len(flat) - 1
        refs.append(ref)
    payload = json.dumps(flat[:1] + refs + flat[1:])
    # shift indexes by the number of objects inserted before the values
    shifted = json.loads(payload)
    for ref in shifted[1 : 1 + len(refs)]:
        for k in ref:
            ref[k] += len(refs)
    return f'<script type="application/json" id="__NUXT_DATA__">{json.dumps(shifted)}</script>'


def test_bcc_history_and_listing():
    page = _nuxt(
        [
            {"date": "15-11-2026", "currency": "USD", "cost_currency": 13.3702, "assets_currency": 9.86e7, "assets_kzt": 4.38e10},
            {"date": "01-01-1970", "currency": "USD", "cost_currency": 1.0, "assets_currency": 1, "assets_kzt": 1},
        ]
    )
    df = bcc.parse_history(page)
    assert df.iloc[0]["unit_price"] == 13.3702
    listing = _nuxt([{"url": "/l/bcc-elite", "price": 1791.48, "date": "15-11-2026"}])
    assert bcc.parse_listing(listing)["/l/bcc-elite"] == {"date": "2026-11-15", "unit_price": 1791.48}


def test_alatau_flight_chunks():
    inner = '["$","$L48",null,{"historicalData":[{"_id":"a","netAmount":185021413.6,"costAmount":10001.1575,"name":"harmoney","date":"2018-10-25T00:00:00.000Z"}]}]'
    page = f"<script>self.__next_f.push([1,{json.dumps(inner)}])</script>"
    df = alatau.parse(page)
    assert df.iloc[0]["date"] == date(2018, 10, 25)
    assert df.iloc[0]["unit_price"] == 10001.1575


def test_freedom_broken_row_becomes_nan_and_is_dropped():
    payload = {
        "37": [
            {"date": "02-01-2025", "value": "160.1", "income_value": "5e9", "income_value_usd": "1.1e7", "is_active": True},
            {"date": "01-01-2025", "value": "01.01.2025", "income_value": "5e9", "income_value_usd": None, "is_active": True},
        ]
    }
    df = freedom.parse(payload, "37", "USD")
    assert df["unit_price"].isna().sum() == 1
    cleaned = clean.clean(df, today=date(2025, 2, 1))
    assert len(cleaned.data) == 1
    assert cleaned.dropped == ["2025-01-01: нет стоимости пая"]


def test_forte_key_figures_and_regulator_form():
    text = (
        "Показатель на 31.10.2026   Значение\n"
        "   Стоимость пая, USD                      1 279,15\n"
        "   СЧА, USD                               134 400\n"
        "   СЧА, KZT                             61 000 175\n1300\n"
    )
    assert forte.parse_report(text) == {
        "date": "2026-10-31", "unit_price": 1279.15, "net_assets": 134400.0, "net_assets_kzt": 61000175.0,
    }
    form = "Отчет\n на 01.06.2026 года\n   ИПИФ «TABYS        \n      105.0695   582.3001   630.0019   96.4537  0.0000\n"
    row = forte.parse_report(form)
    assert row["date"] == "2026-05-31"
    assert row["unit_price_kzt"] == 630001.9


def test_national_bank_names_match_funds():
    assert nationalbank.match_fund('ИПИФ "Halyk Tenge"') == "halyk_kzbonds"
    assert nationalbank.match_fund("БПИФ\xa0\"Индекс\xa0KASE\"") == "bcc_kasx"
    assert nationalbank.match_fund('БПИФ "MBM Index KASE"') == "bcc_mbm"
    assert nationalbank.match_fund('ИПИФ "állEM"') == "alatau_allem"
    assert nationalbank.match_fund("ЗПИФРИ") is None


def test_jump_kinds():
    base = {"date": [date(2024, 1, 1), date(2024, 1, 2)], "net_assets_kzt": [None, None]}
    renominal = pd.DataFrame(base | {"unit_price": [100.0, 10.0], "net_assets": [1000.0, 1000.0]})
    payout = pd.DataFrame(base | {"unit_price": [100.0, 75.0], "net_assets": [1000.0, 750.0]})
    assert clean.find_jumps(renominal)[0]["kind"].startswith("смена номинала")
    assert clean.find_jumps(payout)[0]["kind"].startswith("паёв столько же")
