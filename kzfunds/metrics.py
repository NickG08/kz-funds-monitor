"""Everything the page shows per fund, computed from the stored data.

Returns are the growth of the unit price over a period, not annualised
(as investfunds.ru and the Bank of Russia show them); the annualised figure
by the Kazakh regulator's formula ((P1/P2 - 1) / N * 365, ARDFM resolution
No. 259) goes alongside for comparison with the managers' own sites. For a
period of exactly one year the two coincide.

Periods run back from the fund's latest published price. The start price is
the last one published on or before the start date; a fund younger than the
period gets no figure.

Tenge figures use the NBRK rate set for the day after the price date: that
is the rate the managers themselves use (checked on Halyk, BCC and Freedom,
1 124 days, 100% match).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from pathlib import Path

import pandas as pd

from kzfunds import clean, config, coverage, db, kz_calendar
from kzfunds.funds import FUNDS, Fund, CATEGORY_NOTES

PERIODS = {"1m": 1, "3m": 3, "6m": 6, "ytd": None, "1y": 12, "3y": 36}
KASE_STALE_DAYS = 30


@dataclass
class Context:
    nav: pd.DataFrame
    rates: pd.DataFrame  # index: price date, columns USD, EUR (rate set for the next day)
    nb: pd.DataFrame
    quotes: pd.DataFrame
    cov: pd.DataFrame
    divs: pd.DataFrame  # KASE payout notices


# Net assets from the managers' monthly reports ("на 01.MM.YYYY"), for funds whose own sites give
# no daily net assets. Only readings where assets - liabilities = net assets, and that agree with the
# National Bank where both exist. Source file per row in the CSV.
def _uk_reports() -> dict:
    path = Path(__file__).with_name("uk_reports.csv")
    if not path.exists():
        return {}
    df = pd.read_csv(path)
    return {fid: dict(zip(g["report_date"], g["net_assets_kzt"])) for fid, g in df.groupby("fund_id")}


UK_REPORTS = _uk_reports()
UK_ISSUES: dict[str, list[str]] = {}


def _ru_kzt(v: float) -> str:
    return f"{v:,.0f}".replace(",", " ") + " ₸"


def refresh_uk_reports(nb: pd.DataFrame) -> None:
    """The monthly net assets from managers' reports: the history checked by hand (uk_reports.csv) plus
    the months the report loader added (table uk_reports, see kzfunds/uk_reports.py). A loader figure that
    differs from the history, or a report that differs from the National Bank for the same date, is not
    resolved silently: it becomes a data issue on the fund's card."""
    global UK_REPORTS, UK_ISSUES
    merged, issues = _uk_reports(), {}
    auto = db.read("uk_reports")
    for r in (auto.itertuples() if not auto.empty else ()):
        months = merged.setdefault(r.fund_id, {})
        if r.report_date not in months:
            months[r.report_date] = float(r.net_assets_kzt)
        elif abs(months[r.report_date] - float(r.net_assets_kzt)) > 1:
            issues.setdefault(r.fund_id, []).append(
                f"отчёт УК на {date.fromisoformat(r.report_date):%d.%m.%Y}: загрузчик прочитал {_ru_kzt(r.net_assets_kzt)}, "
                f"в проверенной истории {_ru_kzt(months[r.report_date])}; на сайте — проверенная история")
    if not nb.empty:
        for fid, months in merged.items():
            n = nb[nb["fund_id"] == fid]
            for rd, v in zip(n["report_date"], n["net_assets_kzt"]):
                if rd in months and abs(months[rd] - float(v)) > max(1000.0, 0.001 * float(v)):
                    issues.setdefault(fid, []).append(
                        f"СЧА на {date.fromisoformat(rd):%d.%m.%Y}: в отчёте УК {_ru_kzt(months[rd])}, у Нацбанка "
                        f"{_ru_kzt(float(v))}; на сайте — данные Нацбанка")
    UK_REPORTS, UK_ISSUES = merged, issues


# Funds that publish daily net assets and monthly reports both (Freedom): the report's net assets must equal
# the daily figure of the report's day to the tenge - a difference becomes a data issue on the card.
DAILY_REPORT_TOL = 1.0
# BCC Invest prints its reports in thousands of tenge, and the total is the sum of lines rounded to thousands as
# well: against the daily figure it differs by up to 1 768 ₸ (Elite, 01.03.2025) with nothing wrong.
DAILY_REPORT_TOL_THOUSANDS = 5000.0


def check_reports_against_daily(ctx: "Context") -> None:
    """The managers' monthly reports of funds with daily net assets, against those daily figures (as published,
    before restore_nav): report "на 01.02" = the daily net assets of 31.01."""
    for fid, months in UK_REPORTS.items():
        s = ctx.nav[(ctx.nav["fund_id"] == fid) & ctx.nav["net_assets_kzt"].notna()]
        if s.empty:
            continue
        daily = dict(zip(s["date"], s["net_assets_kzt"].astype(float)))
        for rd, v in sorted(months.items()):
            day = date.fromisoformat(rd) - timedelta(days=1)
            if day not in daily:
                continue
            tol = DAILY_REPORT_TOL_THOUSANDS if float(v) % 1000 == 0 else DAILY_REPORT_TOL
            if abs(daily[day] - float(v)) > tol:
                UK_ISSUES.setdefault(fid, []).append(
                    f"отчёт УК на {date.fromisoformat(rd):%d.%m.%Y}: СЧА {_ru_kzt(float(v))}, в ежедневных данных УК "
                    f"на {day:%d.%m.%Y} — {_ru_kzt(daily[day])}")


def cpi_levels() -> list:
    """[month-end day, price level] from the statistics bureau's consumer price index (table cpi), for inflation
    over the returns' periods; the level of the December before the first year is 100."""
    from kzfunds.sources import cpi
    df = db.read("cpi")
    if df.empty:
        return []
    lv = cpi.index_levels(df)
    first = pd.Period(min(lv), "M") - 1
    out = [[first.end_time.date().isoformat(), 100.0]]
    out += [[pd.Period(m, "M").end_time.date().isoformat(), round(v, 4)] for m, v in sorted(lv.items())]
    return out


def cpi_published() -> dict:
    """Month-end day -> the bureau's own figures for that month, in percent: [to the previous month, to December,
    to the same month a year before] - shown as they are where a period matches one of them exactly."""
    df = db.read("cpi")
    if df.empty:
        return {}
    return {pd.Period(m, "M").end_time.date().isoformat(): [float(a), float(b), float(c)]
            for m, a, b, c in zip(df["month"], df["mom"], df["dec"], df["yoy"])}


def load() -> Context:
    nav = db.load_nav()
    r = db.read("rates")
    r["date"] = pd.to_datetime(r["date"])
    # The rate published for D+1 belongs to prices dated D.
    r = r.set_index("date").sort_index().shift(-1, freq="D")
    nb = db.read("nb_nav")
    q = db.read("quotes")
    if not q.empty:
        q = q.sort_values("fetched_at").groupby("kase").tail(1).set_index("kase")
    divs = db.read("dividends")
    return Context(nav, r, nb, q, coverage.build(), divs)


def rate_on(ctx: Context, currency: str, d: date) -> float | None:
    if currency == "KZT":
        return 1.0
    past = ctx.rates.loc[: pd.Timestamp(d), currency].dropna()
    return float(past.iloc[-1]) if not past.empty else None


def _start(end: date, months: int | None) -> date:
    if months is None:
        return date(end.year - 1, 12, 31)
    return (pd.Timestamp(end) - pd.DateOffset(months=months)).date()


def _at(s: pd.DataFrame, d: date) -> pd.Series | None:
    past = s[s["date"] <= d]
    return past.iloc[-1] if not past.empty else None


def growth(ctx: Context, f: Fund, p0: pd.Series, p1: pd.Series, divs=()) -> tuple[float, float | None]:
    """Bank of Russia formula: (P1 + sum of payouts) / P0 - 1, payouts taken as
    cash, not reinvested - what the unitholder actually got. Payouts with
    ex-date in (P0 date, P1 date]. In tenge each amount is converted at the
    rate of its own date."""
    d0, d1 = p0["date"], p1["date"]
    paid = [(date.fromisoformat(x["ex"]), x["amount"]) for x in divs]
    paid = [(d, a) for d, a in paid if d0 < d <= d1]
    c = (p1["unit_price"] + sum(a for _, a in paid)) / p0["unit_price"] - 1
    r0, r1 = rate_on(ctx, f.currency, d0), rate_on(ctx, f.currency, d1)
    if not (r0 and r1):
        return c, None
    cash = sum(a * (rate_on(ctx, f.currency, d) or r1) for d, a in paid)
    return c, (p1["unit_price"] * r1 + cash) / (p0["unit_price"] * r0) - 1


def growth_usd(ctx: Context, p0: pd.Series, p1: pd.Series, divs=()) -> float | None:
    """A tenge fund's growth in US dollars: the unit price and each payout converted
    at the NBRK rate of its own date (the same rule as tenge for currency funds)."""
    if "USD" not in getattr(ctx.rates, "columns", ()):
        return None
    d0, d1 = p0["date"], p1["date"]
    r0, r1 = rate_on(ctx, "USD", d0), rate_on(ctx, "USD", d1)
    if not (r0 and r1):
        return None
    paid = [(date.fromisoformat(x["ex"]), x["amount"]) for x in divs]
    cash = sum(a / (rate_on(ctx, "USD", d) or r1) for d, a in paid if d0 < d <= d1)
    return (p1["unit_price"] / r1 + cash) / (p0["unit_price"] / r0) - 1


# The price taken for a period's start may be at most this many days older than
# the start itself: covers the longest holiday breaks (New Year, Nauryz) of funds
# that publish on working days only, while a quarterly or half-yearly fund gets a
# dash for the periods shorter than its step instead of a months-old price.
MAX_START_GAP = 7


def returns(ctx: Context, f: Fund, s: pd.DataFrame, divs=()) -> dict:
    out = {}
    if s.empty:
        return out
    last = s.iloc[-1]
    end = last["date"]
    for key, months in PERIODS.items():
        start = _start(end, months)
        if s["date"].iloc[0] > start + timedelta(days=4):
            out[key] = None
            continue
        p0 = _at(s, start)
        if p0 is None or (start - p0["date"]).days > MAX_START_GAP:
            out[key] = None
            continue
        days = (end - p0["date"]).days or 1
        c, ck = growth(ctx, f, p0, last, divs)
        out[key] = {
            "c": c,
            "a": c / days * 365,  # ARDFM formula, % a year
            "ck": ck,
            "ak": ck / days * 365 if ck is not None else None,
            "from": p0["date"].isoformat(),
            "days": days,
        }
        if f.currency == "KZT":
            out[key]["cu"] = growth_usd(ctx, p0, last, divs)
    return out


def calendar_years(ctx: Context, f: Fund, s: pd.DataFrame, divs=()) -> list[dict]:
    if s.empty:
        return []
    out = []
    end_date = s["date"].iloc[-1]
    for year in range(end_date.year - 2, end_date.year + 1):
        a, b = date(year - 1, 12, 31), min(date(year, 12, 31), end_date)
        if s["date"].iloc[0] > a + timedelta(days=4):
            continue
        p0, p1 = _at(s, a), _at(s, b)
        if p0 is None or p1 is None or (a - p0["date"]).days > MAX_START_GAP or (b - p1["date"]).days > MAX_START_GAP:
            continue
        c, ck = growth(ctx, f, p0, p1, divs)
        out.append({"year": year, "partial": b < date(year, 12, 31), "c": c, "ck": ck,
                    **({"cu": growth_usd(ctx, p0, p1, divs)} if f.currency == "KZT" else {})})
    return out


def nav_kzt_series(ctx: Context, f: Fund, s: pd.DataFrame) -> pd.Series:
    """Net assets in tenge per date, from the manager's own figures."""
    if s.empty:
        return pd.Series(dtype=float)
    kzt = s["net_assets_kzt"].copy()
    missing = kzt.isna() & s["net_assets"].notna()
    if missing.any():
        kzt[missing] = [
            row["net_assets"] * (rate_on(ctx, f.currency, row["date"]) or float("nan"))
            for _, row in s[missing].iterrows()
        ]
    return pd.Series(kzt.values, index=s["date"].values).dropna()


def flows(ctx: Context, f: Fund, s: pd.DataFrame, nb: pd.DataFrame) -> dict:
    """Net inflow, in tenge: the change in net assets less what the price change explains.
    flow = NAV1 - NAV0 * P1/P0, in the fund's currency, then at the end date's rate."""
    out = {}
    own = s[s["net_assets"].notna()]
    if len(own) > 1:
        last = own.iloc[-1]
        for key, months in (("1m", 1), ("1y", 12)):
            p0 = _at(own, _start(last["date"], months))
            if p0 is None or own["date"].iloc[0] > _start(last["date"], months) + timedelta(days=4):
                continue
            flow = last["net_assets"] - p0["net_assets"] * last["unit_price"] / p0["unit_price"]
            rate = rate_on(ctx, f.currency, last["date"])
            out[key] = {"v": flow * rate if rate else None, "src": "УК", "from": p0["date"].isoformat(),
                        "to": last["date"].isoformat()}
        return out
    # No net assets on the manager's site: a month's flow from the National Bank's last two sheets.
    if len(nb) >= 2 and not s.empty:
        a, b = nb.iloc[-2], nb.iloc[-1]
        da, dbb = date.fromisoformat(a["report_date"]) - timedelta(days=1), date.fromisoformat(b["report_date"]) - timedelta(days=1)
        pa, pb = _at(s, da), _at(s, dbb)
        if pa is not None and pb is not None and s["date"].iloc[0] <= da:
            ra, rb = rate_on(ctx, f.currency, pa["date"]), rate_on(ctx, f.currency, pb["date"])
            growth = (pb["unit_price"] * rb) / (pa["unit_price"] * ra)
            out["1m"] = {"v": b["net_assets_kzt"] - a["net_assets_kzt"] * growth, "src": "НБ",
                         "from": da.isoformat(), "to": dbb.isoformat()}
    return out


def kase_quote(ctx: Context, f: Fund, last: pd.Series | None) -> dict | None:
    if not f.kase or ctx.quotes.empty or f.kase not in ctx.quotes.index:
        return None
    q = ctx.quotes.loc[f.kase]
    if pd.isna(q.get("price")) or last is None:
        return {"status": "нет сделок"}
    deal = pd.to_datetime(q["last_deal_at"]).date() if pd.notna(q.get("last_deal_at")) else None
    unit = last["unit_price"]
    if q["quote_currency"] != f.currency:
        unit *= rate_on(ctx, f.currency, last["date"]) or float("nan")
    prem = q["price"] / unit - 1
    age = (last["date"] - deal).days if deal else None
    stale = age is None or age > KASE_STALE_DAYS
    return {"price": float(q["price"]), "ccy": q["quote_currency"], "deal": deal.isoformat() if deal else None,
            "prem": None if stale else prem, "status": f"последняя сделка {deal:%d.%m.%Y}" if stale and deal else "ok"}


