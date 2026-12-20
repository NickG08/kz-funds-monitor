"""Parsers of kzfunds.sources on small samples cut from the real pages."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest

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


def test_kase_payout_notices():
    from kzfunds.sources import dividends

    new = dividends.parse_notice(
        'АО "BCC Invest" выплатило дивиденды по паям KZPF00000058 (BCCI_cc)',
        "Размер дивиденда на один пай – 1,49 доллар США, сумма выплаты – 661 494,87 долларов США.",
    )
    assert new["isin"] == "KZPF00000058" and new["per_unit"] == 1.49 and new["ccy"] == "USD"
    old = dividends.parse_notice(
        'АО "First Heartland Jusan Invest" сообщило о выплате дивидендов держателям паев KZPF00000132',
        "уведомило KASE о выплате дивидендов держателям паев KZPF00000132 (FHJIag) на общую сумму 15 681,26 долларов США.",
    )
    assert old["per_unit"] is None and old["total"] == 15681.26 and old["ccy"] == "USD"
    tenge = dividends.parse_notice("Фридом выплатило дивиденды по паям KZPF00000082", "Размер дивиденда на один пай – 620,646792 KZT")
    assert tenge["per_unit"] == 620.646792 and tenge["ccy"] == "KZT"
    assert dividends.parse_notice("Изменен состав Правления", "KZPF00000058") is None


def test_growth_adds_payouts_as_cash():
    from types import SimpleNamespace

    from kzfunds.metrics import growth

    ctx = SimpleNamespace(rates=pd.DataFrame())
    f = SimpleNamespace(currency="KZT")
    p0 = pd.Series({"date": date(2026, 1, 1), "unit_price": 100.0})
    p1 = pd.Series({"date": date(2026, 1, 3), "unit_price": 99.0})
    divs = [{"ex": "2026-01-01", "amount": 5.0}, {"ex": "2026-01-02", "amount": 1.25}]
    c, ck = growth(ctx, f, p0, p1, divs)  # the payout on the start day is not counted
    assert round(c, 6) == round((99.0 + 1.25) / 100 - 1, 6) and ck == c


def test_payout_period_and_register_dates():
    from kzfunds.sources.dividends import record_date, register_date

    assert record_date("за январь–март 2025 года") == date(2025, 3, 31)
    assert record_date("за декабрь 2024 года – февраль 2025 года") == date(2025, 2, 28)
    assert record_date("за третий квартал 2024 года") == date(2024, 9, 30)
    assert record_date("за 2023 год") == date(2023, 12, 31)
    assert record_date("за период с 01 сентября по 30 ноября 2023 года") == date(2023, 11, 30)
    # the payment window is not the period
    assert record_date("выплатило с 01 по 14 октября 2025 года дивиденды") is None
    assert register_date("дата фиксации реестра держателей паев для выплаты дивидендов – 31 марта 2021 года") == date(2021, 3, 31)


def test_round_price_is_flagged_only_among_precise_neighbours():
    from kzfunds.metrics import round_prices

    days = [date(2025, 12, d) for d in (29, 30, 31)]
    s = pd.DataFrame({"date": days, "unit_price": [170.0256, 169.0, 168.5569]})
    assert round_prices(s) == [days[1]]
    coarse = pd.DataFrame({"date": days, "unit_price": [12001.37, 12002.0, 12003.15]})
    assert round_prices(coarse) == []


def test_forte_chart_arrays_put_on_their_days():
    """The page dates the price a day early to 12.05.2024 and net assets two days early to 11.05.2024 and a day early
    to 01.10.2024; points before 2023 are not taken; some values have a decimal comma."""
    page = """<script>
        var dataByCurrency = [
                            ['2022-12-30 00:00:00', 900.0],
                            ['2024-05-10 00:00:00', 1039.23682],
                            ['2024-05-11 00:00:00', 1039.22282],
                            ['2024-05-12 00:00:00', 1040.81426],
                            ['2024-05-13 00:00:00', 1040.81426],
                            ['2024-05-14 00:00:00', 1044,90679],
                            ['2024-10-02 00:00:00', 1112.69771],
                            ['2024-10-03 00:00:00', 1105.83115],
        ];
        var dataByCurrencySecond = [
                            ['2024-05-10 00:00:00', 354867.94],
                            ['2024-05-11 00:00:00', 355411.37],
                            ['2024-05-12 00:00:00', 355411.37],
                            ['2024-05-13 00:00:00', 356808.87],
                            ['2024-10-01 00:00:00', 312634.25],
                            ['2024-10-03 00:00:00', 310704.96],
        ];
    </script>"""
    df = forte.parse_chart(page).set_index("date")
    assert list(df.index) == [date(2024, 5, d) for d in (11, 12, 13, 14)] + [date(2024, 10, 2), date(2024, 10, 3)]
    assert df.loc[date(2024, 5, 13), "unit_price"] == 1040.81426 and df.loc[date(2024, 5, 14), "unit_price"] == 1044.90679
    assert df.loc[date(2024, 5, 12), "net_assets"] == 354867.94       # the page's 10.05, two days early
    assert df.loc[date(2024, 5, 13), "net_assets"] == 355411.37       # its 11.05; its 12.05 repeats it
    assert df.loc[date(2024, 5, 14), "net_assets"] == 356808.87       # its 13.05, a day early
    assert df.loc[date(2024, 10, 2), "net_assets"] == 312634.25       # its 01.10, a day early
    assert df.loc[date(2024, 10, 3), "net_assets"] == 310704.96       # right from 03.10
    assert pd.isna(df.loc[date(2024, 5, 11), "net_assets"])


def test_rounded_price_rebuilt_from_net_assets():
    days = [date(2025, 12, d) for d in (29, 30, 31)] + [date(2026, 1, 1)]
    units = 66868.352
    prices = [170.441461, 170.025555, 169.0, 168.556905]
    na = [units * 170.441461, units * 170.025555, 11269537.0, units * 168.556905]
    df = pd.DataFrame({"date": days, "unit_price": prices, "net_assets": na, "net_assets_kzt": [None] * 4})
    out, fixed = clean.fix_rounded(df)
    assert len(fixed) == 1 and fixed[0]["from"] == 169.0
    assert round(out["unit_price"].iloc[2], 4) == 168.5332
    # units moved that day: nothing to rebuild from
    df2 = df.assign(net_assets=[units * 170.441461, units * 170.025555, 11269537.0, 1.1 * units * 168.556905])
    assert clean.fix_rounded(df2)[1] == []


def test_old_broken_rows_stay_off_the_site():
    from datetime import timedelta

    from kzfunds.funds import BY_ID
    from kzfunds.metrics import flags

    recent = (date.today() - timedelta(days=3)).isoformat()
    cov = pd.Series({"stale_days": 0, "last": date.today(), "jumps": [], "nb_diff": None, "fixed": [],
                     "dropped": ["1970-01-01: дата до 2000 г. (битая строка)", "2025-01-01: нет стоимости пая",
                                 f"{recent}: нет стоимости пая", "строка без даты"]})
    got = [x for x in flags(cov, BY_ID["ffin_fixed"], True, 1000) if x["k"] == "broken"]
    assert len(got) == 1 and recent in got[0]["t"]


def test_report_month_end_values_give_ytd_and_years_but_not_short_periods(monkeypatch):
    from types import SimpleNamespace

    from kzfunds import metrics
    from kzfunds.funds import BY_ID
    from kzfunds.metrics import calendar_years, returns, with_ref_prices

    monkeypatch.setattr(metrics.db, "read", lambda t: pd.DataFrame())
    ctx = SimpleNamespace(rates=pd.DataFrame())
    s = pd.DataFrame({"date": [date(2026, 11, 15), date(2026, 11, 19)], "unit_price": [1791.48, 1794.59],
                      "net_assets": [None, None], "net_assets_kzt": [None, None]})
    s2 = with_ref_prices(ctx, BY_ID["bcc_elite"], s)
    p = dict(zip(s2["date"], s2["unit_price"]))
    # the fund's own values (net assets / units), not the audited 1 142,96 and 1 566,05
    assert round(p[date(2023, 12, 31)], 2) == 1151.26 and p[date(2024, 12, 31)] == 1344.03
    assert round(p[date(2025, 12, 31)], 2) == 1560.05
    r = returns(ctx, BY_ID["bcc_elite"], s2)
    assert round(r["ytd"]["c"], 4) == round(1794.59 / p[date(2025, 12, 31)] - 1, 4)
    assert r["1y"] is None and r["3m"] is None  # month ends too far from those start dates
    cal = {c["year"]: round(c["c"], 4) for c in calendar_years(ctx, BY_ID["bcc_elite"], s2)}
    assert cal[2025] == round(p[date(2025, 12, 31)] / 1344.03 - 1, 4)


def test_currency_fund_values_are_converted_and_split_adjusted(monkeypatch):
    from types import SimpleNamespace

    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    monkeypatch.setattr(metrics, "report_prices", lambda fid: {"2026-04-01": 48975.6568, "2026-05-01": 478.2114})
    rates = pd.DataFrame({"USD": [500.0, 450.0], "EUR": [550.0, 500.0]},
                         index=pd.to_datetime(["2026-03-31", "2026-04-30"]))
    ctx = SimpleNamespace(rates=rates)
    s = pd.DataFrame({"date": [date(2026, 11, 15)], "unit_price": [1.03], "net_assets": [None], "net_assets_kzt": [None]})
    p = dict(zip(*[metrics.with_ref_prices(ctx, BY_ID["bcc_wardat"], s)[c] for c in ("date", "unit_price")]))
    assert abs(p[date(2026, 3, 31)] - 48975.6568 / 100 / 500) < 1e-9   # before the 100 $ -> 1 $ nominal change
    assert abs(p[date(2026, 4, 30)] - 478.2114 / 450) < 1e-9


def test_units_table_reads_both_layouts_and_rejects_a_copied_value():
    from kzfunds.uk_reports import units_row

    new = """    Наименование         Количество паев (акций),   Расчетная стоимость пая
          1                         2                            3                              4                             5
