"""Coverage report: for every fund, what history we have, where the holes
are, what was thrown away, and how our net assets compare with the
National Bank's latest monthly figure."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd

from kzfunds import clean, config, db
from kzfunds.funds import FUNDS


def _rate_lookup() -> pd.DataFrame:
    r = db.read("rates")
    if r.empty:
        return r
    r["date"] = pd.to_datetime(r["date"])
    return r.sort_values("date")


def _kzt(row: pd.Series, currency: str, rates_df: pd.DataFrame) -> float | None:
    if pd.notna(row.get("net_assets_kzt")):
        return float(row["net_assets_kzt"])
    if pd.isna(row.get("net_assets")):
        return None
    if currency == "KZT":
        return float(row["net_assets"])
    if rates_df.empty or currency not in rates_df:
        return None
    past = rates_df[rates_df["date"] <= pd.Timestamp(row["date"])]
    return float(row["net_assets"]) * float(past[currency].iloc[-1]) if not past.empty else None


def build(today: date | None = None) -> pd.DataFrame:
    today = today or date.today()
    nav = db.load_nav()
    runs = db.read("runs")
    last_run = runs[runs["run_id"] == runs["run_id"].iloc[-1]].set_index("fund_id") if not runs.empty else None
    nb = db.read("nb_nav")
    rates_df = _rate_lookup()
    start = clean.window_start(today)

    rows = []
    for f in FUNDS:
        s = nav[(nav["fund_id"] == f.id) & (nav["date"] >= start)].sort_values("date").reset_index(drop=True)
        run = last_run.loc[f.id] if last_run is not None and f.id in last_run.index else None
        g = clean.gaps(s)
        rec = {
            "fund_id": f.id,
            "fund": f.name,
            "manager": f.manager,
            "ccy": f.currency,
            "source": f.source,
            "status": run["status"] if run is not None else "—",
            "error": run["error"] if run is not None else None,
            "first": s["date"].iloc[0] if len(s) else None,
            "last": s["date"].iloc[-1] if len(s) else None,
            "points": len(s),
            "has_nav": bool(s["net_assets"].notna().any() or s["net_assets_kzt"].notna().any()) if len(s) else False,
            **g,
            "dropped": json.loads(run["dropped"]) if run is not None else [],
            # a failed collection stores no jumps: then they come from the stored history (Alatau behind Cloudflare
            # lost its explained 24% drop of 21.06.2024 this way)
            "jumps": (json.loads(run["jumps"]) if run is not None and run["status"] == "ok"
                      else json.loads(json.dumps(clean.find_jumps(s), default=str))),
            "fixed": json.loads(run["fixed"]) if run is not None and isinstance(run.get("fixed"), str) else [],
            "unit_price": float(s["unit_price"].iloc[-1]) if len(s) else None,
        }
        rec["stale_days"] = (today - rec["last"]).days if rec["last"] else None

        # National Bank: latest monthly sheet vs our figure at or before that date.
        fnb = nb[nb["fund_id"] == f.id] if not nb.empty else pd.DataFrame()
        if not fnb.empty:
            latest = fnb.sort_values("report_date").iloc[-1]
            rec["nb_date"] = latest["report_date"]
            rec["nb_kzt"] = latest["net_assets_kzt"]
            # "на 01.10" is the state at the start of 1 October: compare with 30 September.
            ours = s[s["date"] < date.fromisoformat(latest["report_date"])]
            ours = ours[ours["net_assets"].notna() | ours["net_assets_kzt"].notna()]
            if not ours.empty:
                o = ours.iloc[-1]
                rec["our_date"] = o["date"]
                rec["our_kzt"] = _kzt(o, f.currency, rates_df)
                if rec["our_kzt"] and rec["nb_kzt"]:
                    rec["nb_diff"] = rec["our_kzt"] / rec["nb_kzt"] - 1
        rows.append(rec)
    return pd.DataFrame(rows)


def _fmt_money(v) -> str:
    if v is None or pd.isna(v):
        return "—"
    return f"{v / 1e6:,.0f}".replace(",", " ")


def flags(r: pd.Series) -> list[str]:
    out = []
    if r["status"] != "ok":
        out.append("ошибка сбора" if r["status"] == "error" else "нет данных")
    if pd.notna(r["stale_days"]) and r["stale_days"] > config.STALE_DAYS:
        out.append(f"устарело ({int(r['stale_days'])} дн.)")
    if r["jumps"]:
        out.append(f"скачки: {len(r['jumps'])}")
    if r["dropped"]:
        out.append(f"битые строки: {len(r['dropped'])}")
    d = r.get("nb_diff")
    if d is not None and pd.notna(d) and abs(d) > config.NB_TOLERANCE:
        out.append(f"расхождение с НБ {d:+.1%}")
    if r["points"] and not r["has_nav"]:
        out.append("нет СЧА")
    return out


def to_markdown(df: pd.DataFrame, today: date | None = None) -> str:
    today = today or date.today()
    lines = [
        f"# Покрытие данных ПИФ — {today:%d.%m.%Y}",
        "",
        f"Окно: {config.HISTORY_YEARS} года (+1 мес. для расчёта доходности), с {clean.window_start(today):%d.%m.%Y}.",
        "",
        "| Фонд | УК | Вал. | Первая | Последняя | Точек | Шаг, дн. | Макс. пропуск | СЧА | Флаги |",
        "|---|---|---|---|---|---:|---:|---|---|---|",
    ]
    for _, r in df.iterrows():
        gap = f"{int(r['max_gap_days'])} дн. с {r['max_gap_from']:%d.%m.%Y}" if pd.notna(r["max_gap_days"]) else "—"
        step = f"{r['step_days']:g}" if pd.notna(r["step_days"]) else "—"
        lines.append(
            f"| {r['fund']} | {r['manager']} | {r['ccy']} | {r['first'] or '—'} | {r['last'] or '—'} | "
            f"{r['points']} | {step} | {gap} | {'да' if r['has_nav'] else 'нет'} | {'; '.join(flags(r)) or 'ok'} |"
        )

    lines += ["", "## Сверка СЧА с Нацбанком (последний лист файла), млн тг", "",
              "| Фонд | Лист НБ | НБ | Наша дата | Наши | Разница |", "|---|---|---:|---|---:|---:|"]
    for _, r in df.iterrows():
        if pd.isna(r.get("nb_date")):
            continue
        diff = r.get("nb_diff")
        lines.append(
            f"| {r['fund']} | {r['nb_date']} | {_fmt_money(r.get('nb_kzt'))} | {r.get('our_date') if pd.notna(r.get('our_date')) else '—'} | "
            f"{_fmt_money(r.get('our_kzt'))} | {'—' if diff is None or pd.isna(diff) else f'{diff:+.1%}'} |"
        )

    details = []
    for _, r in df.iterrows():
        if isinstance(r["error"], str) and r["error"]:
            details.append(f"- **{r['fund']}** — ошибка: `{r['error']}`")
        for j in r["jumps"]:
            details.append(
                f"- **{r['fund']}** — скачок {j['prev_date']} → {j['date']}: {j['from']:g} → {j['to']:g} "
                f"(×{j['ratio']:.3f}); {j.get('kind', '')}"
            )
        for d in r["dropped"]:
            details.append(f"- **{r['fund']}** — отброшена строка: {d}")
        for x in r.get("fixed") or []:
            details.append(f"- **{r['fund']}** — цена {x['date']} исправлена: {x['from']:g} → {x['to']:.6f} (СЧА ÷ паи)")
    if details:
        lines += ["", "## Детали", ""] + details
    return "\n".join(lines) + "\n"


def write(today: date | None = None) -> str:
    df = build(today)
    md = to_markdown(df, today)
    (config.DATA_DIR / "coverage.md").write_text(md, encoding="utf-8")
    df.drop(columns=["dropped", "jumps", "fixed"]).to_csv(config.DATA_DIR / "coverage.csv", index=False, encoding="utf-8-sig")
    return md


if __name__ == "__main__":
    print(write())