# Funds whose managers report returns "including dividends" but whose payouts are
# not announced anywhere we can read: their price-only return may be understated.
PAYOUTS_UNKNOWN: dict[str, str] = {}
# Payouts announced on the manager's own site without the amount per unit.
# ex: the register date; share: of the previous day's price where a source gives
# it, else None - then the price drop on the ex-date is taken as the payout.
MANUAL_PAYOUTS: dict[str, list] = {}
# Confirmed absence of payouts, shown as a note.
# Funds without payouts in the data, and why we are sure (rules, manager notices). Checked 27.11.2026.
# "none": the fund rules do not provide for payouts. "disc": the rules let the manager pay at its
# discretion and publish the decision, and since 10.2023 there were none: every KASE payout notice
# of the manager since then (fhji_/bcci_/hfin_dividends_*, scans OCR-read) belongs to another fund.
PAY_POLICY = {
    "centras_kazn": "none", "centras_euro": "none", "centras_global": "none",
    "std_prime": "none", "std_spif": "none", "forte_tabys": "none",
    "halyk_bal": "disc", "halyk_persp": "disc", "halyk_kzbonds": "disc",
    "alatau_harmoney": "disc", "alatau_dostar": "disc", "alatau_allem": "disc",
    "bcc_elite": "disc", "bcc_wardat": "disc", "bcc_kasx": "disc", "bcc_mbm": "disc", "bcc_euro": "disc",
}
# How the absence of payouts was checked - shown in the card's passport next to the conclusion.
# "none" funds: where the «not provided for» comes from. The rules: Centras («Дивидендная политика: не предусмотрена»,
# rules of 2025 and of 09.01.2026), Standard Prime («Фонд не выплачивает дивиденды»), S&Pif (the same, section 4 of the
# rules in force since 19.07.2025). The manager's site: Forte Tabys («Выплаты дивидендов: не предусмотрены»).
PAY_SOURCE = {
    "centras_kazn": "rules", "centras_euro": "rules", "centras_global": "rules", "std_prime": "rules",
    "std_spif": "rules", "forte_tabys": "site",
    # "disc" funds: every KASE payout notice of the manager since 10.2023 belongs to another fund
    **{fid: "проверено по уведомлениям УК на KASE" for fid in (
        "halyk_bal", "halyk_persp", "alatau_harmoney", "alatau_dostar", "alatau_allem",
        "bcc_elite", "bcc_wardat", "bcc_kasx", "bcc_mbm", "bcc_euro")},
    "halyk_kzbonds": "проверено по сайту УК и цене пая",  # not on KASE; no drops in the price that look like payouts
}
# Funds that paid and then stopped: what their rules say now, after the last payout in the passport. Checked
# 07.12.2026 against the rules and the managers' KASE notices.
# - BCC «Разумный баланс»: compulsory quarterly payouts replaced by payouts at the manager's decision from 05.06.2025.
# - Halyk «Облигации в $», Bolashaq: the rules (editions of 10.2026) - payouts «по решению Правления Управляющей
#   компании в зависимости от рыночной ситуации и результатов»; one payout, for 2023 (29.02.2024), none since; for 2024
#   none (Halyk Finance on KASE, 27.02.2025).
# - allGA: amendments No 1 of 25.12.2020 - payouts are «правом, а не обязанностью» of the manager, at its investment
#   committee's decision, at any date and for any period; amendments No 2-4 (2021-2022) leave it as it is, no later
#   edition on KASE or the manager's site. Paid quarterly for 2-3 Q 2023, 4 Q 2023, 1 Q 2024, then 2-4 Q 2024 at once
#   (31.01.2025); no KASE notice since.
PAY_NOW = {
    "bcc_rb": "с 05.06.2025 — по решению УК, выплат не было",
    "halyk_val": "выплаты по решению УК, после неё не было",
    "halyk_global": "выплаты по решению УК, после неё не было",
    "alatau_allga": "выплаты по решению УК, после неё не было",
}
# Notes on payouts that add something to the passport's line (the conclusion and its check are there).
PAYOUT_NOTES = {
    "halyk_val": "выплата за 2023 год учтена (29.02.2024); по итогам 2024 года дивиденды не выплачивались "
                 "(сообщение Halyk Finance на KASE 27.02.2025)",
    "alatau_allem": "падения пая 10.04.2024, 07.04.2025 и 07.04.2026 похожи на выплаты, но совпадают с падениями "
                    "harMONEY и doSTAR, у которых выплат нет, — это движения рынка",
    "bcc_elite": "последние выплаты фонда были в ноябре 2022 и мае 2023 года",
    "bcc_kasx": "на сайте УК: «Капитализация выплачиваемых дивидендов в состав активов фонда» — доход остаётся в фонде",
}
# Price jumps whose cause was found in the managers' reports.
# A jump with a cause found and checked is an event, not a data issue: shown as a
# note in the card and marked on the chart. (short label, full text)
JUMP_CAUSES = {
    ("alatau_dostar", "2024-06-21"): (
        "распродажа российских акций",
        "Пай упал на 24% за день: под выкуп паёв крупного пайщика УК продала российские акции "
        "(РусГидро, МТС, ФосАгро, Газпром, Сбербанк) с большим дисконтом — после санкций США против "
        "Мосбиржи 12.06.2024 рынок был неактивным. Число паёв в этот день не менялось; выкуп прошёл "
        "15.07.2024, паёв стало почти вдвое меньше (9 288 → 4 944). Источник: отчёт УК за июнь 2024 г.",
    ),
}
# Dated events found by research that the jump detector does not catch (moves
# under its threshold) or that stay a question: (short, text, issue).
FUND_EVENTS = {
    # KASE listings of BCC Invest's funds (KASE news) and Wardat's change of nominal (BCC Invest notice of 06.03.2026)
    ("bcc_kasx", "2026-04-09"): ("включение в список KASE", "Биржевой фонд включён в список KASE.", False),
    ("bcc_mbm", "2026-04-09"): ("включение в список KASE", "Биржевой фонд включён в список KASE.", False),
    ("bcc_euro", "2026-04-09"): ("включение в список KASE", "Фонд включён в список KASE; торги паями — с 01.10.2026.", False),
    ("bcc_wardat", "2025-03-27"): ("начало торгов на KASE", "Начались торги паями фонда на KASE.", False),
    ("bcc_wardat", "2026-04-06"): (
        "смена номинала",
        "Номинал пая изменён со 100 $ на 1 $ — новая редакция правил в силе с 06.04.2026 (уведомление BCC Invest от "
        "06.03.2026; торги на KASE приостанавливались с 01 по 08.04.2026). Цены пая до этой даты в истории разделены "
        "на 100.", False),
    # Changes of fund rules. Centras: the manager's own effective date. Freedom: date of the KASE notice
    # (the manager's site is not reachable from here), effective date still to be checked.
    ("forte_tabys", "2024-06-10"): (
        "внеочередной выкуп паёв",
        "Внеочередной выкуп паёв 10.06.2024 (сообщение ForteFinance от 07.06.2024). По отчётам УК СЧА на 31.05.2024 — "
        "356 741 $, на 30.06.2024 — 295 602 $ при росте пая за июнь на 0,71%: из фонда ушло около 64 тыс. $ (≈18% паёв). "
        "На цену пая не повлиял. По статистике Центрального депозитария за июнь 2024 года выкуплен 61 пай — те же ≈18% "
        "паёв.", False),
    ("ffin_fixed", "2025-08-25"): (
        "изменены правила фонда",
        "Номинал пая переведён из тенге в доллары (1 000 000 ₸ → 5 000 $), сменился банк-кастодиан (АО «Bereke Bank»). "
        "Изменения согласованы регулятором 16.06.2025; дата — сообщение KASE от 25.08.2025. На цену пая не повлияло.", False),
    ("ffin_goodwill", "2025-08-25"): (
        "сменился кастодиан",
        "Банк-кастодиан фонда сменился на АО «Bereke Bank». Изменения правил согласованы регулятором 16.06.2025; "
        "дата — сообщение KASE от 25.08.2025.", False),
    ("centras_euro", "2026-01-09"): (
        "изменены правила фонда",
        "Валюта номинала пая сменилась с тенге на доллары (500 000 ₸ → 1 000 $). Новая редакция правил в силе с 09.01.2026 "
        "(уведомление Сентрас Секьюритиз от 08.12.2025; согласовано регулятором 05.12.2025). Торги паями на KASE "
        "приостанавливались с 08 по 12.01.2026. На цену пая не повлияло.", False),
    ("centras_global", "2026-01-09"): (
        "изменены правила фонда",
        "Валюта номинала пая сменилась с тенге на доллары (200 000 ₸ → 400 $). Новая редакция правил в силе с 09.01.2026 "
        "(уведомление Сентрас Секьюритиз от 08.12.2025; согласовано регулятором 05.12.2025). Торги паями на KASE "
        "приостанавливались с 08 по 12.01.2026. На цену пая не повлияло.", False),
    # Rule changes whose notices did not say what changed: content taken from comparing the editions
    # before and after (rules files on the managers' sites and KASE).
    ("centras_kazn", "2025-07-12"): (
        "изменены правила фонда",
        "Комиссия за управление выросла с 0,5% до 0,8% СЧА в год; комиссия за успех (25% дохода сверх 8% годовых) "
        "отменена; сняты минимумы докупки (50 000 ₸) и размера фонда. Условия выкупа не изменились. Правила в силе "
        "с 12.07.2025 (уведомление Сентрас Секьюритиз от 11.06.2025); содержание — по сравнению редакций 2023 и 2025 гг.",
        False),
    ("centras_euro", "2025-07-12"): (
        "изменены правила фонда",
        "Комиссия за управление выросла с 0,5% до 0,8% СЧА в год; комиссия за успех (25% дохода сверх 5% годовых "
        "с поправкой на курс доллара) отменена; сняты минимумы докупки (50 000 ₸) и размера фонда. Условия выкупа "
        "не изменились. Правила в силе с 12.07.2025 (уведомление Сентрас Секьюритиз от 11.06.2025); содержание — "
        "по сравнению редакций 2023 и 2025 гг.", False),
    ("std_euro", "2024-12-25"): (
        "изменены правила фонда",
        "Комиссия за управление (1% в год от среднегодовой СЧА) начисляется теперь только пока доходность пая с последней "
        "выплаты дивидендов выше 4% годовых (раньше — всегда). Докупка — от 100 $ вместо 1 000 $; реинвестирование "
        "дивидендов — по письменному заявлению. Порог комиссии за успех (5%) и дивиденды (1,25% СЧА в квартал) прежние. "
        "Правила от 25.12.2024; содержание — по сравнению с редакцией от 22.12.2023.", False),
    ("bcc_rb", "2025-06-05"): (
        "изменены правила фонда",
        "Главное изменение правил: обязательные ежеквартальные выплаты дивидендов (реестр на 28 февраля, 31 мая, "
        "31 августа и 30 ноября) заменены выплатами по решению УК. Последняя выплата — по реестру на 31.05.2025; после неё "
        "уведомлений о выплатах на KASE нет и квартальных падений пая нет — доход остаётся в фонде и отражается в цене "
        "пая. Правила в силе с 05.06.2025 (новость BCC Invest от 05.05.2025).", False),
    ("alatau_allem", "2024-02-12"): (
        "изменены правила фонда",
        "Правила изложены по новому шаблону регулятора. Изменились требования к биржевым фондам: вместо рейтинга S&P "
        "для паёв фондов — ETF, ETC и ETN с рейтингом Morningstar не ниже 3 звёзд, а также ETF, повторяющие основные "
        "фондовые индексы (до 100% активов). Комиссии (0,1–0,8% и 15% за успех), даты выкупа и скидка при выкупе "
        "не изменились. Регистрация изменений регулятором 12.02.2024.", False),
    ("ffin_goodwill", "2025-02-04"): (
        "переоценка облигаций, купленных в долг",
        "Пай −3,3% за день: переоценка гособлигаций; ценных бумаг у фонда тогда было в 2,2 раза больше СЧА "
        "(займы РЕПО, см. пояснение «заёмные средства»), поэтому движение их цен отражалось на паю в 2,2 раза сильнее. "
        "Структура портфеля в феврале не менялась (данные Нацбанка).", False),
    ("ffin_goodwill", "2025-03-12"): (
        "погашение займов РЕПО после повышения ставки",
        "Пай −5,8% за день — на следующий день после повышения базовой ставки НБРК с 15,25% до 16,5% "
        "(с 11.03.2025). В марте 2025 фонд погасил займы РЕПО (1 039 млн ₸ на 28.02.2025, 0 на 31.03.2025 — "
        "отчёты УК; см. пояснение «заёмные средства»). Другие тенговые облигационные фонды в этот день почти не изменились.", False),
    ("alatau_allem", "2024-09-16"): (
        "«прочие доходы» +8,1%",
        "Пай +8,1% за день без притока денег. По данным Нацбанка за сентябрь 2024 статья «прочие активы / "
        "дебиторская задолженность» выросла на 489 млн ₸ (≈1 млн $); в отчётности УК за 2024 год — "
        "«прочие доходы» 437,6 млн ₸. Состав этих активов УК не раскрывает.", True),
    ("alatau_allem", "2025-01-29"): (
        "«прочие доходы» +2,4%",
        "Пай +2,4% за день. «Прочие активы» за январь 2025 +144 млн ₸ (Нацбанк); в отчётности УК "
        "за 2025 год — «прочие доходы» 154,0 млн ₸.", True),
}
# Standing notes on how a fund worked, from research.
FUND_NOTES = {
    "udc_progress": "С марта 2024 года число паёв не меняется — 20 паёв (СЧА из отчётов УК ÷ цена пая): никто не "
                    "покупал и не выкупал паи. Изменения СЧА — это доход фонда, курс доллара и выплаты дивидендов.",
}

# Alatau City Invest's extraordinary redemptions (rules ch. 5, p. 54): the manager announces each in the news on
# its site - kzfunds/alatau_notices.csv (read 30.11.2026) and table alatau_notices for new ones, see
# sources/alatau_news.py. A fall in units on the announced day, or within REDEMPTION_NOTICE_DAYS after it, is an
# extraordinary redemption. Three were not announced in the news; the manager's monthly reports explain them.
EXTRA_FROM_REPORTS = {
    ("alatau_allem", "2024-01-29"): "отчёт УК за январь 2024: снижение активов «на фоне выхода пайщиков фонда»",
    ("alatau_dostar", "2024-02-02"): "отчёт УК за февраль 2024: снижение СЧА «обусловлено процессом обратного выкупа паев»",
    ("alatau_dostar", "2024-02-22"): "отчёт УК за февраль 2024: снижение СЧА «обусловлено процессом обратного выкупа паев»",
}
REDEMPTION_NOTICE_DAYS = 3