ИПИФ "BCC ELITE" (АО
                               569 416,0000                   1,5601                         1,7594                         17,0799
                          Количество пайщиков"""
    r = units_row(new, 1_001_844_000.0)
    assert r["units"] == 569416 and round(r["price_kzt"], 2) == 1759.42
    old = """       Инвестициялық қордың      Айналыстағы пай (акция)
               1                           2                              3                           4                           5
    «BCC Elite¬ ИИПҚ                   350.7700                     1,121.8270                  1,135.3801                    14.6988
                                  Заңды тұлғалардың пайшыларының саны"""
    r = units_row(old, 398_256_000.0)
    assert r["units"] == 350770 and round(r["printed_kzt"], 4) == 1135.3801
    # BCC Elite on 01.08.2024: the printed value is July's; net assets / units says 1 263,86
    copied = old.replace("1,135.3801", "1,243.1704")
    assert units_row(copied, 443_324_000.0) is None


def test_quarterly_series_gives_quarter_multiples_only():
    from types import SimpleNamespace

    from kzfunds.funds import BY_ID
    from kzfunds.metrics import returns

    ctx = SimpleNamespace(rates=pd.DataFrame())
    days = [date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30), date(2026, 9, 30)]
    s = pd.DataFrame({"date": days, "unit_price": [100.0, 102.0, 104.0, 106.0, 108.0],
                      "net_assets": [None] * 5, "net_assets_kzt": [None] * 5})
    r = returns(ctx, BY_ID["halyk_kzbonds"], s)
    assert r["1m"] is None  # no price near 31.08
    assert round(r["3m"]["c"], 4) == round(108 / 106 - 1, 4)
    assert round(r["1y"]["c"], 4) == 0.08


def test_udc_payout_list():
    from kzfunds.sources.dividends import parse_udc

    page = ('<div class="dividends__item"><div class="dividends__item_date">24.02.2026</div>'
            '<div class="dividends__item_value">270.00 долларов США за пай</div></div>'
            '<div class="dividends__item"><div class="dividends__item_date">22.01.2024</div>'
            '<div class="dividends__item_value">212.00 долларов США за пай</div></div>')
    df = parse_udc(page, "KZPF00000751", "USD")
    assert list(df["register_date"]) == ["2026-02-24", "2024-01-22"]
    assert list(df["per_unit"]) == [270.0, 212.0]


def test_coarse_two_decimal_price_is_flagged_only_near_one():
    from kzfunds.metrics import coarse_price_step

    near_one = pd.DataFrame({"unit_price": [1.03, 1.03, 1.04]})
    assert round(coarse_price_step(near_one), 4) == round(0.01 / 1.04, 4)
    assert coarse_price_step(pd.DataFrame({"unit_price": [1791.48, 1794.59]})) is None   # 0.01 of 1 791 is fine
    assert coarse_price_step(pd.DataFrame({"unit_price": [8.75, 8.72]})) is None          # 0.11%: under the bar
    assert coarse_price_step(pd.DataFrame({"unit_price": [1.14484, 1.14512]})) is None  # five decimals


def test_alatau_notice_fund_and_day_come_from_the_text_not_the_title():
    from kzfunds.sources.alatau_news import listed, parse_notice

    text = ("Внеочередной выкуп паев Интервального паевого инвестиционного фонда «harMONEY» (03.06.26) 03.06.2026 "
            "Акционерное общество «Alatau City Invest» уведомляет пайщиков Интервального паевого инвестиционного "
            "фонда «doSTAR» (далее – ИПИФ «doSTAR»), находящийся под управлением Компании, о том, что «4» июня "
            "2026 г. пройдет внеочередной выкуп паев ИПИФ «doSTAR». Согласно пункту 54 главы 5 Правил ...")
    assert parse_notice(text) == [("alatau_dostar", "2026-06-04")]
    two = "о том, что «18» июля 2025 г. пройдет внеочередной выкуп паев ИПИФ «allEM» и «allGA». Согласно"
    assert parse_notice(two) == [("alatau_allem", "2025-07-18"), ("alatau_allga", "2025-07-18")]
    assert parse_notice("Выплата дивидендов по акциям") is None
    page = '<span>17.07.2025</span><a href="/news/vneocherednoi-vikup-paev-x-170725">'
    assert listed(page) == [("2025-07-17", "/news/vneocherednoi-vikup-paev-x-170725")]


def test_announced_redemption_inside_a_window_is_extraordinary_and_not_counted_twice(monkeypatch):
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    days = pd.date_range("2025-06-01", "2025-08-10").date
    units = [1000.0] * len(days)
    i15, i18 = list(days).index(date(2025, 7, 15)), list(days).index(date(2025, 7, 18))
    for k in range(i15, len(days)):
        units[k] -= 50     # the window: 50 units on the 15th
    for k in range(i18, len(days)):
        units[k] -= 20     # announced: 20 units on the 18th, inside the window's four days
    s = pd.DataFrame({"date": days, "unit_price": 10.0, "net_assets": [u * 10.0 for u in units]})
    monkeypatch.setattr(metrics, "redemption_notices",
                        lambda fid: {date(2025, 7, 18): "Alatau City Invest, сообщение от 17.07.2025"})
    monkeypatch.setattr(metrics, "_csd_check", lambda f, recs: recs)
    got = {(r["d"], r["kind"]): r["units"] for r in metrics.window_redemptions(BY_ID["alatau_allga"], s)}
    assert got == {("2025-07-15", "window"): 50.0, ("2025-07-18", "extra"): 20.0}


def test_national_bank_file_link_is_read_from_the_page_and_renamed_halyk_funds_match():
    from kzfunds.sources.nationalbank import file_url, match_fund

    page = '<a href="https://nationalbank.kz/file/download/139911">xlsx</a>'
    assert file_url(page) == "https://nationalbank.kz/file/download/139911"
    assert match_fund('ИПИФ "Облигации в $"') == "halyk_val"
    assert match_fund('ИПИФ "Глобальные акции"') == "halyk_persp"
    assert match_fund('ИПИФ "Bolashaq – Акции будущего"') == "halyk_global"
    assert match_fund('ИПИФ "KZ - Облигации"') == "halyk_kzbonds"


def test_an_announced_redemption_over_two_days_gives_two_rows(monkeypatch):
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    days = pd.date_range("2025-08-01", "2025-09-20").date
    units = [1000.0] * len(days)
    for day, n in ((date(2025, 8, 29), 30), (date(2025, 8, 30), 10)):
        for k in range(list(days).index(day), len(days)):
            units[k] -= n
    s = pd.DataFrame({"date": days, "unit_price": 10.0, "net_assets": [u * 10.0 for u in units]})
    monkeypatch.setattr(metrics, "redemption_notices", lambda fid: {date(2025, 8, 29): "сообщение от 28.08.2025"})
    monkeypatch.setattr(metrics, "_csd_check", lambda f, recs: recs)
    got = {(r["d"], r["kind"]): r["units"] for r in metrics.window_redemptions(BY_ID["alatau_dostar"], s)}
    assert got == {("2025-08-29", "extra"): 30.0, ("2025-08-30", "extra"): 10.0}


def test_a_one_day_wrong_net_assets_is_restored_from_units_and_price():
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    metrics.NAV_RESTORED.clear()
    days = pd.date_range("2024-05-01", "2024-05-31").date
    price = [100.0 + i * 0.1 for i in range(len(days))]
    nav = [p * 1000 for p in price]          # 1000 units throughout
    i = list(days).index(date(2024, 5, 24))
    nav[i] = 856_000.0                        # the manager published another day's figure
    s = pd.DataFrame({"date": days, "unit_price": price, "net_assets": nav, "net_assets_kzt": nav})
    out = metrics.restore_nav(BY_ID["ffin_goodwill"], s)
    assert abs(out.at[i, "net_assets"] - price[i] * 1000) < 1e-6
    assert metrics.NAV_RESTORED[("ffin_goodwill", "2024-05-24")][0] == 856_000.0
    # units differ before and after: not restored
    metrics.NAV_RESTORED.clear()
    nav2 = list(nav); nav2[i + 1] = price[i + 1] * 1100
    for k in range(i + 1, len(days)):
        nav2[k] = price[k] * 1100
    out2 = metrics.restore_nav(BY_ID["ffin_goodwill"], s.assign(net_assets=nav2, net_assets_kzt=nav2))
    assert out2.at[i, "net_assets"] == 856_000.0 and not metrics.NAV_RESTORED


def test_a_copied_figure_is_restored_only_when_rare_and_confirmed(monkeypatch):
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    days = pd.date_range("2024-09-01", "2024-09-30").date
    price = [5800.0 + 3 * i for i in range(len(days))]
    nav = [p * 150_000 for p in price]
    i = list(days).index(date(2024, 9, 18))
    price[i] = price[i - 1]                       # the manager did not update the price
    s = pd.DataFrame({"date": days, "unit_price": price, "net_assets": nav, "net_assets_kzt": nav})
    isin = BY_ID["ffin_goodwill"].isin
    monkeypatch.setattr(metrics, "CSD_MONTHS", {isin: ({"2024-08"}, "2026-07")})   # September: no operations
    metrics.PRICE_RESTORED.clear()
    out = metrics.restore_nav(BY_ID["ffin_goodwill"], s)
    assert abs(out.at[i, "unit_price"] - (5800.0 + 3 * i)) < 1e-6
    assert "операций с паями в 09.2024 не было" in metrics.PRICE_RESTORED[("ffin_goodwill", "2024-09-18")][2]
    # operations that month and no copied row: no proof, left as published
    monkeypatch.setattr(metrics, "CSD_MONTHS", {isin: ({"2024-09"}, "2026-07")})
    metrics.PRICE_RESTORED.clear()
    assert metrics.restore_nav(BY_ID["ffin_goodwill"], s).at[i, "unit_price"] == price[i] and not metrics.PRICE_RESTORED


def test_base_rate_falls_back_to_the_site_tables_when_the_api_is_down(monkeypatch):
    from kzfunds.sources import benchmarks

    def down(*a, **k):
        raise ConnectionError("reset")
    monkeypatch.setattr(benchmarks.http, "get", down)
    monkeypatch.setattr(benchmarks, "_site_decisions",
                        lambda years: [{"date": "2026-10-27", "rate": 15.75}, {"date": "2026-09-07", "rate": 16.25}])
    monkeypatch.setattr(benchmarks, "_release_decisions", lambda years: [])
    df = benchmarks.base_rate(date(2024, 1, 1))
    assert list(df["rate"]) == [16.25, 15.75]


def test_base_rate_takes_a_year_without_a_table_and_newer_decisions_from_the_press_releases(monkeypatch):
    """04.12.2026: the API down, the 2026 table emptied, the day's decision only in a press release."""
    from kzfunds.sources import benchmarks

    def down(*a, **k):
        raise ConnectionError("reset")
    monkeypatch.setattr(benchmarks.http, "get", down)
    monkeypatch.setattr(benchmarks, "_site_decisions", lambda years: [{"date": "2025-12-01", "rate": 18.0}])
    asked = []
    def releases(years):
        asked.extend(years)
        return [{"date": "2025-12-01", "rate": 18.0, "source": "release"},
                {"date": "2026-10-27", "rate": 15.75, "source": "release"},
                {"date": "2026-12-07", "rate": 15.75, "source": "release"}]
    monkeypatch.setattr(benchmarks, "_release_decisions", releases)
    monkeypatch.setattr(benchmarks, "date", type("D", (date,), {"today": staticmethod(lambda: date(2026, 12, 4))}))
    df = benchmarks.base_rate(date(2024, 1, 1))
    assert 2026 in asked
    assert [str(d) for d in df["date"]] == ["2025-12-01", "2026-10-27", "2026-12-07"]
    assert list(df["source"]) == ["table", "release", "release"]


def test_the_decisions_table_parses_dates_written_with_a_space():
    from kzfunds.sources import benchmarks

    html = ("<tr><th>Дата</th></tr><tr><td>10.03.2022</td><td>13,50</td><td>12,50 - 14,50</td></tr>"
            "<tr><td>26.04 .2022</td><td>14,00</td><td>13,00 - 15,00</td></tr>")
    assert benchmarks.parse_decisions_table(html) == [{"date": "2022-03-10", "rate": 13.5},
                                                      {"date": "2022-04-26", "rate": 14.0}]


def test_base_rate_press_releases_list():
    from kzfunds.sources import benchmarks

    html = """<div class="posts__item"><h3 class="posts__title"><a href="/ru/news/press-relizy/20925" >О сохранении
    базовой ставки на уровне 15,75% по итогам прогнозного раунда</a></h3><div class="posts__meta">04.12.2026</div></div>
    <div class="posts__item"><h3 class="posts__title"><a href="/ru/news/press-relizy/20679">О решениях по базовой ставке
    в 2027 году</a></h3>23.11.2026</div>
    <div class="posts__item"><h3 class="posts__title"><a href="/ru/news/press-relizy/19652">О снижении базовой ставки до
    17,00%</a></h3>05.06.2026</div>"""
    assert benchmarks.parse_release_list(html) == [
        {"announced": "2026-12-04", "rate": 15.75, "url": "/ru/news/press-relizy/20925"},
        {"announced": "2026-06-05", "rate": 17.0, "url": "/ru/news/press-relizy/19652"}]


@pytest.mark.parametrize("announced, effective", [
    ("2026-07-24", "2026-07-27"), ("2026-09-04", "2026-09-07"),   # Friday -> Monday (the 2026 table)
    ("2026-10-23", "2026-10-27"),                                 # Republic Day on Sunday 25.10 -> Monday off
    ("2025-03-07", "2025-03-11"),                                 # 8 March on Saturday -> Monday off
    ("2026-03-06", "2026-03-10"), ("2024-11-29", "2024-12-02"), ("2022-12-05", "2022-12-06")])
def test_a_press_release_decision_takes_effect_the_next_working_day(announced, effective):
    from kzfunds.sources import benchmarks

    assert benchmarks.release_effective_date(date.fromisoformat(announced)).isoformat() == effective


def test_merging_base_rate_decisions_never_loses_a_held_one():
    from kzfunds.sources import benchmarks

    held = pd.DataFrame({"date": ["2025-12-01", "2026-07-27", "2026-12-07"], "rate": [18.0, 16.75, 15.75],
                         "source": ["table", "table", "release"]})
    new = pd.DataFrame({"date": ["2025-12-01", "2026-12-08"], "rate": [18.0, 15.75], "source": ["table", "table"]})
    df = benchmarks.merge_decisions(held, new)
    # the 2026 table went missing: 27.07 kept; the table's 08.12 replaces the release's provisional 07.12
    assert list(df["date"]) == ["2025-12-01", "2026-07-27", "2026-12-08"]
    assert list(df["source"]) == ["table", "table", "table"]
    # a held table without the source column (made before it was added)
    assert list(benchmarks.merge_decisions(held[["date", "rate"]], new)["date"])[-1] == "2026-12-08"


def test_a_price_confirmed_by_hand_is_restored_from_net_assets_and_units(monkeypatch):
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    days = pd.date_range("2024-01-10", "2024-01-25").date
    price = [10.3 + 0.001 * i for i in range(len(days))]
    nav = [p * 3_333_716.1 for p in price]
    i = list(days).index(date(2024, 1, 18))
    price[i] *= 0.995                                       # published 0.5% too low, net assets right
    s = pd.DataFrame({"date": days, "unit_price": price, "net_assets": nav, "net_assets_kzt": [v * 450 for v in nav]})
    monkeypatch.setattr(metrics, "PRICE_CONFIRMED", {("bcc_val", "2024-01-18"): "KASE"})
    monkeypatch.setattr(metrics, "CSD_MONTHS", {})
    metrics.PRICE_RESTORED.clear()
    out = metrics.restore_nav(BY_ID["bcc_val"], s)
    assert abs(out.at[i, "unit_price"] - (10.3 + 0.001 * i)) < 1e-9


def test_cpi_levels_come_from_the_to_december_figures_not_chained_months():
    import pandas as pd
    from kzfunds.sources.cpi import file_url, index_levels

    page = ('<td>Индекс потребительских цен по регионам</td><a href="/api/iblock/element/53473/file/ru/">'
            '<td>Индекс потребительских цен и его составляющие за 2022-2026гг.</td><a href="/api/iblock/element/14511/file/ru/">')
    assert file_url(page).endswith("/element/14511/file/ru/")
    df = pd.DataFrame({"month": ["2025-11", "2025-12", "2026-01", "2026-11"],
                       "mom": [100.8, 100.9, 101.0, 100.8], "dec": [111.4, 112.3, 101.0, 108.3], "yoy": [0, 0, 0, 0]})
    lv = index_levels(df)
    assert lv["2025-12"] == 112.3 and round(lv["2026-11"] / lv["2025-12"] - 1, 4) == 0.083


@pytest.mark.parametrize("day, working", [
    ("2023-07-06", False), ("2023-07-07", False), ("2023-07-01", True),   # Capital Day + the government's transfer
    ("2025-06-06", False),                                                  # Kurban ait
    ("2024-05-04", True), ("2024-05-08", False),                            # order of 17.04.2024 No 109
    ("2026-03-09", False), ("2026-03-24", False), ("2026-03-25", False),    # holidays on a weekend move on
    ("2026-08-31", True),                                                   # 30 August no longer a day off (2026)
    ("2022-10-25", False), ("2021-10-25", True), ("2021-12-17", False), ("2021-12-01", False), ("2022-12-01", True),
    ("2020-05-11", True), ("2020-05-08", False), ("2026-01-07", False),
    # 2027: Constitution Day on 15 March, Nauryz on a Sunday moves to the 24th, 30 August a working day
    ("2027-03-15", False), ("2027-03-24", False), ("2027-08-30", True), ("2027-05-17", True),
    # 2028: 1-2 January on a weekend -> 3 and 4 January off; 7 May (Sun) -> 8 May; 16 December (Sat) -> 18 December
    ("2028-01-03", False), ("2028-01-04", False), ("2028-01-05", True), ("2028-05-08", False), ("2028-05-05", False),
    ("2028-12-18", False), ("2028-12-19", True),
])
def test_kazakhstan_working_days(day, working):
    from kzfunds import kz_calendar

    assert kz_calendar.is_working_day(date.fromisoformat(day)) is working


def test_kazakhstan_calendar_neighbours_and_range():
    from kzfunds import kz_calendar

    assert kz_calendar.prev_working_day(date(2023, 7, 10)) == date(2023, 7, 5)   # 6-9 July off
    assert kz_calendar.next_working_day(date(2025, 6, 5)) == date(2025, 6, 9)    # Kurban ait, then the weekend
    with pytest.raises(ValueError):
        kz_calendar.is_working_day(date(2029, 1, 3))


def test_redeemed_units_are_checked_against_the_depository(monkeypatch):
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    f = BY_ID["forte_tabys"]
    monkeypatch.setitem(metrics.CSD_UNITS, f.isin, {"2025-01": 100, "2025-07": 10, "2025-10": 5})
    monkeypatch.setitem(metrics.CSD_MONTHS, f.isin, ({"2025-01", "2025-07", "2025-10"}, "2025-12"))
    src = "ежедневные данные УК; месяц подтверждён статистикой ЦД"
    red = [{"d": "2025-01-27", "units": 99.67, "src": src}, {"d": "2025-07-25", "units": 10.23, "src": src},
           {"d": "2025-10-27", "units": 40.0, "src": src}, {"d": "2026-01-26", "units": 3.0, "src": src}]
    issues = metrics.csd_units_check(f, red)
    assert [r["src"].endswith("число паёв подтверждено статистикой ЦД") for r in red] == [True, True, False, False]
    assert len(issues) == 1 and issues[0]["k"] == "csd" and "10.2025" in issues[0]["t"]


def test_the_report_row_and_its_check_against_daily_prices(monkeypatch):
    from kzfunds import metrics, uk_reports
    from kzfunds.funds import BY_ID

    text = ("Количество паев   Расчетная стоимость пая\n"
            "  1          2          3          4\n"
            "  146 744,74579     6 334,68     6 442,45     14,68\n")
    assert uk_reports.report_row(text) == {"units": 146744.74579, "price_start": 6334.68, "price_end": 6442.45,
                                           "yield_pct": 14.68}
    days = pd.date_range("2025-10-25", "2026-11-02").date
    px = {d: 5600.0 for d in days}
    px[date(2025, 10, 31)] = 5617.77
    px[date(2026, 10, 30)] = 6400.00
    px[date(2026, 10, 31)] = 6442.45
    s = pd.DataFrame({"date": days, "unit_price": [px[d] for d in days],
                      "net_assets": [px[d] * 146744.74579 for d in days]})
    rows = pd.DataFrame([
        {"fund_id": "ffin_goodwill", "report_date": "2026-11-01", "units": 146744.74579, "price_start": 6334.68,
         "price_end": 6442.45, "yield_pct": 14.68},
        {"fund_id": "ffin_goodwill", "report_date": "2026-12-01", "units": 146744.74579, "price_start": 6442.45,
         "price_end": 6442.45, "yield_pct": 14.68}])    # repeats the month before
    monkeypatch.setattr(metrics, "report_rows", lambda fid: rows)
    out = metrics.report_rows_check(None, BY_ID["ffin_goodwill"], s)
    assert [x["k"] for x in out] == ["ukcheck"]
    assert "в 1 из них" in out[0]["t"] and "повторяет предыдущий месяц" in out[0]["t"]


def test_the_report_yield_is_per_annum_over_the_days_between_month_ends(monkeypatch):
    """GoodWill on 30.11.2024: 15,45% over 366 days (29.02.2024 inside) is 15,41% a year, as the report prints."""
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    days = pd.date_range("2023-11-25", "2024-12-02").date
    px = {d: 5409.30 for d in days}
    px.update({date(2024, 11, 30): 6244.93})
    s = pd.DataFrame({"date": days, "unit_price": [px[d] for d in days], "net_assets": [None] * len(days)})
    rows = pd.DataFrame([{"fund_id": "ffin_goodwill", "report_date": "2024-12-01", "units": 146610.1363,
                          "price_start": 6137.78, "price_end": 6244.93, "yield_pct": 15.41}])
    monkeypatch.setattr(metrics, "report_rows", lambda fid: rows)
    monkeypatch.setattr(metrics.db, "read", lambda table: pd.DataFrame())
    out = metrics.report_rows_check(None, BY_ID["ffin_goodwill"], s)
    assert out[0]["t"].endswith("в 1 из них")


def test_the_borrowing_note_tells_the_borrowed_money_now_and_before():
    from kzfunds import metrics
    from kzfunds.funds import BY_ID
    from kzfunds.uk_reports import LIAB_LINES

    def P(d, nav, repo, other=0.0, secs=1.0, loans=0.0):
        ln = dict.fromkeys(LIAB_LINES, 0.0) | {"repo_kzt": repo, "loans_kzt": loans, "payables_kzt": other}
        liab = repo + loans + other
        return {"date": d, "nav": nav, "liab": liab, "lev": 1 + liab / nav, "secs": secs, "lines": ln,
                "borrow": repo + loans, "src": "отчёт УК"}

    def NB(d, nav, liab, secs=1.0):
        return {"date": d, "nav": nav, "liab": liab, "lev": 1 + liab / nav, "secs": secs, "lines": None,
                "borrow": None, "src": "Нацбанк"}

    # Fixed Income: borrowing from 5% of net assets is a spell; 3% after a month at 0 is not
    now = [P("2025-07-31", 100e6, 22e6, secs=1.21), P("2025-08-31", 100e6, 0.0), P("2025-09-30", 100e6, 3e6),
           P("2025-11-30", 100e6, 10e6, secs=1.1), P("2026-04-30", 100e6, 8e6), P("2026-05-31", 100e6, 21e6),
           P("2026-11-30", 5_200e6, 3_500e6, secs=1.63)]
    t = metrics.leverage_note(BY_ID["ffin_fixed"], now)
    assert t.startswith("Фонд занимает деньги через сделки РЕПО — 3 500 млн ₸ (67% СЧА) (отчёт УК на 30.11.2026)")
    assert "Ценные бумаги — 163% СЧА" in t and "примерно в 1,6 раза сильнее" in t
    assert "Заёмные средства с 30.11.2025: 10% на 30.11.2025 → 21% на 31.05.2026 → 67% на 30.11.2026 (доля СЧА)" in t
    assert "Раньше: на 31.07.2025 фонд занимал деньги через сделки РЕПО — 22% СЧА" in t and "На 31.08.2025 займов нет" in t
    # liabilities that are settlements are not borrowing
    assert metrics.leverage_note(BY_ID["ffin_goodwill"], [P("2025-12-31", 100e6, 0.0, other=3.7e6)]) is None
    t = metrics.leverage_note(BY_ID["ffin_goodwill"], [P("2025-12-31", 100e6, 0.0, other=6.8e6)])
    assert t.startswith("Займов у фонда нет; обязательства — 7% СЧА: кредиторская задолженность 6,8%")
    # the National Bank's total only: from 10%, make-up unknown
    assert metrics.leverage_note(BY_ID["std_euro"], [NB("2026-10-31", 100e6, 8e6)]) is None
    t = metrics.leverage_note(BY_ID["std_euro"], [NB("2025-12-31", 100e6, 24e6), NB("2026-10-31", 100e6, 13e6)])
    assert t.startswith("Обязательства фонда — 13 млн ₸, 13% СЧА (Нацбанк на 31.10.2026). Из чего они состоят, не публикуется")
    assert "Обязательства с 31.12.2025: 24% на 31.12.2025 → 13% на 31.10.2026 (доля СЧА)" in t


def test_the_balance_lines_are_read_from_the_end_column():
    from kzfunds.uk_reports import balance_lines

    t = """Итого активы                         7 391 581 995,65   7 142 590 858,99
Обязательства
Выкуп ценных бумаг инвестиционного
фонда
Дивиденды к выплате                                     43 550 822,70
Займы полученные
Производные финансовые инструменты   -                  0
Кредиторская задолженность           9 855 383,40       9 328 900,76
Обязательства по операциям "РЕПО"    1 344 494 655,44   1 326 485 597,68
Прочие обязательства                 0                  0
Итого обязательства                  1 354 350 038,84   1 379 365 321,14
"""
    b = balance_lines(t)
    assert b["dividends_kzt"] == 0 and b["redeem_kzt"] == 0 and b["loans_kzt"] == 0 and b["derivatives_kzt"] == 0
    assert b["payables_kzt"] == 9_855_383.40 and b["repo_kzt"] == 1_344_494_655.44 and b["liab_kzt"] == 1_354_350_038.84


def test_the_scanned_reports_give_the_repo_of_halyk_and_standard():
    import pandas as pd
    from kzfunds import metrics
    from kzfunds.funds import BY_ID

    pts = {p["date"]: p for p in metrics.leverage_points(BY_ID["halyk_val"], pd.DataFrame())}
    p = pts["2026-11-30"]
    assert p["lines"]["repo_kzt"] == 1_321_345_000 and round(p["borrow"] / p["nav"], 3) == 0.133
    assert pts["2026-10-31"]["liab"] == 1_895_455_000
    p = {p["date"]: p for p in metrics.leverage_points(BY_ID["std_euro"], pd.DataFrame())}["2026-09-30"]
    assert p["cur"] == "$" and round(p["borrow"] / p["nav"], 4) == 0.1143


def test_a_scanned_figure_and_a_report_date_are_read():
    from kzfunds.scan_balance import _date_of, _figure, halyk_urls

    assert _figure("11 207 140") == 11_207_140 and _figure("16 146 552,29") == 16_146_552.29
    assert _figure("-") == 0 and _figure(", 150") == 150 and _figure("14.297 225") == 14_297_225
    assert _figure("о") is None
    assert _date_of("https://stdi.kz/downloads/files/IPIF_01_12_2026.pdf") == "2026-12-01"
    assert _date_of("x/IPIF_Evroobligacii_otchet_po_fondu_ot_1_oktyabrya_2026g.pdf") == "2026-10-01"
    assert _date_of("x/20-Otchet-po-fondu-na-010625-ipif6.pdf") == "2025-06-01"
    assert halyk_urls("halyk_global", "2024-01-01")[-1].endswith("pif-reports/report_010124_global.pdf")


def test_the_annual_inflation_falls_back_to_the_statistics_bureau(monkeypatch):
    import pandas as pd
    from kzfunds import metrics

    tables = {"indicators": pd.DataFrame(columns=["date", "annualInflation"]),
              "cpi": pd.DataFrame({"month": ["2026-10", "2026-11"], "mom": [100.5, 100.8], "dec": [107.5, 108.3],
                                   "yoy": [109.2, 109.2]})}
    monkeypatch.setattr(metrics.db, "read", lambda t: tables[t])
    assert metrics.inflation() == {"annual": 9.2, "date": "2026-11-30", "src": "Бюро статистики"}
    tables["indicators"] = pd.DataFrame({"date": ["2026-11-17"], "annualInflation": [9.2]})
    assert metrics.inflation()["src"] == "НБРК"


def test_a_report_without_the_net_assets_line_gives_assets_minus_liabilities():
    from kzfunds import regform

    text = """(в тысячах теңге)
Итого активы:                                   14                  861 964                  871 294
Обязательства
Кредиторская задолженность                      19                     752                       701
Итого обязательства                             22                     752                       701
"""
    r = regform.parse(text)
    assert not r["checked"] and r["nav_from_al"]
    assert (r["nav_end"], r["nav_start"]) == (861_212, 870_593)


def test_a_report_in_thousands_is_checked_against_daily_net_assets_with_its_rounding(monkeypatch):
    from types import SimpleNamespace
    from kzfunds import metrics

    nav = pd.DataFrame({"fund_id": ["f", "f", "g"],
                        "date": [date(2025, 2, 28), date(2025, 4, 30), date(2025, 2, 28)],
                        "net_assets_kzt": [784_655_768.0, 417_209_299.0, 100_000_002.0]})
    monkeypatch.setattr(metrics, "UK_REPORTS", {"f": {"2025-03-01": 784_654_000.0, "2025-05-01": 417_137_000.0},
                                                "g": {"2025-03-01": 100_000_000.5}})
    monkeypatch.setattr(metrics, "UK_ISSUES", {})
    metrics.check_reports_against_daily(SimpleNamespace(nav=nav))
    # BCC rounds to thousands: 1 768 ₸ is rounding, 72 299 ₸ is not; a report to the tenge keeps the 1 ₸ check
    assert [t[:24] for t in metrics.UK_ISSUES["f"]] == ["отчёт УК на 01.05.2025: "]
    assert len(metrics.UK_ISSUES["g"]) == 1


def test_jumps_of_a_fund_whose_collection_failed_come_from_the_stored_history():
    s = pd.DataFrame({"date": [date(2024, 6, 20), date(2024, 6, 21)], "unit_price": [13130.2, 9964.73],
                      "net_assets": [121_949_700.0, 92_550_030.0], "net_assets_kzt": [None, None]})
    j = json.loads(json.dumps(clean.find_jumps(s), default=str))
    assert len(j) == 1 and str(j[0]["date"]) == "2024-06-21"


def test_bcc_chart_page_rows():
    payload = [{"data": 1}, {"$k": 2}, [3, 4, 5],
               {"date": 6, "currency": 7, "cost_currency": 8, "assets_currency": 9, "assets_kzt": 9},
               {"date": 10, "currency": 7, "cost_currency": 11, "assets_currency": 12, "assets_kzt": 12},
               {"date": 13, "currency": 7, "cost_currency": 11, "assets_currency": 14, "assets_kzt": 14},
               "12-02-2026", "KZT", 0, 0, "24-02-2026", 1.0, 5000000.0, "16-12-2026", 875489972.73]
    page = '<script type="application/json" id="__NUXT_DATA__">' + json.dumps(payload) + "</script>"
    df = bcc.parse_graph(page)
    # the ETF's days before its start carry a price of 0: no price
    assert [str(d) for d in df["date"]] == ["2026-02-24", "2026-12-16"]
    assert df["net_assets_kzt"].tolist() == [5000000.0, 875489972.73]


def test_payout_notices_kase_did_not_return_now_are_kept():
    from kzfunds.sources import dividends

    cols = ["isin", "per_unit", "total", "ccy", "record_date", "register_date", "news_date", "news_id", "source"]
    old = pd.DataFrame([["BCC", 1.66, None, "USD", None, None, "2026-04-02", 1, "KASE"],
                        ["FF", 0.5, None, "KZT", None, None, "2026-04-03", 2, "KASE"],
                        ["UDC", 270.0, None, "USD", None, "2026-02-24", "2026-02-24", None, "UD Capital"]], columns=cols)
    new = pd.DataFrame([["FF", 0.55, None, "KZT", None, None, "2026-04-03", 2, "KASE"]], columns=cols)  # BCC page failed
    out = dividends.keep_old_notices(new, old)
    assert sorted(out["isin"]) == ["BCC", "FF"]                       # the site list is not a KASE notice
    assert out.loc[out["isin"] == "FF", "per_unit"].tolist() == [0.55]  # read again: the new copy wins
