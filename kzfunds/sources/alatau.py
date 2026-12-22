"""Alatau City Invest: a Next.js site. The daily history (historicalData:
date, costAmount, netAmount) arrives in the self.__next_f.push([1, "..."])
chunks of the page. Its Cloudflare rejects a browser User-Agent.

Since 08.12.2026 its Cloudflare asks requests from data centres abroad to tick
"Verify you are human", while a plain request from a home address in
Kazakhstan still gets the page. So the pages are downloaded on the user's
computer in Kazakhstan (tools/alatau_pages.ps1) and put on the branch
alatau-pages as <fund>.html(.gz); when the site refuses, the page is read
from there - the same page, as the site served it, with its whole history."""

from __future__ import annotations

import gzip
import json
import logging
import re
import subprocess
from functools import lru_cache
from pathlib import Path

from kzfunds import http
from kzfunds.sources import frame

logger = logging.getLogger("kzfunds.alatau")
PAGES_BRANCH = "alatau-pages"
_REPO = Path(__file__).resolve().parents[2]
_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.S)
_OBJ = re.compile(r'\{[^{}]*"costAmount"[^{}]*\}')


def parse(page: str):
    flight = "".join(json.loads(f'"{c}"') for c in _CHUNK.findall(page))
    rows = []
    for raw in _OBJ.findall(flight):
        o = json.loads(raw)
        rows.append(
            {"date": str(o.get("date", ""))[:10], "unit_price": o.get("costAmount"), "net_assets": o.get("netAmount")}
        )
    if not rows:
        raise ValueError("no historicalData on the page")
    return frame(rows).drop_duplicates("date", keep="last")


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(_REPO), *args], capture_output=True, timeout=120)


@lru_cache(maxsize=1)
def _branch() -> str | None:
    """The fetched pages branch (once a run), or None when there is none."""
    r = _git("fetch", "-q", "origin", f"{PAGES_BRANCH}:refs/remotes/origin/{PAGES_BRANCH}")
    return f"origin/{PAGES_BRANCH}" if r.returncode == 0 else None


def branch_page(slug: str) -> tuple[str, str] | None:
    """(page, when the page was put on the branch) for a fund, or None."""
    ref = _branch()
    if not ref:
        return None
    for name in (f"{slug}.html.gz", f"{slug}.html"):
        r = _git("show", f"{ref}:{name}")
        if r.returncode == 0:
            raw = gzip.decompress(r.stdout) if name.endswith(".gz") else r.stdout
            when = _git("log", "-1", "--format=%cI", ref, "--", name).stdout.decode().strip()
            return raw.decode("utf-8"), when
    return None


def fetch(fund):
    try:
        return parse(http.get_text(fund.ref, agent="curl"))
    except Exception as e:
        slug = fund.ref.rstrip("/").rsplit("/", 1)[-1]
        got = branch_page(slug)
        if not got:
            raise
        page, when = got
        df = parse(page)
        logger.warning("%s: site refused (%s); page from branch %s of %s, last day %s",
                       fund.id, str(e)[:80], PAGES_BRANCH, when, df["date"].max())
        return df