def redemption_notices(fund_id: str) -> dict[date, str]:
    """Day of an announced extraordinary redemption -> its source, for the fund."""
    out = {date.fromisoformat(d): src for (fid, d), src in EXTRA_FROM_REPORTS.items() if fid == fund_id}
    frames = []
    path = Path(__file__).with_name("alatau_notices.csv")
    if path.exists():
        frames.append(pd.read_csv(path))
    auto = db.read("alatau_notices")
    if not auto.empty:
        frames.append(auto)
    for df in frames:
        for r in df[df["fund_id"] == fund_id].itertuples():
            out.setdefault(date.fromisoformat(r.redeem_date),
                           f"Alatau City Invest, сообщение от {date.fromisoformat(r.notice_date):%d.%m.%Y}")
    return out


# Funds without daily net assets whose number of units is known not to change over a range of month ends
# (monthly net assets from the managers' reports / unit price / NBRK rate, checked 26.11.2026): UDC Progress gives
# 19.999 units at every month end from 29.02.2024 to 30.09.2026 (the 0.005% is the report rounding to thousands of
# tenge); January 2025 has no readable report.
UNITS_CONST = {"udc_progress": {"n": 20, "from": "2024-02-29", "to": "2026-09-30"}}


# Funds whose monthly unit count (net assets ÷ unit price ÷ rate) was checked against the Central Securities
# Depository's statistics of "размещение и выкуп паев" operations by month (files downloaded by hand on 26.11.2026):
# every month with a change in our count has an operation there and the other way round.
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
              "ноября", "декабря"]
UNITS_CHECKED_CSD = {"centras_kazn", "centras_euro", "centras_global"}
# Regular redemption window of interval funds by the rules: 15th to 25th of January, April, July, October.
WINDOW_MONTHS = {"centras_euro": (1, 4, 7, 10), "centras_global": (1, 4, 7, 10)}


def monthly_units(ctx: "Context", f: Fund, nav_months: list, s: pd.DataFrame) -> list:
    """[month, units, price] at each month end: net assets in tenge ÷ (unit price × rate). For funds whose manager
    gives no daily net assets; units here are exact to ~0.01 (the reports give net assets to the tiyn)."""
    if s.empty or not nav_months:
        return []
    px = s.set_index("date")["unit_price"].dropna()
    out = []
    for m, v in nav_months:
        end = pd.Period(m, "M").end_time.date()
        p = px[px.index <= end]
        if p.empty or (end - p.index[-1]).days > 4:
            continue
        r = rate_on(ctx, f.currency, p.index[-1])
        if r:
            out.append([m, round(v / (float(p.iloc[-1]) * r), 4), float(p.iloc[-1])])
    return out


def _num_ru(x: float, nd: int = 0) -> str:
    """12 345,67 — space for thousands, comma for decimals; trailing ,00 dropped."""
    t = f"{x:,.{nd}f}".replace(",", " ").replace(".", ",")
    return t[:-3] if t.endswith(",00") else t


# Redemption windows from the funds' rules (checked 26.11.2026 on the managers' fund pages and rules files):
# (valid from, valid to, months, day, days after the day within which units are written off, source).
# A fall in units over a window (units before the day vs. after the lag) is the redemption in that window;
# a fall outside every window that is above the fund's noise and not reversed within 3 days is "outside".
_Q = (1, 4, 7, 10)
_D0, _D1 = date(2000, 1, 1), date(2100, 1, 1)
WINDOW_RULES = {
    "halyk_val": [(_D0, date(2025, 11, 20), _Q, 15, 4), (date(2025, 11, 21), _D1, _Q, 25, 4)],
    "halyk_persp": [(_D0, date(2025, 11, 23), _Q, 15, 4), (date(2025, 11, 24), _D1, _Q, 25, 4)],
    "halyk_bal": [(_D0, date(2026, 9, 20), _Q, 15, 4), (date(2026, 9, 21), _D1, _Q, 25, 4)],
    "halyk_global": [(_D0, date(2025, 11, 23), (2, 8), 15, 4), (date(2025, 11, 24), _D1, (1, 7), 25, 4)],
    "halyk_kzbonds": [(_D0, _D1, tuple(range(1, 13)), 25, 4)],
    "bcc_val": [(_D0, _D1, _Q, 25, 8)],
    "bcc_rb": [(_D0, _D1, (3, 6, 9, 12), 15, 5)],
    "std_euro": [(_D0, _D1, _Q, 20, 11)],
    # S&Pif: rules in force since 19.07.2025, п. 6.2 (notice of ИК Standard of 19.06.2025)
    "std_spif": [(date(2025, 7, 19), _D1, (2, 5, 8, 11), 20, 6)],
    "ffin_fixed": [(_D0, _D1, _Q, 15, 4)],
    "ffin_goodwill": [(_D0, _D1, _Q, 15, 4)],
    # rules: 25th (or the next working day) "or at the manager's discretion"
    "forte_tabys": [(_D0, _D1, _Q, 20, 12)],
    # Alatau City Invest: 15 Jan/Apr/Jul/Oct (rules ch. 5); extraordinary redemptions besides, see redemption_notices
    "alatau_harmoney": [(_D0, _D1, _Q, 15, 4)],
    "alatau_allem": [(_D0, _D1, _Q, 15, 4)],
    "alatau_allga": [(_D0, _D1, _Q, 15, 4)],
    "alatau_dostar": [(_D0, _D1, _Q, 15, 4)],
}
# Day-to-day noise of the unit count (net assets ÷ price): BCC «Разумный баланс» publishes the price to two decimals
# (±0.13% in units), BCC «Валютный» sometimes gives net assets and price for neighbouring days.
UNITS_NOISE = {"bcc_rb": 0.004, "bcc_val": 0.0015}
# Redemption days already told as a dated fund event (not repeated as a dot).
REDEMPTION_EVENT_DAYS = {("forte_tabys", "2024-06-10")}
# The price a redemption is paid at, by the funds' rules (checked 07.12.2026, the editions now in force): the unit value
# at the end of the working day before the redemption day - Halyk Finance (all five), Alatau City Invest (allEM,
# harMONEY, allGA; doSTAR's rules of 2019 are not published, its amendments of 2020-2022 do not touch redemption),
# Сентрас (both), Standard-Еврооблигации, S&Pif (п. 6.8 of the rules in force since 19.07.2025), TABYS, GoodWill KZT,
# BCC «Разумный баланс». BCC «Валютный»: the value formed
# on the register's date, the day before the redemption day (the rules in Kazakh: «тізілім тіркелген күні қалыптасқан
# пайдың бағасы»; the fund has a price for every calendar day), money paid within 5 working days.
REDEEM_PRICE_CALENDAR_DAY = {"bcc_val"}
# The discount the manager may take off that price (the money "ушло из фонда" is before it): (text for the card)
REDEEM_DISCOUNT = {
    **{fid: "правила разрешают УК скидку до 1% цены, только для паёв, которыми владели меньше 6 месяцев" for fid in (
        "halyk_val", "halyk_bal", "halyk_persp", "halyk_global", "halyk_kzbonds")},
    **{fid: "правила разрешают УК скидку от 0,1% до 3% цены"
       for fid in ("alatau_allem", "alatau_harmoney", "alatau_allga", "alatau_dostar")},
    "forte_tabys": "правила разрешают УК скидку до 1% цены",
    "ffin_goodwill": "правила разрешают УК скидку до 3% цены",
    "centras_euro": "размер скидки УК устанавливает внутренним документом",
    "centras_global": "размер скидки УК устанавливает внутренним документом",
    "std_spif": "правила разрешают УК скидку до 0,5% цены, только для паёв, которыми владели не больше 12 месяцев",
    **{fid: "размер скидки определяет УК" for fid in ("std_euro", "bcc_val", "bcc_rb")},
}


def _csd() -> pd.DataFrame:
    path = Path(__file__).with_name("csd_operations.csv")
    return pd.read_csv(path, comment="#") if path.exists() else pd.DataFrame(columns=["isin", "month", "operations", "units"])


def _csd_months() -> dict:
    """ISIN -> (months with placement/redemption operations at the Central Depository, last month in the file)."""
    df = _csd()
    return {isin: (set(g.loc[g["operations"] > 0, "month"]), g["month"].max()) for isin, g in df.groupby("isin")}


CSD_MONTHS = _csd_months()
# ISIN -> month -> units placed and redeemed that month (the depository's statistics give whole numbers)
CSD_UNITS = {isin: dict(zip(g["month"], g["units"])) for isin, g in _csd().groupby("isin")}


def _csd_check(f: Fund, recs: list[dict]) -> list[dict]:
    """Drop falls in months with no placement/redemption at the Central Depository (a glitch in the manager's data);
    note the confirmation on the others. Months after the last one in the file are kept as they are."""
    if f.isin not in CSD_MONTHS:
        return recs
    months, last = CSD_MONTHS[f.isin]
    out = []
    for r in recs:
        m = r["d"][:7]
        if m <= last and m not in months:
            continue
        if m in months:
            r = r | {"src": r["src"] + "; месяц подтверждён статистикой ЦД"}
        out.append(r)
    return out


def report_rows(fund_id: str) -> pd.DataFrame:
    """The managers' report rows (uk_reports.report_row): kzfunds/uk_report_rows.csv, read 07.12.2026, and the
    table the report loader adds to; the file wins for a month both hold."""
    parts = []
    path = Path(__file__).with_name("uk_report_rows.csv")
    if path.exists():
        parts.append(pd.read_csv(path, comment="#"))
    auto = db.read("uk_report_rows")
    if not auto.empty:
        parts.append(auto)
    if not parts:
        return pd.DataFrame()
    df = pd.concat(parts, ignore_index=True)
    df = df[df["fund_id"] == fund_id].astype({"report_date": str})
    return df.drop_duplicates("report_date").sort_values("report_date").reset_index(drop=True)


REPORT_PRICE_TOL = 0.006   # the value is printed to the tiyn
REPORT_YIELD_TOL = 0.015   # percentage points; printed to hundredths
# Beyond these a disagreement is a data issue; below, it is listed in the note (Freedom's yield a few hundredths of a
# point off ours in 12.2024-03.2025 with the same month-end values: the base a year before differs - 29.02 against
# 28.02, or the day the manager's value of 30.11.2023 is from)
REPORT_PRICE_ISSUE = 5e-4  # relative
REPORT_YIELD_ISSUE = 0.3   # percentage points


def report_rows_check(ctx: "Context", f: Fund, s: pd.DataFrame) -> list[dict]:
    """The unit's value at the month end, the yield over 12 months and the units in circulation as the manager's
    monthly report prints them, against our daily data. Freedom Finance: the value in tenge (a dollar fund's at the
    NBRK rate); the yield «в % годовых за последние двенадцать месяцев» = (value at the month end / value at the same
    month's end a year before - 1) x 365 / days between them, payouts not counted - so a year with 29.02.2024 in it
    gives 365/366 of the change (GoodWill 30.11.2024: 15,45% x 365/366 = 15,41%, as printed). A report that
    disagrees is explained when it can be: its value does not equal its own net assets / units (the printed value is
    wrong), the value of the day before, a row repeated from the month before. Returns an information note with the
    result, and a data issue for any disagreement left unexplained."""
    rr = report_rows(f.id)
    if rr.empty or s is None or s.empty:
        return []
    px = s.set_index("date")["unit_price"].sort_index()
    nav = s.set_index("date")["net_assets"].sort_index()
    rep_nav = db.read("uk_reports")
    rep_nav = ({} if rep_nav.empty else
               {str(d)[:10]: float(v) for fid, d, v in zip(rep_nav["fund_id"], rep_nav["report_date"],
                                                         rep_nav["net_assets_kzt"]) if fid == f.id})

    def kzt(d):
        x = px[px.index <= d]
        if x.empty:
            return None, None
        rate = rate_on(ctx, f.currency, x.index[-1]) if f.currency != "KZT" else 1.0
        return x.index[-1], float(x.iloc[-1]) * rate if rate else None

    good, explained, minor, unexplained, prev = 0, [], [], [], None
    for r in rr.itertuples():
        rd = date.fromisoformat(r.report_date)
        me = rd - timedelta(days=1)
        day, ours = kzt(me)
        if ours is None:
            prev = r
            continue
        why = []
        if abs(ours - r.price_end) > REPORT_PRICE_TOL:
            _, before = kzt(day - timedelta(days=1))
            own = rep_nav.get(r.report_date, 0) / r.units if r.units else 0
            if own and abs(own - ours) <= REPORT_PRICE_TOL and abs(own - r.price_end) > REPORT_PRICE_TOL:
                explained.append(f"на {me:%d.%m.%Y} в отчёте цена {_ru(r.price_end, 2)}, а его же СЧА ÷ паи = "
                                 f"{_ru(own, 2)}, как у нас")
            elif prev is not None and (prev.price_end, prev.yield_pct) == (r.price_end, r.yield_pct):
                explained.append(f"отчёт на {rd:%d.%m.%Y} повторяет предыдущий месяц")
            elif before is not None and abs(before - r.price_end) <= REPORT_PRICE_TOL:
                explained.append(f"на {me:%d.%m.%Y} в отчёте цена предыдущего дня ({_ru(r.price_end, 2)} вместо "
                                 f"{_ru(ours, 2)})")
            else:
                t = f"на {me:%d.%m.%Y} цена пая {_ru(r.price_end, 2)}, у нас {_ru(ours, 2)}"
                (unexplained if abs(r.price_end / ours - 1) > REPORT_PRICE_ISSUE else minor).append(t)
            prev = r
            continue
        back = (pd.Timestamp(me.year - 1, me.month, 1) + pd.offsets.MonthEnd(0)).date()  # that month's end a year before
        d0, p0 = kzt(back)
        if p0 and d0 is not None and (back - d0).days <= 3:
            days = (me - back).days
            y = (ours / p0 - 1) * 100 * 365 / days
            if abs(y - r.yield_pct) > REPORT_YIELD_TOL:
                base_rep = rr[rr["report_date"] == (back + timedelta(days=1)).isoformat()]
                y_own = ((ours / float(base_rep["price_end"].iloc[0]) - 1) * 100 * 365 / days
                         if len(base_rep) else None)
                if y_own is not None and abs(y_own - r.yield_pct) <= REPORT_YIELD_TOL:
                    explained.append(f"на {me:%d.%m.%Y} доходность УК {_ru(r.yield_pct, 2)}% посчитана от цены из её "
                                     f"отчёта на {back:%d.%m.%Y} ({_ru(float(base_rep['price_end'].iloc[0]), 2)}), у нас "
                                     f"{_ru(y, 2)}%")
                else:
                    t = (f"на {me:%d.%m.%Y} доходность за 12 месяцев {_ru(r.yield_pct, 2)}% против нашей {_ru(y, 2)}%"
                         + ("" if len(base_rep) else f" (отчёт УК на {back + timedelta(days=1):%d.%m.%Y} не "
                                                     f"опубликован, её базу проверить нечем)"))
                    if abs(y - r.yield_pct) > REPORT_YIELD_ISSUE:
                        why.append(t.split(" ", 2)[2])
                    else:
                        minor.append(t)
        n = nav[nav.index <= me]
        if not n.empty and n.index[-1] == day and pd.notna(n.iloc[-1]):
            units = float(n.iloc[-1]) / float(px[day])
            if abs(units / r.units - 1) > 1e-4:
                why.append(f"паёв {_ru(r.units, 2)}, у нас {_ru(units, 2)}")
        if why:
            unexplained.append(f"отчёт на {rd:%d.%m.%Y}: " + ", ".join(why))
        elif not any(x.startswith(f"на {me:%d.%m.%Y}") for x in minor + explained):
            good += 1
        prev = r
    first, last = rr["report_date"].iloc[0], rr["report_date"].iloc[-1]
    n = len(rr)
    word = "отчёт" if n % 10 == 1 and n % 100 != 11 else "отчёта" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "отчётов"
    span = f"{n} {word} на {date.fromisoformat(first):%m.%Y}–{date.fromisoformat(last):%m.%Y}"
    t = (f"сверено с ежемесячными отчётами УК ({span}): цена пая на конец месяца, доходность за 12 месяцев и число "
         f"паёв совпадают с нашими данными в {good} из них")
    if explained:
        t += "; расхождения — ошибки отчётов: " + "; ".join(explained)
    if minor:
        t += "; не объяснено: " + "; ".join(minor)
    out = [{"k": "ukcheck", "t": t}]
    out += [{"k": "ukrow", "t": u} for u in unexplained]
    return out


