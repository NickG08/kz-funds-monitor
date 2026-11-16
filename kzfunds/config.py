"""Settings, read from the environment (.env)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
# /data on Amvera (persistenceMount); ./data_funds locally so the bond
# monitor's ./data stays untouched.
DATA_DIR = Path(os.getenv("KZFUNDS_DATA_DIR", BASE_DIR / "data_funds"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_URL = os.getenv("KZFUNDS_DB_URL", f"sqlite:///{DATA_DIR / 'kzfunds.db'}")

# How far back the history is kept and shown.
HISTORY_YEARS = int(os.getenv("KZFUNDS_HISTORY_YEARS", "3"))

REQUEST_TIMEOUT = int(os.getenv("KZFUNDS_REQUEST_TIMEOUT", "60"))

# A unit price that moves more than this in one step (in either direction)
# is flagged as a jump: a change of nominal, a broken row or a real crash.
JUMP_THRESHOLD = float(os.getenv("KZFUNDS_JUMP_THRESHOLD", "0.15"))

# Data older than this many days is flagged as stale.
STALE_DAYS = int(os.getenv("KZFUNDS_STALE_DAYS", "7"))

# Net assets that differ from the National Bank's monthly figure by more
# than this share are flagged.
NB_TOLERANCE = float(os.getenv("KZFUNDS_NB_TOLERANCE", "0.03"))
