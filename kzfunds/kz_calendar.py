"""Working days of Kazakhstan, 2019-2028: holidays by the law «О праздниках в Республике Казахстан» as it stood each
year, the days off it moves, and the government's transfers of days off. Collected 07.12.2026; 2028 added 20.12.2026
by the law as it stands, with the astronomical date of Kurban ait and no transfers yet (the Minister of Labour orders
them late in the year before, the Spiritual Administration publishes its calendar in October) - to be checked then.

A national or state holiday that falls on a Saturday or Sunday makes the next working day a day off (the law, art. 5);
the religious ones - Orthodox Christmas (7 January) and the first day of Kurban ait - are days off without a move.
The government (since 2024 the Minister of Labour) moves days off by its own act (Labour Code, art. 85 p. 3).

Changes of the list: 25 October (Republic Day) a day off again and 1 December (First President's Day) and 17 December
no longer days off from 2022; 30 August (Constitution Day) not a day off from 2026 (gov.kz list of 2026, updated
22.04.2026) and Constitution Day on 15 March from 2027.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

FIRST_YEAR, LAST_YEAR = 2019, 2028

# Kurban ait, its first day (Spiritual Administration of Muslims of Kazakhstan, calendar of 16.10.2026 for 2027: 16-18
# May; the date may move a day with the new moon); 2028 the Umm al-Qura date, until the Administration's calendar
KURBAN_AIT = {2019: date(2019, 8, 11), 2020: date(2020, 7, 31), 2021: date(2021, 7, 20), 2022: date(2022, 7, 9),
              2023: date(2023, 6, 28), 2024: date(2024, 6, 16), 2025: date(2025, 6, 6), 2026: date(2026, 5, 27),
              2027: date(2027, 5, 16), 2028: date(2028, 5, 5)}

# Transfers of days off: (day that becomes a working day, day that becomes a day off, act)
TRANSFERS = [
    (date(2019, 5, 4), date(2019, 5, 10), "постановление Правительства от 26.12.2018 № 888"),
    (date(2020, 1, 5), date(2020, 1, 3), "постановление Правительства от 01.11.2019 № 820"),
    (date(2020, 5, 11), date(2020, 5, 8), "постановление Правительства от 01.11.2019 № 820"),
    (date(2020, 12, 20), date(2020, 12, 18), "постановление Правительства от 01.11.2019 № 820"),
    (date(2021, 7, 3), date(2021, 7, 5), "постановление Правительства от 30.12.2020 № 930"),
    (date(2022, 3, 5), date(2022, 3, 7), "постановление Правительства от 06.10.2021 № 713 (ред. от 07.10.2022 № 796)"),
    (date(2022, 8, 27), date(2022, 8, 29), "постановление Правительства от 06.10.2021 № 713 (ред. от 07.10.2022 № 796)"),
    (date(2022, 10, 22), date(2022, 10, 24), "постановление Правительства от 06.10.2021 № 713 (ред. от 07.10.2022 № 796)"),
    (date(2023, 7, 1), date(2023, 7, 7), "постановление Правительства от 25.04.2023 № 326"),
    (date(2024, 5, 4), date(2024, 5, 8), "приказ Министра труда и социальной защиты от 17.04.2024 № 109"),
    (date(2025, 1, 5), date(2025, 1, 3), "приказ Министра труда и социальной защиты от 21.11.2024 № 436"),
]
# Proposed, not adopted yet: not applied (project of the Minister of Labour's order, public discussion to 21.12.2026)
DRAFT_TRANSFERS = [
    (date(2027, 7, 3), date(2027, 7, 5), "проект приказа «О переносе дней отдыха в 2027 году» (03.12.2026)"),
    (date(2027, 12, 11), date(2027, 12, 17), "проект приказа «О переносе дней отдыха в 2027 году» (03.12.2026)"),
]


def holidays(year: int) -> tuple[list[date], list[date]]:
    """(national and state holidays - moved when on a weekend, religious days off - not moved) of a year."""
    d = lambda m, day: date(year, m, day)
    moved = [d(1, 1), d(1, 2), d(3, 8), d(3, 21), d(3, 22), d(3, 23), d(5, 1), d(5, 7), d(5, 9), d(7, 6), d(12, 16)]
    if year < 2026:
        moved.append(d(8, 30))
    if year >= 2027:
        moved.append(d(3, 15))
    if year >= 2022:
        moved.append(d(10, 25))
    else:
        moved += [d(12, 1), d(12, 17)]
    fixed = [d(1, 7)] + ([KURBAN_AIT[year]] if year in KURBAN_AIT else [])
    return sorted(moved), fixed


@lru_cache(maxsize=None)
def days_off(year: int) -> frozenset[date]:
    """Days off of a year besides Saturdays and Sundays: the holidays and the days they move to, before the
    government's transfers (is_working_day applies those)."""
    moved, fixed = holidays(year)
    off = set(moved) | set(fixed)
    for h in moved:  # a holiday on a weekend: the next working day is off
        if h.weekday() >= 5:
            x = h + timedelta(days=1)
            while x.weekday() >= 5 or x in off:
                x += timedelta(days=1)
            off.add(x)
    return frozenset(off)


@lru_cache(maxsize=None)
def _transfers() -> tuple[frozenset[date], frozenset[date]]:
    return frozenset(w for w, _, _ in TRANSFERS), frozenset(o for _, o, _ in TRANSFERS)


def is_working_day(d: date) -> bool:
    if not FIRST_YEAR <= d.year <= LAST_YEAR:
        raise ValueError(f"no Kazakhstan calendar for {d.year} (kzfunds/kz_calendar.py covers {FIRST_YEAR}-{LAST_YEAR})")
    working, off = _transfers()
    if d in working:
        return True
    if d in off:
        return False
    return d.weekday() < 5 and d not in days_off(d.year)


def next_working_day(d: date) -> date:
    """The first working day after d."""
    d += timedelta(days=1)
    while not is_working_day(d):
        d += timedelta(days=1)
    return d


def prev_working_day(d: date) -> date:
    """The last working day before d."""
    d -= timedelta(days=1)
    while not is_working_day(d):
        d -= timedelta(days=1)
    return d