def csd_units_check(f: Fund, redeem: list[dict]) -> list[dict]:
    """The units we count as redeemed in a month against the Central Depository's units placed and redeemed that
    month (CSD_UNITS; before a change of nominal in the old units, see RENOMINAL). The depository adds placements
    to redemptions, so its count may be larger (Halyk «Облигации в $» 07.2025: 969 335 redeemed and about 20 000
    placed, 990 000 at the depository); ours larger than its count is an error of ours. Within the tolerance (the
    depository's whole units, the 2-decimal prices of BCC «Разумный баланс») the row is marked as confirmed.
    Returns the data issues for the card."""
    csd = CSD_UNITS.get(f.isin)
    if not csd:
        return []
    last = CSD_MONTHS[f.isin][1]
    ren = RENOMINAL.get(f.id)
    by: dict[str, list[dict]] = {}
    for r in redeem:
        by.setdefault(r["d"][:7], []).append(r)
    out = []
    for m, rs in sorted(by.items()):
        if m > last or m not in csd or (ren and m == ren[0][:7]):
            continue
        k = ren[1] if ren and m < ren[0][:7] else 1
        theirs, ours = float(csd[m]) * k, sum(r["units"] for r in rs)
        tol = max(k, 0.01 * theirs)
        if ours > theirs + tol:
            out.append({"k": "csd", "t": f"выкупы {m[5:]}.{m[:4]}: у нас {_num_ru(ours, 2)} паёв, а по статистике "
                                         f"Центрального депозитария за месяц всего {_num_ru(theirs)} паёв размещено "
                                         f"и выкуплено"})
        elif abs(ours - theirs) <= tol:
            for r in rs:
                if "статистикой ЦД" in r["src"] and "число паёв" not in r["src"]:
                    r["src"] = r["src"].replace("месяц подтверждён статистикой ЦД", "число паёв подтверждено статистикой ЦД")
    return out


def window_redemptions(f: Fund, s: pd.DataFrame) -> list[dict]:
    """Redemptions of a fund with daily net assets, by the rules' windows; suspect days left out."""
    rules = WINDOW_RULES.get(f.id)
    if not rules or s.empty:
        return []
    d = s.dropna(subset=["net_assets", "unit_price"]).copy()
    bad = set(nav_suspect_days(d)) | set(glitch_days(f.id))
    d = d[~d["date"].astype(str).isin(bad)].set_index("date")
    if len(d) < 30:
        return []
    d["u"] = d["net_assets"] / d["unit_price"]
    d["du"] = d["u"].diff()
    # The money paid: the funds' rules redeem at the unit value at the end of the working day before the redemption
    # day (Kazakhstan's calendar, kz_calendar), BCC «Валютный» at the value of the calendar day before (see
    # REDEEM_PRICE_CALENDAR_DAY), less the manager's discount (REDEEM_DISCOUNT, the one applied is not published).
    def paid(x, units):
        day = x - timedelta(days=1) if f.id in REDEEM_PRICE_CALENDAR_DAY else kz_calendar.prev_working_day(x)
        before = d.loc[d.index <= day, "unit_price"]
        return round(units * float(before.iloc[-1] if len(before) else d.loc[x, "unit_price"]))
    thr = max(0.0005, UNITS_NOISE.get(f.id, 0))
    ccy = "₸" if f.currency == "KZT" else "$" if f.currency == "USD" else f.currency
    out, covered = [], set()
    first, last = d.index[0], d.index[-1]
    extra = {}  # day of the fall -> source of the announcement
    for day, src in redemption_notices(f.id).items():
        # every fall in the days after the announced one that did not come back within two days: a redemption
        # can run over several days
        falls = d[(d.index >= day) & (d.index <= day + timedelta(days=REDEMPTION_NOTICE_DAYS)) & (d["du"] < 0)]
        for x, r in falls.iterrows():
            if -r["du"] / (r["u"] - r["du"]) > thr and d.loc[d.index > x, "du"].iloc[:2].sum() < 0.7 * -r["du"]:
                extra[x] = src
    for x, src in extra.items():
        r = d.loc[x]
        u0 = r["u"] - r["du"]
        out.append({"d": str(x), "kind": "extra", "units": round(float(-r["du"]), 2), "units_before": round(float(u0), 2),
                    "share": float(-r["du"] / u0), "flow": paid(x, float(-r["du"])), "ccy": ccy,
                    "src": src})
    for a, b, months, day, lag in rules:
        for y in range(first.year, last.year + 1):
            for m in months:
                w0 = date(y, m, day)
                if not (a <= w0 <= b) or w0 > last:
                    continue
                pre = d[d.index < w0]
                post = d[(d.index >= w0) & (d.index <= w0 + timedelta(days=lag))]
                for x in post.index:
                    covered.add(x)
                if post.empty:
                    continue
                if pre.empty:  # the data start inside the window: from the first day
                    pre, post = post.iloc[:1], post.iloc[1:]
                    if post.empty:
                        continue
                u0, u1 = pre["u"].iloc[-1], post["u"].iloc[-1]
                announced = post.index.isin(list(extra))  # an extraordinary redemption inside the window's days
                u1 += -post.loc[announced, "du"].sum()
                net = u0 - u1
                # Each day of the window on which units fell and did not come back within two days is a redemption
                # of its own (a window's redemptions can run over several days), its money at that day's unit price.
                days = []
                for x, r in post[(post["du"] < 0) & ~announced].iterrows():
                    back = d.loc[d.index > x, "du"].iloc[:2].sum()
                    if back < 0.7 * -r["du"]:
                        days.append((x, float(-r["du"]), float(r["u"] - r["du"]), float(r["unit_price"])))
                if max(net, sum(x[1] for x in days)) / u0 <= thr:
                    continue
                kept = [list(x) for x in days if x[1] / x[2] > thr]
                if not kept:  # falls each within the noise, together above it: the net fall, on the largest one's day
                    x = post["du"].idxmin()
                    kept = [[x, float(net), float(u0), float(d.loc[x, "unit_price"])]]
                else:  # smaller falls of the same window (each within the noise) join its largest day
                    small = sum(x[1] for x in days if x[1] / x[2] <= thr)
                    max(kept, key=lambda x: x[1])[1] += small
                for x, du, before, _ in kept:
                    if (f.id, str(x)) in REDEMPTION_EVENT_DAYS:
                        continue
                    out.append({"d": str(x), "kind": "window", "units": round(du, 2), "units_before": round(before, 2),
                                "share": du / before, "flow": paid(x, du), "ccy": ccy, "src": "ежедневные данные УК"})
    imprecise_to = NAV_IMPRECISE.get(f.id, ("",))[0]
    for x, r in d[d["du"] / d["u"].shift(1) < -thr].iterrows():
        if x in covered or x in extra or (f.id, str(x)) in REDEMPTION_EVENT_DAYS or str(x) < imprecise_to:
            continue
        after = d.loc[d.index > x, "du"].iloc[:3].sum()
        if abs(r["du"] + after) < 0.3 * abs(r["du"]):
            continue  # came back within three days: a data glitch, not a redemption
        u0 = r["u"] - r["du"]
        out.append({"d": str(x), "kind": "outside", "units": round(float(-r["du"]), 2), "units_before": round(float(u0), 2),
                    "share": float(-r["du"] / u0), "flow": paid(x, float(-r["du"])), "ccy": ccy,
                    "src": "ежедневные данные УК"})
    return _csd_check(f, sorted(out, key=lambda r: r["d"]))


# A broken row in the source counts on the site only this recent.
BROKEN_RECENT_DAYS = 30
# Thresholds of the National Bank structure checks.
OTHER_ASSETS_MAX = 5.0   # % of assets in "other assets / receivables"
LEVERAGE_MAX = 1.2       # total assets / net assets

# Unit values at the month ends from the managers' monthly reports, for funds whose site gives only
# today's price (BCC Invest): net assets / units in circulation, taken only where that equals the value
# the report prints (see uk_reports.units_row). kzfunds/uk_units.csv holds the history checked by hand,
# table uk_units the months the report loader adds. A report "на 01.MM" gives the value at the month's
# last day. Used for returns only, as points between which there is no daily price - the period rules are
# the same as for daily prices (a start no more than MAX_START_GAP days after a price); the chart draws
# the daily series alone.
# The audited financial statements of BCC Invest give other year-end values for BCC Elite (1 142,96 on
# 31.12.2023 and 1 566,05 on 31.12.2025, the fund's own reports 1 151,25 and 1 560,10): the site, as for
# every fund, uses the values the manager publishes; the audited ones are shown on the card.
AUDIT_PRICES = {
    "bcc_elite": ("аудированной финансовой отчётности АО «BCC Invest» за 2024 и 2025 годы",
                  {"2023-12-31": (1142.96, 1151.25), "2025-12-31": (1566.05, 1560.10)}),
}
# A change of the unit's nominal: (date in force, new units per old unit). Values before the date are
# divided by it, so that a return across the date compares like with like.
UNIT_SPLITS = {"bcc_wardat": ("2026-04-06", 100)}  # nominal 100 $ -> 1 $ (BCC Invest notice of 06.03.2026)


def report_prices(fund_id: str) -> dict[str, float]:
    """Report date ("на 01.MM.YYYY") -> unit value in tenge, as the report gives it (before any split)."""
    out = {}
    path = Path(__file__).with_name("uk_units.csv")
    if path.exists():
        df = pd.read_csv(path)
        df = df[df["fund_id"] == fund_id]
        out.update(zip(df["report_date"], df["price_kzt"].astype(float)))
    auto = db.read("uk_units")
    if not auto.empty:
        a = auto[auto["fund_id"] == fund_id]
        for rd, v in zip(a["report_date"], a["price_kzt"]):
            out.setdefault(rd, float(v))  # the checked history wins
    return out


def with_ref_prices(ctx: Context, f: Fund, s: pd.DataFrame) -> pd.DataFrame:
    """The daily prices plus the month-end values from the manager's reports, in the fund's currency
    (tenge value / the NBRK rate of that day, as the daily prices of currency funds are converted)."""
    pts = report_prices(f.id)
    if not pts:
        return s
    split = UNIT_SPLITS.get(f.id)
    have = set(s["date"])
    extra = []
    for rd, kzt in sorted(pts.items()):
        d = date.fromisoformat(rd) - timedelta(days=1)
        if d in have:
            continue
        if split and d < date.fromisoformat(split[0]):
            kzt /= split[1]
        rate = rate_on(ctx, f.currency, d)
        if rate:
            extra.append({"date": d, "unit_price": kzt / rate, "net_assets": None, "net_assets_kzt": None})
    if not extra:
        return s
    return pd.concat([pd.DataFrame(extra), s], ignore_index=True).sort_values("date").reset_index(drop=True)


# Funds whose manager publishes the daily history on a chart page (not the fund's page the collector reads):
# the history comes from there - checked against the monthly reports (net assets to 0,02%) - and the collector
# adds each day's current price.
DAILY_HISTORY_PAGE = {fid: "bcc-invest.kz/graph" for fid in ("bcc_elite", "bcc_wardat", "bcc_kasx", "bcc_mbm", "bcc_euro")}

# Flags that explain the data rather than question it.
INFO_FLAGS = ("nonav", "nopay", "norule", "event", "lev", "fundnote", "fixed", "refpx", "navfix", "ukcheck")


def events(f: Fund, divs: list[dict]) -> list[dict]:
    """Dates worth marking on the fund's chart: payouts, explained jumps, changes of nominal."""
    out = [{"d": x["ex"], "k": "pay", "s": f"выплата {x['share']:.2%}".replace(".", ","),
            "t": f"Выплата дохода: {x['amount']:.4f} {f.currency} на пай ({x['share']:.2%} цены)".replace(".", ",")}
           for x in divs]
    out += [{"d": d, "k": "event", "s": short, "t": text} for (fid, d), (short, text) in JUMP_CAUSES.items() if fid == f.id]
    out += [{"d": d, "k": "issue" if issue else "event", "s": short, "t": text}
            for (fid, d), (short, text, issue) in FUND_EVENTS.items() if fid == f.id]
    if f.id in RENOMINAL:
        d, k = RENOMINAL[f.id]
        note = RENOMINAL_NOTES.get(f.id, "")
        out.append({"d": d, "k": "nominal", "s": "смена номинала",
                    "t": f"Смена номинала пая (÷{k}); история цены пересчитана под новый номинал" + (f". {note}" if note else "")})
    out += [{"d": d, "k": "event", "s": "новое название", "t": text} for (fid, d), text in RENAMES.items() if fid == f.id]
    return sorted(out, key=lambda x: x["d"])


