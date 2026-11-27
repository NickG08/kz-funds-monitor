"""Cleaning a fund's raw series and the data-quality flags that come out of it."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from kzfunds import config


@dataclass
class Cleaned:
    data: pd.DataFrame
    dropped: list[str] = field(default_factory=list)  # why each broken row went
    jumps: list[dict] = field(default_factory=list)
    fixed: list[dict] = field(default_factory=list)  # prices replaced, with the published value


def window_start(today: date | None = None) -> date:
    today = today or date.today()
    # A month extra so the 3-year return has a starting point.
    return today - timedelta(days=365 * config.HISTORY_YEARS + 31)


def clean(raw: pd.DataFrame, today: date | None = None) -> Cleaned:
    today = today or date.today()
    df = raw.copy()
    dropped: list[str] = []
    ancient = df["date"].map(lambda d: d is not None and not pd.isna(d) and d.year < 2000)
    dropped += [f"{d}: дата до 2000 г. (битая строка)" for d in df.loc[ancient, "date"]]
    # Rows before the window are not our concern - keep undated ones to report them.
    df = df[~ancient & (df["date"].isna() | (df["date"] >= window_start(today)))]

    bad_date = df["date"].isna()
    for _ in range(int(bad_date.sum())):
        dropped.append("строка без даты")
    df = df[~bad_date]

    future = df["date"] > today + timedelta(days=1)
    dropped += [f"{d}: дата в будущем" for d in df.loc[future, "date"]]
    df = df[~future]

    bad_price = df["unit_price"].isna() | (df["unit_price"] <= 0)
    dropped += [f"{d}: нет стоимости пая" for d in df.loc[bad_price, "date"]]
    df = df[~bad_price]

    df = df.sort_values("date").drop_duplicates("date", keep="last")
    df = df[df["date"] >= window_start(today)].reset_index(drop=True)

    df, fixed = fix_rounded(df)
    return Cleaned(df, dropped, find_jumps(df), fixed)


def fix_rounded(df: pd.DataFrame) -> tuple[pd.DataFrame, list[dict]]:
    """A unit price published as a whole number between precise neighbours is
    a rounded figure. When the units outstanding (net assets / price) are the
    same the day before and the day after, the true price is that day's net
    assets divided by those units - net assets carry far more digits, so even
    a rounded net assets figure gives the price to 1e-5."""
    if len(df) < 3:
        return df, []
    na = df["net_assets"] if df["net_assets"].notna().any() else df["net_assets_kzt"]
    p = df["unit_price"]
    fixed = []
    for i in range(1, len(df) - 1):
        v = p.iat[i]
        whole = abs(v - round(v)) < 1e-9 and v >= 10
        precise = all(abs(p.iat[j] - round(p.iat[j], 3)) > 1e-9 for j in (i - 1, i + 1))
        if not (whole and precise) or na.iloc[i - 1:i + 2].isna().any():
            continue
        u0, u2 = na.iat[i - 1] / p.iat[i - 1], na.iat[i + 1] / p.iat[i + 1]
        if abs(u0 / u2 - 1) > 1e-4:
            continue  # units changed around that day: the price cannot be rebuilt
        true = na.iat[i] / u0
        if abs(true / v - 1) < 1e-6 or abs(true / v - 1) > 0.02:
            continue
        fixed.append({"date": df["date"].iat[i].isoformat(), "from": float(v), "to": float(true)})
        df.loc[df.index[i], "unit_price"] = true
    return df, fixed


def find_jumps(df: pd.DataFrame, threshold: float | None = None) -> list[dict]:
    """Steps where the unit price moves by more than `threshold` at once."""
    threshold = config.JUMP_THRESHOLD if threshold is None else threshold
    if len(df) < 2:
        return []
    ratio = df["unit_price"] / df["unit_price"].shift(1)
    out = []
    for i in ratio.index[1:]:
        r = ratio[i]
        if pd.notna(r) and abs(r - 1) > threshold:
            out.append(
                {
                    "date": df.at[i, "date"],
                    "prev_date": df.at[i - 1, "date"],
                    "from": float(df.at[i - 1, "unit_price"]),
                    "to": float(df.at[i, "unit_price"]),
                    "ratio": float(r),
                    "kind": _jump_kind(df, i),
                }
            )
    return out


def _jump_kind(df: pd.DataFrame, i: int) -> str:
    """What the units outstanding (net assets / unit price) did across the jump:
    units moving the other way means a change of nominal (the fund is the same
    size); units flat means the money itself moved - a payout or a revaluation."""
    na = df["net_assets"] if df["net_assets"].notna().any() else df["net_assets_kzt"]
    if pd.isna(na.iloc[i]) or pd.isna(na.iloc[i - 1]):
        return "нет СЧА — не классифицирован"
    units_ratio = (na.iloc[i] / df.at[i, "unit_price"]) / (na.iloc[i - 1] / df.at[i - 1, "unit_price"])
    nav_ratio = na.iloc[i] / na.iloc[i - 1]
    if abs(nav_ratio - 1) < 0.05:
        return "смена номинала (СЧА не изменилась)"
    if abs(units_ratio - 1) < 0.01:
        return "паёв столько же, СЧА упала/выросла так же — выплата или переоценка"
    return "меняются и паи, и СЧА — проверить вручную"


def gaps(df: pd.DataFrame) -> dict:
    """Typical step between data points and the longest hole, in days."""
    if len(df) < 2:
        return {"step_days": None, "max_gap_days": None, "max_gap_from": None}
    d = pd.to_datetime(pd.Series(df["date"]))
    diff = d.diff().dt.days
    i = diff.idxmax()
    return {
        "step_days": float(diff.median()),
        "max_gap_days": int(diff.max()),
        "max_gap_from": df.at[i - 1, "date"],
    }
