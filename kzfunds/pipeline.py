"""One collection run: every fund's site, then the National Bank's file, the
NBRK rates and the KASE quotes. A fund that fails is recorded and skipped;
the run goes on."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import date

import pandas as pd

from kzfunds import clean, db, uk_reports
from kzfunds.funds import FUNDS
from kzfunds.sources import fetch as fetch_fund
from kzfunds.sources import alatau_news, benchmarks, cpi, dividends, kase, nationalbank, rates

logger = logging.getLogger("kzfunds.pipeline")


def collect_funds(run_id: str, fetched_at: str, funds=FUNDS) -> pd.DataFrame:
    results = []
    for fund in funds:
        rec = {"run_id": run_id, "fetched_at": fetched_at, "fund_id": fund.id, "status": "ok", "error": None,
               "raw_rows": 0, "kept_rows": 0, "dropped": "[]", "jumps": "[]", "fixed": "[]"}
        try:
            raw = fetch_fund(fund)
            cleaned = clean.clean(raw)
            db.upsert_nav(fund.id, cleaned.data, fetched_at)
            rec.update(
                raw_rows=len(raw),
                kept_rows=len(cleaned.data),
                dropped=json.dumps(cleaned.dropped, ensure_ascii=False),
                jumps=json.dumps(cleaned.jumps, ensure_ascii=False, default=str),
                fixed=json.dumps(cleaned.fixed, ensure_ascii=False),
            )
            if cleaned.data.empty:
                rec["status"] = "empty"
            logger.info("%-16s %5d rows (%d raw)", fund.id, len(cleaned.data), len(raw))
        except Exception as e:
            rec.update(status="error", error=f"{type(e).__name__}: {e}"[:500])
            logger.error("%-16s failed: %s", fund.id, rec["error"])
        results.append(rec)
    out = pd.DataFrame(results)
    db.append("runs", out)
    return out


def collect_reference(fetched_at: str, funds=FUNDS) -> None:
    try:
        nb = nationalbank.fetch()
        db.replace("nb_nav", nb.assign(report_date=nb["report_date"].astype(str)))
        logger.info("National Bank: %d rows, %d sheets", len(nb), nb["report_date"].nunique())
    except Exception as e:
        logger.error("National Bank file failed: %s", e)

    try:
        r = rates.fetch(clean.window_start(), date.today())
        db.upsert_rates(r)
        logger.info("NBRK rates: %d days", len(r))
    except Exception as e:
        logger.error("NBRK rates failed: %s", e)

    try:  # the API, or the site's tables and press releases when the API is down; merged with the held ones
        br = benchmarks.base_rate(clean.window_start())
        held = db.read("base_rate")
        merged = benchmarks.merge_decisions(held, br.astype({"date": str}))
        lost = sorted(set(held["date"].astype(str)) - set(merged["date"])) if not held.empty else []
        if lost:
            logger.info("Base rate: provisional dates replaced by official ones: %s", ", ".join(lost))
        db.replace("base_rate", merged)
        provisional = merged.loc[merged["source"] == "release", "date"].tolist()
        logger.info("Base rate: %d decisions read, %d held, last %s %.2f%%%s", len(br), len(merged),
                    merged["date"].iloc[-1], merged["rate"].iloc[-1],
                    f"; dated from press releases: {', '.join(provisional)}" if provisional else "")
    except Exception as e:
        logger.error("Base rate failed: %s", e)
    try:  # consumer prices, monthly, from the statistics bureau (inflation over any period)
        c = cpi.fetch()
        db.replace("cpi", c)
        logger.info("CPI: %d months, last %s", len(c), c["month"].max())
    except Exception as e:
        logger.error("CPI failed (kept the last one): %s", e)
    try:  # the National Bank's API; when it is down the annual inflation is the statistics bureau's (metrics.inflation)
        ind = benchmarks.indicators(clean.window_start())
        db.replace("indicators", ind.astype({"date": str}))
        logger.info("Indicators: %d days", len(ind))
    except Exception as e:
        db.replace("indicators", pd.DataFrame(columns=["date", "annualInflation"]))
        logger.error("Indicators failed (inflation from the statistics bureau instead): %s", e)

    old = db.read("dividends")
    try:
        kase_dv = dividends.fetch_kase(clean.window_start())
    except Exception as e:
        logger.error("Payout notices failed: %s", e)
        kase_dv = old[old["source"] == "KASE"] if not old.empty else pd.DataFrame()
    try:
        site_dv = dividends.fetch_sites()
    except Exception as e:  # keep the payouts read last time rather than lose them
        logger.error("Payout lists on manager sites failed: %s", e)
        site_dv = old[old["source"] != "KASE"] if not old.empty else pd.DataFrame()
    kase_dv = dividends.keep_old_notices(kase_dv, old)
    dv = pd.concat([kase_dv, site_dv], ignore_index=True)
    if not dv.empty:
        db.replace("dividends", dv)
    logger.info("Payouts: %d KASE notices, %d from manager sites", len(kase_dv), len(site_dv))

    quotes = [q | {"fetched_at": fetched_at} for f in funds if f.kase and (q := kase.fetch(f.kase))]
    db.append("quotes", pd.DataFrame(quotes))
    logger.info("KASE quotes: %d", len(quotes))


def run(funds=FUNDS) -> dict:
    run_id = uuid.uuid4().hex[:12]
    fetched_at = db.now()
    results = collect_funds(run_id, fetched_at, funds)
    collect_reference(fetched_at, funds)
    try:  # monthly net assets from the managers' reports (funds with no daily net assets)
        added = uk_reports.collect(fetched_at=fetched_at)
        logger.info("Managers' reports: %d new months", len(added))
    except Exception as e:
        logger.error("Managers' reports failed: %s", e)
    try:  # the balance of the scanned reports (Halyk, Standard): borrowing (REPO) line by line
        from kzfunds import scan_balance
        added = scan_balance.collect(fetched_at=fetched_at)
        logger.info("Scanned reports' balance: %d new rows", len(added))
    except Exception as e:
        logger.error("Scanned reports' balance failed: %s", e)
    try:  # Alatau City Invest's notices of extraordinary redemptions
        notices = alatau_news.collect(fetched_at)
        logger.info("Alatau redemption notices: %d new", len(notices))
    except Exception as e:
        logger.error("Alatau redemption notices failed: %s", e)
    return {"run_id": run_id, "ok": int((results["status"] == "ok").sum()), "total": len(results)}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    print(run())