# Changes of nominal after which the manager re-stated the whole price history:
# (first date at the new nominal, old / new). Dates are from the managers' own notices.
RENOMINAL = {
    # BCC Invest, notice of 03.07.2026: amended rules in force from 03.08.2026 (KASE trading paused 29.07-03.08).
    "bcc_val": ("2026-08-03", 10),
    # Halyk Finance, notice of 06.10.2026: Amendments No. 1 to the fund rules in force from 05.10.2026.
    "halyk_val": ("2026-10-05", 1000),
    "halyk_persp": ("2026-10-05", 100),
    "halyk_global": ("2026-10-05", 10),
    # Halyk Finance, notice of 23.09.2026: Amendments No. 1 in force from 21.09.2026.
    "halyk_bal": ("2026-09-21", 100),
}
RENOMINAL_NOTES = {
    "bcc_val": "Изменения правил фонда в силе с 03.08.2026 (уведомление BCC Invest от 03.07.2026); торги паями на KASE "
               "были приостановлены с 29.07 по 03.08.2026",
    "halyk_val": "С той же даты фонд называется «Облигации в $» (ранее «Halyk – Валютный»), изменены расчёт цены выкупа "
                 "и скидка при выкупе (до 1%) — уведомление Halyk Finance от 06.10.2026",
    "halyk_persp": "С той же даты фонд называется «Глобальные акции» (ранее «Halyk – Перспективные инвестиции»), изменены "
                   "расчёт цены выкупа и скидка при выкупе (до 1%) — уведомление Halyk Finance от 06.10.2026",
    "halyk_global": "С той же даты фонд называется «Bolashaq – Акции будущего» (ранее «Halyk – Global»), перенесены даты "
                    "выкупа паёв, изменена скидка при выкупе (до 1%) — уведомление Halyk Finance от 06.10.2026",
    "halyk_bal": "С той же даты фонд называется «Баланс (50/50)» (ранее «Halyk – Сбалансированный») — "
                 "уведомление Halyk Finance от 23.09.2026",
}
# Renames without a change of nominal.
RENAMES = {
    ("std_spif", "2025-07-19"): "Фонд переименован: «Wealth IQ Solutions фонд сбалансированный» → «S&Pif», вступила в силу "
                                "новая редакция правил (уведомление ИК Standard от 19.06.2025)",
    ("halyk_kzbonds", "2026-09-21"): "Фонд переименован: «Halyk Tenge» → «KZ – Облигации» (уведомление Halyk Finance от 23.09.2026)",
}


def _fx(ctx: Context, amount: float, from_ccy: str, to_ccy: str, d: date) -> float | None:
    if from_ccy == to_ccy:
        return amount
    a, b = rate_on(ctx, from_ccy, d), rate_on(ctx, to_ccy, d)
    return amount * a / b if a and b else None


def _nav_in_ccy(ctx: Context, f: Fund, row: pd.Series) -> float | None:
    """Net assets in the fund's currency: the manager's own figure, else tenge converted."""
    if pd.notna(row["net_assets"]):
        return float(row["net_assets"])
    if pd.notna(row["net_assets_kzt"]):
        return _fx(ctx, float(row["net_assets_kzt"]), "KZT", f.currency, row["date"])
    return None


def _per_unit_guess(ctx: Context, f: Fund, n: pd.Series, d: date, s: pd.DataFrame) -> float | None:
    """The payout per unit in the fund's currency, as of day d (before any nominal scaling)."""
    ren = RENOMINAL.get(f.id)
    if pd.notna(n.get("per_unit")):
        amt = _fx(ctx, float(n["per_unit"]), n["ccy"], f.currency, d)
        # A per-unit figure quoted before a change of nominal is in old units.
        if amt and ren and d < date.fromisoformat(ren[0]):
            amt /= ren[1]
        return amt
    if pd.notna(n.get("total")):
        # Total / units: units come from the re-stated history, so already in new units.
        row = s[s["date"] < d].iloc[-1]
        total = _fx(ctx, float(n["total"]), n["ccy"], f.currency, d)
        na = _nav_in_ccy(ctx, f, row)
        return total / (na / row["unit_price"]) if total and na else None
    return None


def _ex_date(ctx: Context, f: Fund, n: pd.Series, px: pd.Series, drops: pd.Series, s: pd.DataFrame) -> date:
    """Of the candidate price drops, the one closest in size to the payout; between
    near-equal fits the one closer to the end of the payout period wins
    (0.05 p.p. of fit per day)."""
    pe = n.get("record_date")
    start = date.fromisoformat(pe) if isinstance(pe, str) and pe else drops.index[0]
    best, best_gap = drops.idxmin(), None
    for d, r in drops.items():
        amt = _per_unit_guess(ctx, f, n, d, s)
        prev = px[px.index < d]
        if not amt or prev.empty:
            continue
        gap = abs(r + amt / prev.iloc[-1]) + 0.0005 * max(0, (d - start).days)
        if best_gap is None or gap < best_gap:
            best, best_gap = d, gap
    return best


def payouts(ctx: Context, f: Fund, s: pd.DataFrame) -> list[dict]:
    """Payouts per unit in the fund's currency, with their ex-dates."""
    from kzfunds.sources.dividends import RULES

    if len(s) < 2:
        return []
    px = s.set_index("date")["unit_price"]
    ret = px / px.shift(1) - 1
    out = []
    notices = ctx.divs[ctx.divs["isin"] == f.isin] if not ctx.divs.empty and f.isin else pd.DataFrame()
    for _, n in notices.drop_duplicates(["news_date", "per_unit", "total"]).iterrows():
        news = date.fromisoformat(n["news_date"])
        reg, pe = n.get("register_date"), n.get("record_date")
        if isinstance(reg, str) and reg:
            # Register date given: the price drops on it or a day or two after.
            reg = date.fromisoformat(reg)
            win = ret[(ret.index >= reg - timedelta(days=1)) & (ret.index <= reg + timedelta(days=4))]
        elif isinstance(pe, str) and pe:
            # Only the period is known: the register is fixed after its end, before the notice.
            win = ret[(ret.index >= date.fromisoformat(pe) - timedelta(days=2)) & (ret.index <= news)]
        else:
            win = ret[(ret.index >= news - timedelta(days=30)) & (ret.index <= news)]
        drops = win[win < -0.002]
        if drops.empty:
            continue  # no price drop to tie the payout to (outside our window or not visible)
        ex = _ex_date(ctx, f, n, px, drops, s)
        prev = px[px.index < ex].iloc[-1]
        amount = _per_unit_guess(ctx, f, n, ex, s)
        if not amount:
            continue
        src = n.get("source") or "KASE"
        note = f"KASE, сообщение от {news:%d.%m.%Y}" if src == "KASE" else f"{src}, список выплат на сайте УК"
        ren = RENOMINAL.get(f.id)
        if pd.notna(n.get("per_unit")) and ren and ex < date.fromisoformat(ren[0]):
            note += f"; пересчитано под новый номинал (÷{ren[1]})"
        elif pd.isna(n.get("per_unit")):
            note += "; на пай — из общей суммы выплаты"
        out.append({"ex": ex.isoformat(), "amount": float(amount), "share": float(amount / prev), "src": note})

    for ex_s, share, src in MANUAL_PAYOUTS.get(f.id, []):
        ex = date.fromisoformat(ex_s)
        if ex not in px.index or px[px.index < ex].empty:
            continue
        prev = float(px[px.index < ex].iloc[-1])
        if share is None:
            share = max(0.0, 1 - float(px[ex]) / prev)
        out.append({"ex": ex_s, "amount": prev * share, "share": share, "src": src})

    rule = RULES.get(f.id)
    if rule:
        first, last = s["date"].iloc[0], s["date"].iloc[-1]
        for year in range(first.year, last.year + 1):
            for m, d in rule["days"]:
                day = date(year, m, d)
                if not (first < day <= last):
                    continue
                after = px[px.index >= day]
                if after.empty:
                    continue
                ex = after.index[0]
                prev = px[px.index < ex].iloc[-1]
                out.append({"ex": ex.isoformat(), "amount": float(prev * rule["share"]), "share": rule["share"],
                            "src": rule["note"]})
    return sorted(out, key=lambda x: x["ex"])


# What the manager itself says about a year's return, where it differs from ours
# for a reason found and checked.
RETURN_NOTES: dict[str, str] = {}


# A daily price published to two decimals is a coarse step on a fund priced near 1 (1,03 $): flagged when
# the step is at least this share of the price. 0.5%: about a month's return of a bond or money-market
# fund; BCC «Разумный баланс» (8,72 ₸, 0.11% against a typical monthly move of 1.5%) stays below it.
COARSE_STEP = 0.005


def coarse_price_step(s: pd.DataFrame | None) -> float | None:
    """0.01 / price when the fund's recent daily prices all carry at most two decimals and that step is
    COARSE_STEP of the price or more; else None."""
    if s is None or s.empty:
        return None
    p = s["unit_price"].dropna().tail(10).astype(float)
    if p.empty or not all(abs(v * 100 - round(v * 100)) < 1e-6 for v in p):
        return None
    step = 0.01 / float(p.iloc[-1])
    return step if step >= COARSE_STEP else None


def returns_series(ctx: Context, f: Fund, s: pd.DataFrame, s_ref: pd.DataFrame) -> pd.DataFrame:
    """The prices returns are measured on: the daily prices plus the manager's month-end values. A fund whose daily
    price carries two decimals only (BCC's Wardat, Euro and the two ETF: about 1 a unit, so the rounding is up to 1%)
    takes the exact report value also on the month-end days that have a rounded daily price; the rest of its
    periods are measured on rounded prices and carry their error (coarse_error)."""
    if not coarse_price_step(s) or not report_prices(f.id):
        return s_ref
    ref = with_ref_prices(ctx, f, s.iloc[0:0])
    out = s[~s["date"].isin(set(ref["date"]))]
    return pd.concat([out, ref], ignore_index=True).sort_values("date").reset_index(drop=True)


def coarse_error(step: float, exact: set, d0: date, d1: date) -> float:
    """The most a return measured from d0 to d1 can be off, in percentage points, when the prices are rounded to
    `step` of the price: half a step at each end that is not an exact report value."""
    return 100 * step / 2 * ((d0 not in exact) + (d1 not in exact))


def last_report_price(ctx: Context, f: Fund, s: pd.DataFrame) -> tuple[date, float] | None:
    """The latest month-end value from the manager's reports, in the fund's currency - also when that day has a daily
    price too (BCC's chart page gives the daily prices rounded to cents, the report the exact value)."""
    ref = with_ref_prices(ctx, f, s.iloc[0:0])
    return (ref["date"].iloc[-1], float(ref["unit_price"].iloc[-1])) if not ref.empty else None


def round_prices(s: pd.DataFrame) -> list[date]:
    """Days the unit price is a whole number while both neighbours carry four or
    more decimals - by chance that happens once in thousands of days, so it
    looks typed in by hand or rounded."""
    p = s["unit_price"].tolist()
    whole = [abs(v - round(v)) < 1e-9 for v in p]
    fine = [abs(v - round(v, 3)) > 1e-9 for v in p]
    return [s["date"].iloc[i] for i in range(1, len(p) - 1) if whole[i] and fine[i - 1] and fine[i + 1] and p[i] >= 10]  # near 1 a whole number is no surprise


def _ru(v: float, digits: int) -> str:
    """1 234,5 - Russian number format."""
    return f"{v:,.{digits}f}".replace(",", " ").replace(".", ",")


