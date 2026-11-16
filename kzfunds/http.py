"""HTTP with the right User-Agent per site and a few retries.

The managers' sites sit behind different protections: Freedom's Cloudflare
answers 403 to curl's User-Agent, while Alatau's answers 403 to a browser's.
Each source therefore names the agent it needs.
"""

from __future__ import annotations

import logging
import os
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import certifi
import requests

from kzfunds import config

logger = logging.getLogger("kzfunds.http")

AGENTS = {
    "browser": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "curl": "curl/8.5.0",
}


# Sites that send their certificate without the intermediate one. Browsers
# fetch the missing link themselves; requests does not, so the intermediate
# ships with the code and is added to the trusted set for these hosts only.
# Verification stays on.
CERTS_DIR = Path(__file__).with_name("certs")
EXTRA_INTERMEDIATES = {"stdi.kz": "gogetssl_rsa_dv_ssl_ca2.pem"}


@lru_cache(maxsize=None)
def _bundle_with(intermediate: str) -> str:
    base = os.getenv("REQUESTS_CA_BUNDLE") or certifi.where()
    out = config.DATA_DIR / f"ca-bundle+{intermediate}"
    out.write_text(Path(base).read_text() + "\n" + (CERTS_DIR / intermediate).read_text())
    return str(out)


def _verify_for(url: str):
    host = urlsplit(url).hostname or ""
    for domain, pem in EXTRA_INTERMEDIATES.items():
        if host == domain or host.endswith("." + domain):
            return _bundle_with(pem)
    return True


def get(url: str, agent: str = "browser", attempts: int = 3, **kwargs) -> requests.Response:
    kwargs.setdefault("verify", _verify_for(url))
    headers = {"User-Agent": AGENTS[agent], "Accept-Language": "ru"}
    headers.update(kwargs.pop("headers", {}))
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            r = requests.get(url, headers=headers, timeout=config.REQUEST_TIMEOUT, **kwargs)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            last = e
            logger.warning("GET %s failed (%s), attempt %d/%d", url, e, attempt + 1, attempts)
            time.sleep(1.5 * (attempt + 1))
    raise last  # type: ignore[misc]


def get_text(url: str, agent: str = "browser") -> str:
    r = get(url, agent)
    r.encoding = r.encoding if r.encoding and r.encoding.lower() != "iso-8859-1" else "utf-8"
    return r.text


def post_json(url: str, payload: dict, agent: str = "browser") -> requests.Response:
    headers = {"User-Agent": AGENTS[agent], "Content-Type": "application/json"}
    r = requests.post(url, json=payload, headers=headers, timeout=config.REQUEST_TIMEOUT)
    r.raise_for_status()
    return r