def flags(cov_row: pd.Series, f: Fund, own_nav: bool, history_points: int, divs: list[dict] = (),
          s: pd.DataFrame | None = None, st: dict | None = None,
          precise: tuple[date, float] | None = None) -> list[dict]:
    out = [{"k": "ukdiff", "t": t} for t in UK_ISSUES.get(f.id, [])]
    for (fid, d), (_, text, issue) in sorted(FUND_EVENTS.items()):
        if fid == f.id:
            out.append({"k": "otherinc" if issue else "event", "t": f"{date.fromisoformat(d):%d.%m.%Y}: {text}"})
    if f.id in FUND_NOTES:
        out.append({"k": "fundnote", "t": FUND_NOTES[f.id]})
    pts = report_prices(f.id)
    if pts:
        first, last = min(pts), max(pts)
        since = f" с {cov_row['first']:%d.%m.%Y}" if history_points and pd.notna(cov_row.get("first")) else ""
        if f.id in DAILY_HISTORY_PAGE:
            head = (f"Ежедневные цена пая и СЧА{since} — со страницы графика на сайте УК ({DAILY_HISTORY_PAGE[f.id]}), "
                    f"сверены с ежемесячными отчётами УК. Кроме того, история")
        else:
            head = f"УК публикует на сайте только текущую цену пая{', монитор сохраняет её каждый день' + since if since else ''}. История"
        t = (f"{head} — цены пая на конец месяца из ежемесячных "
             f"отчётов УК (СЧА ÷ паи в обращении, сверено с ценой пая в отчёте): {len(pts)} мес., с "
             f"{date.fromisoformat(first) - timedelta(days=1):%d.%m.%Y} по "
             f"{date.fromisoformat(last) - timedelta(days=1):%d.%m.%Y}; по ним считаются доходности, начало которых "
             f"приходится на конец месяца (с начала года, календарные годы), пока ежедневная история короче периода")
        if f.id in AUDIT_PRICES:
            src, vals = AUDIT_PRICES[f.id]
            t += "; в " + src + " цена пая другая: " + ", ".join(
                f"на {date.fromisoformat(d):%d.%m.%Y} — {_ru(a, 2)} (в отчётах фонда {_ru(b, 2)})"
                for d, (a, b) in vals.items()) + " — на сайте, как у всех фондов, цены, опубликованные УК"
        out.append({"k": "refpx", "t": t})
    if st and st.get("other", 0) > OTHER_ASSETS_MAX:
        out.append({"k": "other", "t": f"{_ru(st['other'], 1)}% активов — «прочие активы / дебиторская задолженность» "
                                       f"(Нацбанк, на {date.fromisoformat(st['date']):%d.%m.%Y}): не облигации, не акции "
                                       f"и не деньги; их оценку УК не раскрывает"})
    lev_t = leverage_note(f, (st or {}).get("lev_points", []), s, clean.window_start())
    if lev_t:
        out.append({"k": "lev", "t": lev_t})
    step = coarse_price_step(s)
    if step:
        sym = {"KZT": "₸", "USD": "$", "EUR": "€"}.get(f.currency, f.currency)
        pct = _ru(100 * step, 1).removesuffix(",0")
        t = (f"УК публикует цену пая с двумя знаками ({_ru(float(s['unit_price'].iloc[-1]), 2)} {sym}), это округление "
             f"до {pct}%")
        if precise:
            t += (f"; точная цена есть только в месячных отчётах УК (на {precise[0]:%d.%m.%Y} — "
                  f"{_ru(precise[1], 4)} {sym})")
        if report_prices(f.id):
            t += (". Поэтому доходность на концах месяца считается от точной цены из отчётов УК, в остальные дни — от "
                  "округлённой: такие цифры помечены ± — на сколько процентных пунктов они могут отличаться от точных")
        else:
            t += ". Доходность за короткие периоды приблизительная"
        out.append({"k": "coarse", "t": t})
    if pd.notna(cov_row["stale_days"]) and cov_row["stale_days"] > config.STALE_DAYS:
        out.append({"k": "stale", "t": f"данные устарели: последняя цена {cov_row['last']:%d.%m.%Y}"})
    paid = {d["ex"] for d in divs}
    for j in cov_row["jumps"]:
        day = pd.Timestamp(j["date"]).date().isoformat()
        if day in paid:
            continue  # the drop is a payout, already counted in the return
        if (f.id, day) in JUMP_CAUSES:
            out.append({"k": "event", "t": f"{pd.Timestamp(j['date']):%d.%m.%Y}: {JUMP_CAUSES[(f.id, day)][1]}"})
            continue
        out.append({"k": "jump", "t": f"скачок пая {pd.Timestamp(j['date']):%d.%m.%Y}: ×{j['ratio']:.3f}, {j['kind']}"})
    # Broken rows the cleaning threw away stay in the collection log (coverage.md).
    # On the site only recent ones: then the source is broken right now.
    for d in cov_row["dropped"]:
        try:
            day = date.fromisoformat(str(d)[:10])
        except ValueError:
            continue  # undated row - the log has it
        if (date.today() - day).days <= BROKEN_RECENT_DAYS:
            out.append({"k": "broken", "t": f"источник отдаёт битые данные: {d}"})
    diff = cov_row.get("nb_diff")
    if pd.notna(diff) and abs(diff) > config.NB_TOLERANCE:
        out.append({"k": "nb", "t": f"СЧА расходится с Нацбанком на {diff:+.1%}"})
    if not own_nav:
        out.append({"k": "nonav", "t": ("УК не публикует ежедневную СЧА: берём СЧА на конец месяца из ежемесячных "
                                        "отчётов УК, а за месяцы без отчёта — из данных Нацбанка") if f.id in UK_REPORTS
                    else "УК не публикует СЧА: берём месячные данные Нацбанка"})
    if history_points < 30 and not report_prices(f.id):
        out.append({"k": "nohist", "t": "УК публикует на сайте только текущую цену пая — "
                                        "монитор сохраняет её каждый день" + (f", история копится с {cov_row['first']:%d.%m.%Y}" if pd.notna(cov_row.get("first")) else "")})
    if s is not None:
        imp = NAV_IMPRECISE.get(f.id)
        if imp:
            out.append({"k": "navbad", "t": imp[1]})
        for d in nav_suspect_days(s):
            if imp and d < imp[0]:
                continue
            r = s[s["date"] == date.fromisoformat(d)].iloc[0]
            out.append({"k": "navbad", "t": f"СЧА на {date.fromisoformat(d):%d.%m.%Y} на сайте УК ({_ru(float(r['net_assets']), 0)} "
                                            f"{f.currency}) похожа на ошибку: число паёв в этот день резко меняется и на следующий "
                                            f"день возвращается, чего не бывает без выпуска и погашения паёв. День не показан на "
                                            f"графике СЧА; приток денег клиентов за периоды с этим днём не считаем"})
        sym = {"KZT": "₸", "USD": "$", "EUR": "€"}.get(f.currency, f.currency)
        for (fid, d), (pub, res) in sorted(NAV_RESTORED.items()):
            if fid == f.id:
                why = NAV_WHY.get((fid, d))
                out.append({"k": "navfix", "t": f"СЧА на {date.fromisoformat(d):%d.%m.%Y} на сайте УК — {_ru(pub, 0)} {sym}, "
                                                + (f"точная копия СЧА соседнего дня ({why}); " if why else "с ошибкой: ")
                                                + f"число паёв накануне и на следующий день одинаково, а в этот день "
                                                f"отличается. СЧА восстановлена: паи × цена пая этого дня = {_ru(res, 0)} {sym}"})
        for (fid, d), (pub, res, why) in sorted(PRICE_RESTORED.items()):
            if fid != f.id:
                continue
            head = f"цена пая на {date.fromisoformat(d):%d.%m.%Y} на сайте УК — {_ru(pub, 5)} {sym}"
            if (fid, d) in PRICE_CONFIRMED:
                body = (f", с ошибкой: число паёв в этот день отличается от вчерашнего и завтрашнего, которые одинаковы, "
                        f"а ошибку именно в цене, не в СЧА, подтверждает биржа — {why}")
            else:
                body = (f", точная копия цены соседнего дня: УК её не пересчитала ({why}; число паёв накануне и на "
                        f"следующий день одинаково)")
            out.append({"k": "fixed", "t": head + body + f". Цена исправлена: СЧА ÷ паи = {_ru(res, 5)} {sym}"})
        for d in glitch_days(f.id):
            out.append({"k": "navbad", "t": NAV_GLITCH_DAYS[(f.id, d)] + ". День не показан на графике СЧА и в притоке "
                                            "денег клиентов по дням; на итоги за период не влияет"})
    for x in cov_row.get("fixed") or []:
        out.append({"k": "fixed", "t": f"цена пая на {date.fromisoformat(x['date']):%d.%m.%Y} опубликована УК округлённой "
                                       f"({_ru(x['from'], 3)}); заменена расчётной {_ru(x['to'], 4)} — СЧА этого дня ÷ число паёв, "
                                       f"которое накануне и на следующий день одинаково"})
    for d in round_prices(s) if s is not None and len(s) > 2 else []:
        out.append({"k": "round", "t": f"цена пая на {d:%d.%m.%Y} опубликована круглым числом — возможно, приблизительная"})
    if f.id in RETURN_NOTES:
        out.append({"k": "retnote", "t": RETURN_NOTES[f.id]})
    if f.id in PAYOUT_NOTES:
        out.append({"k": "nopay", "t": PAYOUT_NOTES[f.id]})
    if f.id in PAYOUTS_UNKNOWN:
        out.append({"k": "nodiv", "t": "доходность без выплат, может быть занижена: " + PAYOUTS_UNKNOWN[f.id]})
    return out


def leverage_points(f: Fund, nb: pd.DataFrame) -> list[dict]:
    """The fund's liabilities at each month end: in total, and what of them is borrowed money (REPO, loans) where the
    manager's monthly report gives the lines (Freedom Finance, from 11.2023); the National Bank's file gives only the
    total (from 01.2026). With assets / net assets and securities / net assets."""
    from kzfunds.sources.nationalbank import STRUCT
    from kzfunds.uk_reports import LIAB_LINES

    pts = {}
    for _, r in (nb.iterrows() if not nb.empty else []):
        a, n = r.get("assets_kzt"), r.get("net_assets_kzt")
        v = {k: float(r[k]) for k in STRUCT if pd.notna(r.get(k))}
        # a sheet whose shares do not add up is broken (Standard-Еврооблигации on 01.04.2026: net assets 233 mln ₸
        # against 4.4 bn the month before and after, shares 2 271%), as structure() skips it
        if pd.notna(a) and pd.notna(n) and n > 0 and len(v) == len(STRUCT) and abs(sum(v.values()) - 100) <= 3:
            day = (date.fromisoformat(str(r["report_date"])) - timedelta(days=1)).isoformat()
            lev = float(a) / float(n)
            pts[day] = {"date": day, "nav": float(n), "lev": lev, "secs": (v["bonds"] + v["equity"] + v["units"]) / 100 * lev,
                        "liab": float(a) - float(n), "lines": None, "src": "Нацбанк"}
    rr = report_rows(f.id)
    if not rr.empty and "assets_kzt" in rr.columns:
        navs = db.read("uk_reports")
        navs = ({} if navs.empty else {str(d)[:10]: float(v) for fid, d, v in
                                       zip(navs["fund_id"], navs["report_date"], navs["net_assets_kzt"]) if fid == f.id})
        for r in rr.to_dict("records"):
            n = navs.get(r["report_date"])
            if not n or pd.isna(r.get("assets_kzt")) or pd.isna(r.get("securities_kzt")):
                continue
            day = (date.fromisoformat(r["report_date"]) - timedelta(days=1)).isoformat()
            liab = r["assets_kzt"] - n
            lines = {k: float(r[k]) for k in LIAB_LINES if pd.notna(r.get(k))}
            # the lines are used only when all are read and add up to the liabilities (assets - net assets)
            if len(lines) != len(LIAB_LINES) or abs(sum(lines.values()) - liab) > max(1.0, 1e-6 * n):
                lines = None
            pts[day] = {"date": day, "nav": n, "lev": r["assets_kzt"] / n, "secs": r["securities_kzt"] / n,
                        "liab": liab, "lines": lines, "src": "отчёт УК"}
    # scanned reports (Halyk, Standard): kzfunds/uk_balance.csv, checked readings of the history, and the table the
    # monthly loader adds (scan_balance.collect); the file wins for a month both hold. In the report's unit.
    parts = []
    path = Path(__file__).with_name("uk_balance.csv")
    if path.exists():
        parts.append(pd.read_csv(path, comment="#"))
    auto = db.read("uk_balance")
    if not auto.empty:
        parts.append(auto)
    ub = pd.concat(parts, ignore_index=True).drop_duplicates(["fund_id", "report_date"]) if parts else pd.DataFrame()
    for r in (ub[ub["fund_id"] == f.id].to_dict("records") if not ub.empty else []):
        k = 1000.0 if r["unit"] == "thousand_kzt" else 1.0
        nav = float(r["nav"])
        if not nav:
            continue
        day = (date.fromisoformat(str(r["report_date"])) - timedelta(days=1)).isoformat()
        lines = {f"{c}_kzt": float(r.get(c) or 0) * k for c in
                 ("unnamed_liab", "redeem", "dividends", "loans", "derivatives", "payables", "repo", "other_liab")}
        pts[day] = {"date": day, "nav": nav * k, "lev": float(r["assets"]) / nav,
                    "secs": float(r["securities_all"]) / nav, "liab": float(r["liab"]) * k, "lines": lines,
                    "src": "отчёт УК", "cur": "$" if r["unit"] == "usd" else "₸"}
    out = []
    first = (pd.Period(clean.window_start(), "M").end_time.date()).isoformat()  # the monitor's first month end
    for d in sorted(pts):
        if d < first:
            continue
        p = pts[d]
        p.setdefault("cur", "₸")
        ln = p["lines"]
        p["borrow"] = None if ln is None else ln["repo_kzt"] + ln["loans_kzt"]
        out.append(p)
    return out


# Borrowed money (REPO, loans) shown from this share of net assets, the spell going on while it stays above the
# second figure; liabilities whose make-up is not published (National Bank's file only) from a higher share, as
# they can be settlements (units redeemed and not yet paid, the manager's fee) and not borrowing.
BORROW_MIN, BORROW_END = 0.05, 0.025
LIAB_UNKNOWN_MIN, LIAB_UNKNOWN_END = 0.10, 0.05
SECS_SHOWN = 1.1  # securities / net assets from which the note says the unit moves more than its securities
LIAB_NAMES = {"redeem_kzt": "выкупленные паи к оплате", "dividends_kzt": "дивиденды к выплате",
              "derivatives_kzt": "производные инструменты", "payables_kzt": "кредиторская задолженность",
              "other_liab_kzt": "прочие обязательства", "unnamed_liab_kzt": "обязательства без названия статьи"}


def _range(vals, digits, scale=1.0) -> str:
    lo, hi = min(vals) / scale, max(vals) / scale
    return _ru(lo, digits) if round(lo, digits) == round(hi, digits) else f"{_ru(lo, digits)}–{_ru(hi, digits)}"


def _pct(v: float) -> str:
    return f"{_ru(v * 100, 0)}%"


def _share(p: dict) -> tuple[float, bool]:
    """Borrowed money / net assets where the lines are known, otherwise all liabilities / net assets."""
    return (p["borrow"] / p["nav"], True) if p["borrow"] is not None else (p["liab"] / p["nav"], False)


def leverage_note(f: Fund, pts: list[dict], s: pd.DataFrame | None = None, since: date | None = None) -> str | None:
    """The fund's borrowed money now and in the past spells within the monitor's window, as a share of net assets:
    REPO and loans where the manager's report gives the liabilities line by line, all liabilities (make-up not
    published) where only the National Bank's file has them. Built from leverage_points only."""
    if not pts:
        return None
    spells, run = [], []
    for p in pts:
        sh, known = _share(p)
        lo, hi = (BORROW_END, BORROW_MIN) if known else (LIAB_UNKNOWN_END, LIAB_UNKNOWN_MIN)
        if run and sh >= lo or sh >= hi:
            run.append(p)
        elif run:
            spells.append((run, p))
            run = []

    def when(p):
        return f"{date.fromisoformat(p['date']):%d.%m.%Y}"

    def money(p, v):
        return f"{_ru(v / 1e6, 2)} млн $" if p.get("cur") == "$" else f"{_ru(v / 1e6, 0)} млн ₸"

    def what(p):
        """The borrowed money of a month: «сделки РЕПО — 2 590 млн ₸ (67% СЧА)», with a loan."""
        ln = p["lines"]
        parts = []
        if ln["repo_kzt"]:
            parts.append(f"через сделки РЕПО — {money(p, ln['repo_kzt'])} ({_pct(ln['repo_kzt'] / p['nav'])} СЧА)")
        if ln["loans_kzt"]:
            parts.append(f"займ — {money(p, ln['loans_kzt'])} ({_pct(ln['loans_kzt'] / p['nav'])} СЧА; фонду "
                         f"разрешены займы только на выкуп паёв, до 10% СЧА и до 3 месяцев)")
        return ", ".join(parts)

    def rest(p):
        """Liabilities other than borrowing, when they are a noticeable share of net assets."""
        ln = p["lines"]
        o = {k: v for k, v in ln.items() if k in LIAB_NAMES and v / p["nav"] >= 0.005}
        return ", ".join(f"{LIAB_NAMES[k]} {_ru(v / p['nav'] * 100, 1)}%" for k, v in sorted(o.items(), key=lambda x: -x[1]))

    parts = []
    if run:  # going on
        cur = run[-1]
        sh, known = _share(cur)
        if known:
            t = f"фонд занимает деньги {what(cur)} ({cur['src']} на {when(cur)})"
            r = rest(cur)
            if r:
                t += f". Всего обязательств — {_pct(cur['liab'] / cur['nav'])} СЧА, кроме займов: {r}"
        else:
            t = f"обязательства фонда — {money(cur, cur['liab'])}, {_pct(sh)} СЧА ({cur['src']} на {when(cur)})"
            kn = [p for p in run if p["lines"] is not None]
            if kn:  # an earlier month of the spell has the manager's report
                k_ = kn[-1]
                t += (f". Из чего они состоят, Нацбанк не публикует; по отчёту УК на {when(k_)} это были сделки РЕПО — "
                      f"{_pct(k_['lines']['repo_kzt'] / k_['nav'])} СЧА" if k_["lines"]["repo_kzt"] else
                      f". По отчёту УК на {when(k_)} займов не было")
            else:
                t += (". Из чего они состоят, не публикуется: это могут быть сделки РЕПО, займ на выкуп паёв или "
                      "расчёты (выкупленные паи к оплате, вознаграждение УК)")
        if cur["secs"] >= SECS_SHOWN:
            t += (f". Ценные бумаги — {_pct(cur['secs'])} СЧА, поэтому изменение их цен отражается на цене пая "
                  f"примерно в {_ru(cur['secs'], 1)} раза сильнее")
            if known and cur["lev"] - cur["secs"] > 0.5 * (cur["borrow"] / cur["nav"]):
                t += " (часть заёмных денег лежит деньгами, на счетах)"
        shown = [run[0]]
        for p in run[1:-1]:
            if abs(_share(p)[0] - _share(shown[-1])[0]) >= 0.10:
                shown.append(p)
        if run[-1] is not shown[-1]:
            shown.append(run[-1])
        top = max(run, key=lambda p: _share(p)[0])  # the peak of the spell is always shown
        if all(p is not top for p in shown) and _share(top)[0] - max(_share(p)[0] for p in shown) >= 0.02:
            shown = sorted(shown + [top], key=lambda p: p["date"])
        if len(shown) >= 2:
            mixed = known and any(p["lines"] is None for p in run)
            t += (f". {'Заёмные средства' if known else 'Обязательства'} с {when(run[0])}: "
                  + " → ".join(f"{_pct(_share(p)[0])} на {when(p)}" for p in shown) + " (доля СЧА"
                  + (f"; до {when(next(p for p in run if p['lines'] is not None))} — все обязательства по файлу "
                     f"Нацбанка, их состав не публикуется" if mixed else "") + ")")
        parts.append(t[0].upper() + t[1:])
    else:  # nothing borrowed now; other liabilities of the last month, when large
        cur = pts[-1]
        if cur["lines"] is not None and cur["liab"] / cur["nav"] >= BORROW_MIN:
            parts.append(f"Займов у фонда нет; обязательства — {_pct(cur['liab'] / cur['nav'])} СЧА: {rest(cur)} "
                         f"({cur['src']} на {when(cur)})")
    for k, (run_, after) in enumerate(spells):
        if since and after["date"] < since.isoformat():
            continue
        lead = "Раньше: " if run and len(parts) == 1 else ""  # before the first past spell, after the current one
        a, b = date.fromisoformat(run_[0]["date"]), date.fromisoformat(run_[-1]["date"])
        first = run_[0] is pts[0]
        known = any(_share(p)[1] for p in run_)  # REPO from the managers' reports where they cover the spell
        nb_only = [p for p in run_ if not _share(p)[1]] if known else []
        start = (f"на {a:%d.%m.%Y}" if a == b else
                 (f"на {a:%d.%m.%Y} (начало наших данных)" if first else f"с {a:%d.%m.%Y}") + f" по {b:%d.%m.%Y}")
        if known:
            repo = [p["lines"]["repo_kzt"] / p["nav"] for p in run_ if p["lines"]]
            loans = [p["lines"]["loans_kzt"] / p["nav"] for p in run_ if p["lines"] and p["lines"]["loans_kzt"]]
            t = (f"{lead}{start} фонд занимал деньги"
                 + (f" через сделки РЕПО — {_range([x * 100 for x in repo], 0)}% СЧА" if max(repo) else "")
                 + (f", займы — до {_pct(max(loans))} СЧА" if loans else ""))
        else:
            t = (f"{lead}{start} обязательства фонда составляли "
                 f"{_range([_share(p)[0] * 100 for p in run_], 0)}% СЧА")
        sec = [p["secs"] for p in run_]
        if max(sec) >= SECS_SHOWN:
            t += (f"; ценные бумаги — {_range([x * 100 for x in sec], 0)}% СЧА, поэтому изменение их цен отражалось "
                  f"на цене пая в {_range(sec, 1)} раза сильнее")
        src = ", ".join(sorted({p["src"] for p in run_}))
        if nb_only:  # months of the spell with the National Bank's total only, as one range
            sh = [p["liab"] / p["nav"] * 100 for p in nb_only]
            span = (f"на {when(nb_only[0])}" if len(nb_only) == 1 else f"с {when(nb_only[0])} по {when(nb_only[-1])}")
            src += f"; {span} — только итог Нацбанка: обязательства {_range(sh, 0)}% СЧА"
        t += f" ({src}{'' if known else '; состав не публикуется'}). На {when(after)} "
        t += ("займов нет" if after["borrow"] == 0 else
              f"{'заёмные средства' if known else 'обязательства'} — {_pct(_share(after)[0])} СЧА")
        if s is not None and not s.empty:
            px = s.set_index("date")["unit_price"].sort_index()
            ch = px.pct_change().dropna() * 100
            nxt = spells[k + 1][0][0]["date"] if k + 1 < len(spells) else (run[0]["date"] if run else None)
            d0 = ch[(ch.index > a.replace(day=1)) & (ch.index <= b)]
            d1 = ch[ch.index > date.fromisoformat(after["date"])]
            if nxt:  # after the spell: up to the next one
                d1 = d1[d1.index <= date.fromisoformat(nxt)]
            if len(d0) >= 60 and len(d1) >= 60:
                t += (f". Дневные колебания цены пая (стандартное отклонение) в эти месяцы — {_ru(d0.std(), 2)}%, "
                      f"после — {_ru(d1.std(), 2)}%")
        parts.append(t[0].upper() + t[1:])
    return ". ".join(x.rstrip(".") for x in parts) + "." if parts else None


def structure(nb: pd.DataFrame) -> dict | None:
    """Asset structure from the latest National Bank sheet whose shares add up
    (some sheets carry broken rows); dated the day before the sheet's date."""
    from kzfunds.sources.nationalbank import STRUCT

    if nb.empty or not set(STRUCT) <= set(nb.columns):
        return None
    for _, r in nb.sort_values("report_date", ascending=False).iterrows():
        v = {k: float(r[k]) for k in STRUCT if pd.notna(r[k])}
        if len(v) == len(STRUCT) and abs(sum(v.values()) - 100) <= 3:
            out = {"date": (date.fromisoformat(str(r["report_date"])) - timedelta(days=1)).isoformat(),
                   "sheet": str(r["report_date"]), **v}
            a, n = r.get("assets_kzt"), r.get("net_assets_kzt")
            if pd.notna(a) and pd.notna(n) and n > 0:
                lev = float(a) / float(n)
                # securities / net assets: what moves the unit's value (money borrowed and kept as money does not)
                secs = (v["bonds"] + v["equity"] + v["units"]) / 100 * lev
                out.update(leverage=lev, secs=secs, liab=float(r.get("liabilities_kzt") or 0))
            return out
    return None


def inflation() -> dict | None:
    """Annual inflation for the returns table: the National Bank's indicator (API) when the last update read it, else
    the statistics bureau's consumer price index to the same month a year before (table cpi, «yoy»; 11.2026: 109,2 -
    the same 9,2% the National Bank's board showed)."""
    ind = db.read("indicators")
    if not ind.empty and "annualInflation" in ind.columns:
        r = ind.iloc[-1]
        return {"annual": float(r["annualInflation"]), "date": str(r["date"])[:10], "src": "НБРК"}
    c = db.read("cpi")
    if c.empty or "yoy" not in c.columns:
        return None
    r = c.sort_values("month").iloc[-1]
    return {"annual": round(float(r["yoy"]) - 100, 1),
            "date": pd.Period(str(r["month"]), "M").end_time.date().isoformat(), "src": "Бюро статистики"}


def build() -> dict:
    ctx = load()
    NAV_RESTORED.clear(); NAV_WHY.clear(); PRICE_RESTORED.clear()
    refresh_uk_reports(ctx.nb)
    check_reports_against_daily(ctx)
    rows = []
    series = {}
    for f in FUNDS:
        s = restore_nav(f, ctx.nav[ctx.nav["fund_id"] == f.id].sort_values("date").reset_index(drop=True))
        s = s[s["date"] >= clean.window_start()].reset_index(drop=True)
        divs = payouts(ctx, f, s)
        nb = ctx.nb[ctx.nb["fund_id"] == f.id].sort_values("report_date") if not ctx.nb.empty else pd.DataFrame()
        st = structure(nb)
        lev_pts = leverage_points(f, nb)
        if st:
            st["lev_points"] = lev_pts
        s_ref = with_ref_prices(ctx, f, s)  # daily prices plus the manager's month-end values
        s_ret = returns_series(ctx, f, s, s_ref)
        cov = ctx.cov.set_index("fund_id").loc[f.id]
        last = s.iloc[-1] if not s.empty else None
        own = nav_kzt_series(ctx, f, s)

        if not own.empty:
            nav_kzt, nav_date, nav_src = float(own.iloc[-1]), own.index[-1].isoformat(), "УК"
        elif not nb.empty:
            nb_last = nb.iloc[-1]
            nav_kzt, nav_src = float(nb_last["net_assets_kzt"]), "НБ"
            nav_date = (date.fromisoformat(nb_last["report_date"]) - timedelta(days=1)).isoformat()
        else:
            nav_kzt = nav_date = nav_src = None

        # Net assets by month for the bars: the manager's month-end figure, else the National Bank's.
        if not own.empty:
            m = own.groupby(pd.to_datetime(pd.Series(own.index)).dt.to_period("M").values).last()
            nav_months = [[str(p), float(v)] for p, v in m.items()]
            nav_months_src = "УК, на конец месяца"
        else:
            # The manager's monthly reports (uk_reports.csv; to the tiyn) and the National Bank's sheets (to the
            # thousand tenge, from 2023) for the months without a report. Where both exist and differ by more than
            # the National Bank's rounding, its figure is shown and the difference is a data issue (refresh_uk_reports).
            by_month = {} if nb.empty else {r: float(v) for r, v in zip(nb["report_date"], nb["net_assets_kzt"])}
            for r, v in UK_REPORTS.get(f.id, {}).items():
                if r not in by_month or abs(by_month[r] - float(v)) <= max(1000.0, 0.001 * by_month[r]):
                    by_month[r] = float(v)
            nav_months = [[str(pd.Period(date.fromisoformat(r) - timedelta(days=1), "M")), v]
                          for r, v in sorted(by_month.items()) if date.fromisoformat(r) > clean.window_start()]
            nav_months_src = ("Нацбанк и отчёты УК, на 1-е число" if f.id in UK_REPORTS else "Нацбанк, на 1-е число")

        units_m = monthly_units(ctx, f, nav_months, s) if own.empty and f.id in UNITS_CHECKED_CSD else []

        # Net assets a month ago and now, in tenge: the manager's figures, else the
        # National Bank's last two sheets. Includes the currency effect.
        nav_chg = None
        if len(own) > 1:
            end_d = own.index[-1]
            past = own[own.index <= _start(end_d, 1)]
            if not past.empty:
                nav_chg = {"from": float(past.iloc[-1]), "to": float(own.iloc[-1]), "src": "УК",
                           "d0": past.index[-1].isoformat(), "d1": end_d.isoformat()}
        elif len(nb) >= 2:
            a, b = nb.iloc[-2], nb.iloc[-1]
            nav_chg = {"from": float(a["net_assets_kzt"]), "to": float(b["net_assets_kzt"]), "src": "НБ",
                       "d0": a["report_date"], "d1": b["report_date"]}

        # The same in dollars: a dollar fund's own dollar figure where the manager
        # gives one, otherwise tenge at the NBRK rate of that figure's date.
        def to_usd(kzt, d, usd_own=None):
            if usd_own is not None and not pd.isna(usd_own):
                return float(usd_own)
            r = rate_on(ctx, "USD", date.fromisoformat(str(d)[:10]))
            return kzt / r if r else None

        own_usd = s.set_index("date")["net_assets"] if f.currency == "USD" else None

        def own_on(d):
            if own_usd is None:
                return None
            return own_usd.get(date.fromisoformat(str(d)[:10]))

        nav_usd = None
        if nav_kzt is not None:
            nav_usd = to_usd(nav_kzt, nav_date, own_on(nav_date) if nav_src == "УК" else None)
        if nav_chg:
            same = nav_chg["src"] == "УК"
            nav_chg["from_usd"] = to_usd(nav_chg["from"], nav_chg["d0"], own_on(nav_chg["d0"]) if same else None)
            nav_chg["to_usd"] = to_usd(nav_chg["to"], nav_chg["d1"], own_on(nav_chg["d1"]) if same else None)

        rows.append(
            {
                "nav_usd": nav_usd,
                "nav_chg": nav_chg,
                "id": f.id, "name": f.name, "manager": f.manager, "kind": f.kind, "cat": f.category,
                "cat_ok": f.category_checked, "cat_note": CATEGORY_NOTES.get(f.id), "struct": st, "ccy": f.currency, "isin": f.isin, "kase": f.kase,
                "source": f.ref if f.ref.startswith("http") else "", "note": f.note,
                "first": s["date"].iloc[0].isoformat() if not s.empty else None,
                "last": last["date"].isoformat() if last is not None else None,
                "price": float(last["unit_price"]) if last is not None else None,
                "price_kzt": float(last["unit_price"]) * (rate_on(ctx, f.currency, last["date"]) or 0) if last is not None else None,
                "nav_kzt": nav_kzt, "nav_date": nav_date, "nav_src": nav_src,
                "ret": returns(ctx, f, s_ret, divs),
                "ret_px": returns(ctx, f, s) if divs else None,
                "cal": calendar_years(ctx, f, s_ret, divs),
                "divs": divs,
                "redeem": [],
                "pay_pol": None if len(divs) else PAY_POLICY.get(f.id),
                "pay_src": None if len(divs) else PAY_SOURCE.get(f.id),
                "pay_now": PAY_NOW.get(f.id),
                "lev": ({**{k: lev_pts[-1][k] for k in ("date", "lev", "secs", "liab", "nav", "src")},
                         "repo": (lev_pts[-1]["lines"] or {}).get("repo_kzt"),
                         "loans": (lev_pts[-1]["lines"] or {}).get("loans_kzt")} if lev_pts else None),
                "red_disc": REDEEM_DISCOUNT.get(f.id), "red_cal": f.id in REDEEM_PRICE_CALENDAR_DAY,
                "units_const": UNITS_CONST.get(f.id),
                "units_m": units_m,
                "units_csd": f.id in UNITS_CHECKED_CSD,
                "events": events(f, divs),
                "flow": flows(ctx, f, s, nb),
                "kase_q": kase_quote(ctx, f, last),
                "flags": flags(cov, f, not own.empty, len(s), divs, s, st, last_report_price(ctx, f, s)),
                "nav_months": nav_months, "nav_months_src": nav_months_src,
            }
        )
        for r in window_redemptions(f, s):
            rows[-1]["redeem"].append(r)
            label = {"window": "Выкуп паёв в плановое окно", "outside": "Выкуп паёв вне планового окна",
                     "extra": "Внеочередной выкуп паёв по решению УК"}[r["kind"]]
            rows[-1]["events"].append({"d": r["d"], "k": "redeem", "s": f"выкуп {_num_ru(100 * r['share'], 1)}%",
                "t": f"{label}: {_num_ru(r['units'], 2)} паёв ({_num_ru(100 * r['share'], 1)}% фонда), "
                     f"ушло около {_num_ru(r['flow'])} {r['ccy']}"})
        if f.id in WINDOW_RULES:
            rows[-1]["redeem"].sort(key=lambda x: x["d"]); rows[-1]["events"].sort(key=lambda x: x["d"])
        # Interval funds with monthly units only: a fall in units over a month with a redemption window is the
        # redemption in that window (15th-25th); the exact day is not published anywhere we can reach.
        win = WINDOW_MONTHS.get(f.id)
        if win and units_m:
            ccy = "₸" if f.currency == "KZT" else "$" if f.currency == "USD" else f.currency
            for (m0, u0, _), (m1, u1, p1) in zip(units_m, units_m[1:]):
                gap = pd.Period(m1, "M") - pd.Period(m0, "M")
                du = u0 - u1
                if gap.n != 1 or int(m1[5:]) not in win or du < 0.1:
                    continue
                mon = MONTHS_GEN[int(m1[5:]) - 1]
                r = {"d": f"{m1}-25", "kind": "window_m", "units": round(du, 2), "units_before": round(u0, 2),
                     "share": du / u0, "flow": round(du * p1), "ccy": ccy, "when": f"15–25 {mon} {m1[:4]}",
                     "src": "отчёты УК, статистика ЦД"}
                rows[-1]["redeem"].append(r)
                rows[-1]["events"].append({"d": r["d"], "k": "redeem", "m": 1, "s": f"выкуп {_num_ru(100 * r['share'], 1)}%",
                    "t": f"Выкуп паёв в окне {r['when']}: {_num_ru(du, 2)} паёв ({_num_ru(100 * r['share'], 1)}% фонда), "
                         f"ушло около {_num_ru(r['flow'])} {ccy}"})
            rows[-1]["redeem"].sort(key=lambda x: x["d"]); rows[-1]["events"].sort(key=lambda x: x["d"])
        rows[-1]["flags"] += csd_units_check(f, rows[-1]["redeem"]) + report_rows_check(ctx, f, s)
        step = coarse_price_step(s)
        if step and report_prices(f.id):
            exact = set(with_ref_prices(ctx, f, s.iloc[0:0])["date"])  # the report month-ends
            for r in rows[-1]["ret"].values():
                if r:
                    r["e"] = coarse_error(step, exact, date.fromisoformat(r["from"]), s["date"].iloc[-1])
            for y in rows[-1]["cal"]:
                d1 = min(date(y["year"], 12, 31), s["date"].iloc[-1])
                y["e"] = coarse_error(step, exact, date(y["year"] - 1, 12, 31), d1)
        if len(s) >= 2:
            daily = s.set_index(pd.to_datetime(s["date"]))["unit_price"].asfreq("D").ffill()
            series[f.id] = {"s": daily.index[0].date().isoformat(), "p": [float(f"{v:.6g}") for v in daily.values],
                            "d": [[x["ex"], x["amount"]] for x in divs]}
            # Daily net assets in the fund's currency (the manager's own figures only), on the same calendar.
            na = pd.Series([_nav_in_ccy(ctx, f, r) if pd.notna(r["net_assets"]) else None for _, r in s.iterrows()],
                           index=pd.to_datetime(s["date"]), dtype=float)
            if na.notna().sum() >= 20:
                nd = na.asfreq("D").ffill(limit=7).reindex(daily.index)
                for d in glitch_days(f.id):  # a wrong published value: a gap, not the previous day's figure
                    if pd.Timestamp(d) in nd.index:
                        nd[pd.Timestamp(d)] = None
                series[f.id]["n"] = [None if pd.isna(v) else float(f"{v:.7g}") for v in nd.values]
                series[f.id]["nbad"] = nav_suspect_days(s)
        # Month-end values from the manager's reports (funds whose site gives only today's price): the card draws
        # them as points joined by a dashed line, then the daily prices actually saved - nothing in between.
        extra = s_ref[~s_ref["date"].isin(set(s["date"]))]
        if len(extra) >= 2 and f.id in series:
            series[f.id]["m"] = [[d.isoformat(), float(f"{p:.7g}")] for d, p in zip(extra["date"], extra["unit_price"])]
            series[f.id]["dp"] = [[d.isoformat(), float(p)] for d, p in zip(s["date"], s["unit_price"])]

    start = clean.window_start()
    rates = ctx.rates.loc[pd.Timestamp(start):].asfreq("D").ffill()
    base = db.read("base_rate")
    infl = inflation()
    return {
        "funds": rows,
        "series": series,
        "rates": {"s": rates.index[0].date().isoformat(), "USD": [round(v, 2) for v in rates["USD"]],
                  "EUR": [round(v, 2) for v in rates["EUR"]]},
        "base_rate": [[d, r] for d, r in zip(base["date"], base["rate"])],
        "cpi": cpi_levels(),
        "cpi_pub": cpi_published(),
        "inflation": infl,
        "nb_date": ctx.nb["report_date"].max() if not ctx.nb.empty else None,
        "nb_total": _nb_totals(ctx.nb),
    }


# Single days where the manager's published net assets are wrong by a little (under the 1% the suspect-day
# rule looks for): the unit count jumps and comes back to the 4th decimal the next day, the unit price moves
# as on the days around it. Checked 27.11.2026: the manager's page still shows these values; the Central
# Depository shows no unit operations in 11.2023 (11.2026 to be checked when its statistics come out).
# The day is left out of the net-assets chart and of daily client flows; period totals are not affected.
NAV_GLITCH_DAYS = {
    ("alatau_allem", "2023-11-21"): "СЧА на 21.11.2023 на сайте УК (10 460 221 $) завышена примерно на 6,3 тыс. $: "
        "за день СЧА +0,083% при росте цены пая на 0,023%, число паёв выросло на 6,45 и на следующий день вернулось "
        "к прежнему до четвёртого знака; по статистике Центрального депозитария операций с паями в ноябре 2023 года не было",
    ("alatau_allem", "2026-11-09"): "СЧА на 09.11.2026 на сайте УК (12 409 413 $) завышена примерно на 2,5 тыс. $: "
        "за день СЧА +0,032% при росте цены пая на 0,012%, число паёв выросло на 2,07 и на следующий день вернулось "
        "к прежнему до четвёртого знака; статистику Центрального депозитария за ноябрь 2026 года проверим, когда она выйдет",
}


def glitch_days(fund_id: str) -> list[str]:
    """Known wrong one-day net assets that could not be restored (see restore_nav)."""
    return sorted(d for (fid, d) in NAV_GLITCH_DAYS if fid == fund_id and (fid, d) not in NAV_RESTORED)


# Days whose net assets restore_nav replaced: (fund, day) -> (published, restored), filled by build().
NAV_RESTORED: dict[tuple[str, str], tuple[float, float]] = {}
NAV_WHY: dict[tuple[str, str], str] = {}  # the confirmation for a net-assets figure found copied from a neighbour
# Units the day before and the day after a wrong day may differ by this share and still count as the same.
RESTORE_UNITS_TOL = 1e-5


def stale_values(f: Fund, o: pd.DataFrame) -> dict[str, tuple[str, str]]:
    """Days on which the manager left one figure unchanged from a neighbouring day - the unit price or the net
    assets is an exact copy, to the last digit - so that the units (net assets / price) jump for that day and come
    back the next. Taken only when such a copy is rare for the fund (at most STALE_MAX_REPEATS days in its history,
    so that it is not the manager's habit, as BCC «Валютный» repeats its price over days off) and confirmed from
    outside the figures: the Central Depository shows no placement or redemption of units in that month, or the
    whole net-assets row is copied (in dollars and in tenge, though the NBRK rate changed).
    Returns day -> ('price' | 'nav', the confirmation in words)."""
    if len(o) < 3:
        return {}
    o = o.reset_index(drop=True)
    p, n = o["unit_price"], o["net_assets"]
    nk = o["net_assets_kzt"] if "net_assets_kzt" in o else pd.Series([None] * len(o))
    u = n / p
    repeats = {"price": int((p == p.shift(1)).sum()), "nav": int((n == n.shift(1)).sum())}
    ops, last = CSD_MONTHS.get(f.isin, (None, None))
    out = {}
    for i in range(1, len(o) - 1):
        if not (u[i - 1] > 0 and u[i] > 0 and u[i + 1] > 0):
            continue
        jump, back = u[i] / u[i - 1] - 1, u[i + 1] / u[i - 1] - 1
        if abs(jump) < STALE_MIN_JUMP or abs(back) > RESTORE_UNITS_TOL:
            continue
        same_p = p[i] in (p[i - 1], p[i + 1])
        same_n = n[i] in (n[i - 1], n[i + 1])
        if same_p == same_n:  # neither or both: no telling which is wrong
            continue
        field = "price" if same_p else "nav"
        if repeats[field] > STALE_MAX_REPEATS:
            continue
        month = o["date"][i].strftime("%Y-%m")
        why = None
        if ops is not None and last and month <= last and month not in ops:
            why = f"по статистике Центрального депозитария операций с паями в {o['date'][i]:%m.%Y} не было"
        elif field == "nav" and pd.notna(nk[i]) and nk[i] != n[i] and any(
                n[i] == n[j] and nk[i] == nk[j] for j in (i - 1, i + 1)):
            why = "строка СЧА скопирована целиком — и в долларах, и в тенге, хотя курс НБРК за день изменился"
        if why:
            out[o["date"][i].isoformat()] = (field, why)
    return out


# Wrong unit prices confirmed by hand, where the figures alone cannot tell the price from the net assets:
# (fund, day) -> the evidence. Restored like the copied prices (price = net assets / units).
PRICE_CONFIRMED = {
    ("bcc_val", "2024-01-18"): "сделки с паями на KASE (BCCI_cc) 18.01.2024 закрылись по 103,12 в прежнем номинале, "
                               "то есть 10,312 $ — как цена после исправления, а не как опубликованная (на 0,5% ниже); "
                               "проверено по графику KASE 02.12.2026",
}
# A one-day jump in units smaller than this is the managers' rounding (Standard), not a wrong figure.
STALE_MIN_JUMP = 1e-4
# A fund that repeats a figure more often than this does it by habit; a repeat there proves nothing.
STALE_MAX_REPEATS = 2
# Days whose unit price restore_nav replaced: (fund, day) -> (published, restored, why), filled by build().
PRICE_RESTORED: dict[tuple[str, str], tuple[float, float, str]] = {}


def restore_nav(f: Fund, s: pd.DataFrame) -> pd.DataFrame:
    """A day on which the manager published a wrong figure, worked out again. When the number of units (net assets
    / price) is the same the day before and the day after - nothing was issued or redeemed - the wrong figure
    follows from the other one and those units:
      - net assets = units x the day's price: the days the units check finds (nav_suspect_days, jumps over 1%,
        where the price lies on its neighbours' path), the ones found by hand (NAV_GLITCH_DAYS), and the days on
        which the net assets were left unchanged from a neighbouring day (stale_values);
      - price = net assets / units: the days on which the price was left unchanged (stale_values) and the wrong
        prices confirmed by hand (PRICE_CONFIRMED).
    A day whose neighbours disagree is left as it is."""
    o = s[s["net_assets"].notna() & s["unit_price"].notna()]
    stale = stale_values(f, o)
    stale.update({d: ("price", why) for (fid, d), why in PRICE_CONFIRMED.items() if fid == f.id})
    days = set(nav_suspect_days(o)) | {d for (fid, d) in NAV_GLITCH_DAYS if fid == f.id} | set(stale)
    imp = NAV_IMPRECISE.get(f.id, ("",))[0]
    if not days:
        return s
    s = s.copy()
    idx = list(o.index)
    for d in sorted(days):
        if d < imp:
            continue
        hit = [i for i in idx if s.at[i, "date"].isoformat() == d]
        if not hit or idx.index(hit[0]) in (0, len(idx) - 1):
            continue
        i = hit[0]
        prev, nxt = idx[idx.index(i) - 1], idx[idx.index(i) + 1]
        u0 = s.at[prev, "net_assets"] / s.at[prev, "unit_price"]
        u1 = s.at[nxt, "net_assets"] / s.at[nxt, "unit_price"]
        if abs(u1 / u0 - 1) > RESTORE_UNITS_TOL:
            continue
        if stale.get(d, ("nav",))[0] == "price":
            published = float(s.at[i, "unit_price"])
            restored = float(s.at[i, "net_assets"] / u0)
            s.at[i, "unit_price"] = restored
            PRICE_RESTORED[(f.id, d)] = (published, restored, stale[d][1])
            continue
        published = float(s.at[i, "net_assets"])
        restored = float(u0 * s.at[i, "unit_price"])
        if pd.notna(s.at[i, "net_assets_kzt"]):  # the manager's tenge figure, wrong by the same factor
            s.at[i, "net_assets_kzt"] = s.at[i, "net_assets_kzt"] * restored / published
        s.at[i, "net_assets"] = restored
        NAV_RESTORED[(f.id, d)] = (published, restored)
        if d in stale:
            NAV_WHY[(f.id, d)] = stale[d][1]
    return s
    s = s.copy()
    idx = list(o.index)
    for d in sorted(days):
        if d < imp:
            continue
        hit = [i for i in idx if s.at[i, "date"].isoformat() == d]
        if not hit or idx.index(hit[0]) in (0, len(idx) - 1):
            continue
        i = hit[0]
        prev, nxt = idx[idx.index(i) - 1], idx[idx.index(i) + 1]
        u0 = s.at[prev, "net_assets"] / s.at[prev, "unit_price"]
        u1 = s.at[nxt, "net_assets"] / s.at[nxt, "unit_price"]
        if abs(u1 / u0 - 1) > RESTORE_UNITS_TOL:
            continue
        published = float(s.at[i, "net_assets"])
        restored = float(u0 * s.at[i, "unit_price"])
        if pd.notna(s.at[i, "net_assets_kzt"]):  # the manager's tenge figure, wrong by the same factor
            s.at[i, "net_assets_kzt"] = s.at[i, "net_assets_kzt"] * restored / published
        s.at[i, "net_assets"] = restored
        NAV_RESTORED[(f.id, d)] = (published, restored)
    return s


# Funds whose daily net assets are known to be imprecise up to a date (checked against the manager's
# monthly reports): (first date of reliable figures, note for the card).
NAV_IMPRECISE: dict[str, tuple[str, str]] = {}
# TABYS was here to 10.2024 («СЧА расходится с отчётами до ±1,1%»): the dates of its chart, not its figures, were off
# (sources/forte.py, PRICE_SHIFTS and ASSETS_SHIFTS); with the dates put right its units hold to a millionth.


def nav_suspect_days(s: pd.DataFrame) -> list[str]:
    """Days where the number of units (net assets / price) jumps and comes back the next day.
    An interval fund cannot issue and cancel units overnight, so such a day means the published
    net assets or price is wrong; flows over a period that contains it are not shown."""
    o = s[s["net_assets"].notna() & s["unit_price"].notna()].reset_index(drop=True)
    if len(o) < 3:
        return []
    du = (o["net_assets"] / o["unit_price"]).pct_change()
    out = []
    for i in range(1, len(o) - 1):
        a, b = du.iloc[i], du.iloc[i + 1]
        if abs(a) > 0.01 and abs(b) > 0.01 and a * b < 0 and abs((1 + a) * (1 + b) - 1) < 0.3 * abs(a):
            out.append(o["date"].iloc[i].isoformat())
    return out


def _nb_totals(nb: pd.DataFrame) -> list:
    """Net assets of the covered funds per National Bank sheet, in tenge."""
    if nb.empty:
        return []
    covered = nb[nb["fund_id"].notna()]
    g = covered.groupby("report_date")["net_assets_kzt"].sum()
    return [[d, float(v)] for d, v in g.items()]
