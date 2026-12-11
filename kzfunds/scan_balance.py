"""The balance of a manager's monthly report that is a scan (Halyk Finance, ИК Standard): the regulator's form
«Стоимость и состав активов и обязательств, стоимость чистых активов инвестиционного фонда», read by OCR.

Tesseract gives each word with its place on the page, so a figure is put in the column it stands in («на конец
отчетного периода» or «на начало»); an empty cell stays empty. The lines are found by words that survive a scan's
noise (a ruling line through the first letters: «Ден жные средства»). A reading is taken only when it checks:
the asset lines add up to «Итого активы», the liability lines to «Итого обязательства», and assets - liabilities =
«Итого чистые активы», in both columns. Anything else is returned with what failed, for a reading by eye."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field

ASSET_LINES = ("cash", "metals", "deposits", "securities", "reverse_repo", "receivables", "derivatives_a",
               "intangibles", "fixed", "other_assets")
# lines the form lists under «Ценные бумаги»; Halyk adds them to the assets beside it, ИК Standard counts them in it
# (Standard-Еврооблигации 30.09.2026: «Ценные бумаги» 16 146 552,29 $ with units of funds 785 590,00 $)
SECURITY_PARTS = ("receipts", "fund_units", "capital_inv")
LIAB_LINES = ("unnamed_liab", "redeem", "dividends", "loans", "derivatives", "payables", "repo", "other_liab")

# The form's lines in order, as printed; a scanned label is matched to the most similar one (a scan loses and
# changes letters: «Тто `о активы», «Леб. торская задолженнобть»). None: a line the balance does not use (headers,
# the parts of «Ценные бумаги» and «Основные средства»), listed so that they are not taken for another line.
_FORM = [
    (None, "Активы"),
    ("cash", "Денежные средства и эквиваленты денежных средств"),
    ("metals", "Аффинированные драгоценные металлы"),
    ("deposits", "Вклады в банках"),
    ("securities", "Ценные бумаги"),
    (None, "в том числе"),
    (None, "государственные ценные бумаги Республики Казахстан"),
    (None, "ценные бумаги международных финансовых организаций"),
    (None, "негосударственные ценные бумаги иностранных эмитентов"),
    (None, "ценные бумаги иностранных государств"),
    (None, "негосударственные ценные бумаги эмитентов Республики Казахстан"),
    (None, "прочие ценные бумаги"),
    ("receipts", "Депозитарные расписки"),
    ("fund_units", "Паи паевых инвестиционных фондов"),
    ("capital_inv", "Инвестиции в капитал юридических лиц, не являющихся акционерными обществами"),
    ("reverse_repo", "Требования по операциям «обратное РЕПО»"),
    ("receivables", "Дебиторская задолженность"),
    ("derivatives_a", "Производные финансовые инструменты"),
    ("intangibles", "Нематериальные активы"),
    ("fixed", "Основные средства"),
    (None, "земельные участки"),
    (None, "здания и сооружения"),
    (None, "Прочие основные средства"),
    ("other_assets", "Прочие активы"),
    ("assets", "Итого активы"),
    # ИК Standard prints a figure on this heading row itself in some months, with no line of its own (Standard-
    # Еврооблигации 31.05.2025: 39 645,08 $; it is part of «Итого обязательства»)
    ("unnamed_liab", "Обязательства"),
    ("redeem", "Выкуп ценных бумаг инвестиционного фонда"),
    ("dividends", "Дивиденды к выплате"),
    ("loans", "Займы полученные"),
    ("derivatives", "Производные финансовые инструменты"),
    ("payables", "Кредиторская задолженность"),
    ("repo", "Обязательства по операциям «РЕПО»"),
    ("other_liab", "Прочие обязательства"),
    ("liab", "Итого обязательства"),
    ("nav", "Итого чистые активы"),
]
_NUM = re.compile(r"^-?\d[\d.,]*$")


@dataclass
class Reading:
    end: dict = field(default_factory=dict)      # line -> figure at the end of the period
    start: dict = field(default_factory=dict)    # line -> figure at the start (the month before's end)
    problems: list = field(default_factory=list)
    unit: str | None = None                      # «в тысячах казахстанских тенге», «в валюте фонда USD», ...

    @property
    def checked(self) -> bool:
        return not self.problems


def _ocr(img, numeric: bool, scale: float = 1.0, lang: str | None = None) -> str:
    """One cell of the table, as text (tesseract on the cell alone: a line of the form, or a figure). A figure is
    read enlarged: a poor scan's «11» is two thin strokes that tesseract takes for one at the scan's size."""
    import cv2

    if scale != 1.0:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    img = cv2.copyMakeBorder(img, 15, 15, 20, 20, cv2.BORDER_CONSTANT, value=255)
    with tempfile.NamedTemporaryFile(suffix=".png") as t:
        cv2.imwrite(t.name, img)
        cmd = ["tesseract", t.name, "-", "-l", lang or ("rus" if not numeric else "eng"), "--psm", "7" if numeric else "6"]
        if numeric:
            cmd += ["-c", "tessedit_char_whitelist=0123456789 ,.-"]
        return subprocess.run(cmd, capture_output=True, text=True,
                              env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout.strip()


def _column(img, rows: list[tuple[int, int]], numeric: bool, scale: float = 2.0) -> list[str]:
    """One column of the table read at once (one tesseract run instead of one per cell): the text of each row,
    from the words whose middle falls in the row."""
    import cv2

    a0, b0 = rows[0][0], rows[-1][1]
    part = img[a0:b0]
    if scale != 1.0:
        part = cv2.resize(part, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    part = cv2.copyMakeBorder(part, 20, 20, 25, 25, cv2.BORDER_CONSTANT, value=255)
    with tempfile.NamedTemporaryFile(suffix=".png") as t:
        cv2.imwrite(t.name, part)
        cmd = ["tesseract", t.name, "-", "-l", "eng" if numeric else "rus", "--psm", "4" if numeric else "6"]
        if numeric:
            cmd += ["-c", "tessedit_char_whitelist=0123456789 ,.-"]
        out = subprocess.run(cmd + ["tsv"], capture_output=True, text=True,
                             env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout
    texts = [[] for _ in rows]
    for ln in out.splitlines()[1:]:
        p = ln.split("\t")
        if len(p) != 12 or not p[11].strip():
            continue
        y = (int(p[7]) + int(p[9]) / 2 - 20) / scale + a0
        x = int(p[6])
        for j, (a, b) in enumerate(rows):
            if a - 3 <= y <= b + 3:
                texts[j].append((x, p[11].strip()))
                break
    return [" ".join(t for _, t in sorted(w)) for w in texts]


def _runs(mask_1d, min_len=1):
    """Centres of the runs of True in a 1-d array."""
    out, start = [], None
    for i, v in enumerate(list(mask_1d) + [False]):
        if v and start is None:
            start = i
        elif not v and start is not None:
            if i - start >= min_len:
                out.append((start + i - 1) / 2)
            start = None
    return out


def _grid(png: str):
    """The page with the table's ruling removed, the rows (y from, y to) and the x of the three rightmost vertical
    rules (label | end of period | start of period |)."""
    import cv2
    import numpy as np

    g = cv2.imread(png, cv2.IMREAD_GRAYSCALE)
    bw = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    H, W = bw.shape
    # a scan is turned by up to a degree (Halyk 01.12.2026: -0.76°): straighten it by the table's rules
    hm = cv2.morphologyEx(bw, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1)))
    n, lab, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(hm, np.ones((3, 15), np.uint8)))
    angs = []
    for i in range(1, n):
        if st[i][2] > 400:
            yy, xx = np.where(lab == i)
            angs.append(np.degrees(np.arctan(np.polyfit(xx, yy, 1)[0])))
    if angs:
        m = cv2.getRotationMatrix2D((W / 2, H / 2), float(np.median(angs)), 1.0)
        bw = cv2.warpAffine(bw, m, (W, H), flags=cv2.INTER_NEAREST, borderValue=0)
    # some scans draw the rules as a dotted halftone (Halyk 01.01-01.07.2026): join the dots before looking for them
    joined = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    hm = cv2.morphologyEx(joined, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (W // 12, 1)))
    vm = cv2.morphologyEx(joined, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 150)))  # longer than any digit «1»
    vm = cv2.dilate(vm, np.ones((1, 3), np.uint8))
    hm = cv2.dilate(hm, np.ones((3, 1), np.uint8))
    ys = _runs(hm.sum(axis=1) / 255 > W * 0.25)
    xs = []
    for x in _runs(vm.sum(axis=0) / 255 > H * 0.08):  # a doubled rule is one
        if not xs or x - xs[-1] > 20:
            xs.append(x)
    clean = 255 - cv2.subtract(bw, cv2.dilate(cv2.bitwise_or(hm, vm), np.ones((3, 3), np.uint8)))
    rows = [(int(a) + 3, int(b) - 2) for a, b in zip(ys, ys[1:]) if b - a > 18]
    if rows:  # the table's bottom rule can be lost in a scan: one more row of the usual height below the last one
        h = sorted(b - a for a, b in rows)[len(rows) // 2]
        rows.append((int(ys[-1]) + 3, min(H - 1, int(ys[-1]) + h + 3)))
    return clean, rows, sorted(xs)


def _figure(text: str) -> float | None:
    """A printed figure: «11 207 140», «16 146 552,29», «-» (none). Decimals are two digits after the last comma or
    point; any other comma or point is a misread gap between digit groups."""
    t = text.replace(" ", "").replace("\n", "").strip(",.")
    if t in ("-", "—", "–", "--"):
        return 0.0
    m = re.fullmatch(r"(-?[\d.,]*?\d)(?:[.,](\d{2}))?", t)
    if not m or not re.fullmatch(r"-?\d+", m.group(1).replace(".", "").replace(",", "")):
        return None
    return float(m.group(1).replace(".", "").replace(",", "") + ("." + m.group(2) if m.group(2) else ""))


def _letters(t: str) -> str:
    return re.sub(r"[^а-яё]", "", t.lower().replace("ё", "е"))


def _match(label: str, after: int) -> tuple[int, float]:
    """The form's line most like a scanned label, among the lines after the one matched before (the form's order
    is fixed): its index and the similarity."""
    from difflib import SequenceMatcher

    t = _letters(label)
    best = (-1, 0.0)
    for i in range(after + 1, len(_FORM)):
        r = SequenceMatcher(None, t, _letters(_FORM[i][1])).ratio()
        if r > best[1] + 1e-9:
            best = (i, r)
    return best


def _problems(d: dict, unit: str | None) -> list[str]:
    """What does not add up in one column; sets securities_all (with the parts Halyk lists beside it)."""
    miss = [k for k in ("assets", "liab", "nav") if not d.get(k)]
    if miss:
        return [f"не найдены {', '.join(miss)}"]
    out = []
    a = sum(d.get(k, 0) for k in ASSET_LINES)
    lb = sum(d.get(k, 0) for k in LIAB_LINES)
    tol = 0.6 if unit == "usd" else 1.0
    extra = sum(d.get(k, 0) for k in SECURITY_PARTS)
    d["securities_all"] = d.get("securities", 0)
    if extra and abs(a + extra - d["assets"]) <= tol:
        a += extra
        d["securities_all"] += extra
    if abs(a - d["assets"]) > tol:
        out.append(f"строки активов {a:,.2f} ≠ итог {d['assets']:,.2f}")
    if abs(lb - d["liab"]) > tol:
        out.append(f"строки обязательств {lb:,.2f} ≠ итог {d['liab']:,.2f}")
    if abs(d["assets"] - d["liab"] - d["nav"]) > tol:
        out.append("активы − обязательства ≠ СЧА")
    return out


def _repair(d: dict, col: str, imgs: dict, unit: str | None) -> None:
    """A column that does not add up: each of its figures read again (enlarged 3 and 1 times, as Russian text) and
    the readings combined until the column adds up in all three checks; the column is left as read otherwise. The
    three checks are independent, so a combination that passes them is the printed one."""
    from itertools import product

    keys = [k for (c, k) in imgs if c == col]
    alts = {}
    for k in keys:
        vals = [d[k]]
        for sc, lang in ((3.0, "eng"), (1.0, "eng"), (3.0, "rus")):
            v = _figure(_ocr(imgs[(col, k)], True, sc, lang))
            if v is not None and v not in vals:
                vals.append(v)
        if len(vals) > 1:
            alts[k] = vals
    if not alts or len(alts) > 8:
        return
    ks = list(alts)
    for combo in product(*(alts[k] for k in ks)):
        t = dict(d, **dict(zip(ks, combo)))
        if not _problems(t, unit):
            d.update(t)
            return


def read_page(png: str) -> Reading | None:
    clean, rows, xs = _grid(png)
    if len(rows) < 15 or len(xs) < 3:
        return None
    # the two figure columns: the rightmost pair of neighbouring cells both wide enough for a figure (a page edge
    # or a margin rule makes a narrow one)
    trip = [t for t in zip(xs, xs[1:], xs[2:]) if t[1] - t[0] > 250 and t[2] - t[1] > 250]
    if not trip:
        return None
    c1, c2, c3 = trip[-1]
    labels = _column(clean[:, : int(c1) - 3], rows, False, 1.0)  # one run for the labels; the figures cell by cell
    cells = [(labels[j], clean[a:b, int(c1) + 4: int(c2) - 1], clean[a:b, int(c2) + 4: int(c3) - 1])
             for j, (a, b) in enumerate(rows)]
    # a figure printed low can sit on the row's bottom rule (Halyk 01.04.2026, «Итого чистые активы»): the same cells
    # taken a little lower, for a figure that does not read in its row
    low = [(clean[a + 8:b + 16, int(c1) + 4: int(c2) - 1], clean[a + 8:b + 16, int(c2) + 4: int(c3) - 1]) for a, b in rows]
    r = Reading()
    import cv2

    top = cv2.imread(png, cv2.IMREAD_GRAYSCALE)[: rows[0][0]]
    head = _ocr(top, False).lower()
    r.unit = ("thousand_kzt" if "тысяч" in head else "usd" if re.search(r"usd|доллар|валюте", head) else
              "kzt" if "тенге" in head else None)
    pos = -1
    imgs, unread = {}, {}
    liab_i = next(i for i, x in enumerate(_FORM) if x[0] == "liab")
    for j, (label, e_img, s_img) in enumerate(cells):
        if pos == liab_i:  # the row after «Итого обязательства» is «Итого чистые активы» (a stamp can cover it)
            i, sim = liab_i + 1, 1.0
        elif len(_letters(label)) < 4:
            continue
        else:
            i, sim = _match(label, pos)
        if sim < 0.6:
            continue
        pos = i
        k = _FORM[i][0]
        if k is None:
            continue
        for col, d, img, img2 in (("end", r.end, e_img, low[j][0]), ("start", r.start, s_img, low[j][1])):
            txt = _ocr(img, True, 2.0) if (img < 128).sum() > 30 else ""
            if not txt and k in ("assets", "liab", "nav") and (img2 < 128).sum() > 30:
                txt, img = _ocr(img2, True, 2.0), img2
            v = _figure(txt) if txt else 0.0
            if txt:
                imgs[(col, k)] = img
            if v is None:
                v = 0.0
                unread[(col, k)] = txt
            d[k] = v
        if k == "nav":
            break
    if "assets" not in r.end:
        return None
    for col, d in (("end", r.end), ("start", r.start)):
        if _problems(d, r.unit):
            _repair(d, col, imgs, r.unit)
        for (c, k), txt in unread.items():
            if c == col and _problems(d, r.unit):
                r.problems.append(f"«{k}»: не прочитано «{txt}»")
    for col, d in (("на конец", r.end), ("на начало", r.start)):
        r.problems += [f"{col}: {p}" for p in _problems(d, r.unit)]
    return r


def read_pdf(pdf: str, dpis=(300, 400)) -> Reading | None:
    """The balance page of the report (the page with the form's table), read and checked; read again at another
    resolution while it does not check (a digit misread at one is usually right at another)."""
    best = None
    for dpi in dpis:
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["pdftoppm", "-r", str(dpi), "-gray", "-png", pdf, f"{d}/p"], check=True, capture_output=True)
            for png in sorted(f for f in os.listdir(d) if f.endswith(".png")):
                r = read_page(f"{d}/{png}")
                if r is None:
                    continue
                if r.checked:
                    return r
                if best is None or len(r.problems) < len(best.problems):
                    best = r
    return best


# ---------- the monthly loader ----------
# The managers keep only some of their old reports linked, under names that changed over the years, so a report is
# looked for by every name it has had (found 11.12.2026 by the links of the funds' pages in all languages and by
# search engines' copies of the files):
#   Halyk:    downloads/files/pif-docs/reports/report_01MMYYYY<new>.pdf (the fund's page now),
#             downloads/files/pif-docs/report_01MMYYYY<old>.pdf (08-11.2026),
#             download/files/pif-reports/report_01MMYYYY<old>.pdf (04.2024-07.2026), .../report_01MMYY<old>.pdf (before)
#   Standard: the links of the fund's page and of /dokumenty/ (IPIF_01_12_2026.pdf), and the numbered files
#             Funds/Standard-Evroobligacii/NN-Otchet-po-fondu-na-01MMYY-<anything>.pdf (found by search; their tail
#             changed from month to month: IPIF010924, ipif_010125, ipif3, ipif6, IPIF_Evroobligacii_na_01042024)
HALYK = "https://halykfinance.kz/"
HALYK_NAMES = {  # fund: (suffix now, suffix before)
    "halyk_val": ("", ""), "halyk_bal": ("_balance50-50", "_balance"), "halyk_persp": ("_global_aqcii", "_perspective"),
    "halyk_global": ("_bolashaq", "_global"), "halyk_kzbonds": ("_KZbonds", "_tenge"),
}
STANDARD = "https://stdi.kz/"
STANDARD_FUNDS = {"std_euro": (r"Standard-Evroobligacii|IPIF_Evroobligacii|/IPIF_\d", "ipif-standard-evroobligatsii/")}
SCAN_FUNDS = tuple(HALYK_NAMES) + tuple(STANDARD_FUNDS)
# the unit when the line above the table («в тысячах казахстанских тенге», «в валюте фонда USD») does not read
DEFAULT_UNIT = {**dict.fromkeys(HALYK_NAMES, "thousand_kzt"), "std_euro": "usd"}


def halyk_urls(fund_id: str, month: str) -> list[str]:
    """The names a Halyk report «на 01.MM.YYYY» has had."""
    new, old = HALYK_NAMES[fund_id]
    d8 = month[8:10] + month[5:7] + month[:4]
    d6 = d8[:4] + d8[6:]
    return [HALYK + f"downloads/files/pif-docs/reports/report_{d8}{new}.pdf",
            HALYK + f"downloads/files/pif-docs/report_{d8}{old}.pdf",
            HALYK + f"download/files/pif-reports/report_{d8}{old}.pdf",
            HALYK + f"download/files/pif-reports/report_{d6}{old}.pdf"]


def _date_of(url: str) -> str | None:
    """The report's date from its file name: 01122026, 01_12_2026, 011224, «ot_1_oktyabrya_2026g», «na-010326»."""
    from urllib.parse import unquote

    n = unquote(url.rsplit("/", 1)[-1])
    months = ["yanvarya", "fevralya", "marta", "aprelya", "maya", "iyunya", "iyulya", "avgusta", "sentyabrya",
              "oktyabrya", "noyabrya", "dekabrya"]
    m = re.search(r"ot_1_([a-z]+)_(20\d\d)", n)
    if m and m.group(1) in months:
        return f"{m.group(2)}-{months.index(m.group(1)) + 1:02d}-01"
    m = re.search(r"na-01(\d\d)(\d\d)(?!\d)", n) or re.search(r"(?<!\d)01[_.]?(\d\d)[_.]?(20\d\d|\d\d)(?!\d)", n)
    if m:
        y = m.group(2) if len(m.group(2)) == 4 else "20" + m.group(2)
        return f"{y}-{m.group(1)}-01" if 1 <= int(m.group(1)) <= 12 else None
    return None


def standard_urls(fund_id: str) -> list[str]:
    """The reports linked from the fund's page and from /dokumenty/ (all languages)."""
    from kzfunds import http

    pat, page = STANDARD_FUNDS[fund_id]
    out = []
    for u in (STANDARD + page, STANDARD + "en/" + page, STANDARD + "dokumenty/"):
        try:
            t = http.get_text(u)
        except Exception:
            continue
        for h in re.findall(r'href="([^"]+\.pdf)"', t):
            h = h if h.startswith("http") else STANDARD + h.lstrip("/")
            if re.search(pat, h) and re.search(r"[Oo]tchet|IPIF", h) and _date_of(h) and h not in out:
                out.append(h)
    return out


def balance_row(fund_id: str, report_date: str, r: Reading, source: str, column: str = "end") -> dict:
    d = r.end if column == "end" else r.start
    return {"fund_id": fund_id, "report_date": report_date, "unit": r.unit,
            **{k: d.get(k, 0.0) for k in ("cash", "securities_all", "assets", "unnamed_liab", "redeem", "dividends",
                                          "loans", "derivatives", "payables", "repo", "other_liab", "liab", "nav")},
            "source": source + ("" if column == "end" else " (графа «на начало»)")}


def collect(fund_ids=SCAN_FUNDS, months: int = 3, fetched_at: str | None = None) -> pd.DataFrame:
    """The reports of the last `months` months not yet held: downloaded, kept in DATA_DIR/uk_scans, read; a reading
    that checks is added to the table uk_balance (and the month before from its «на начало» column, when that month
    is missing); one that does not check goes to uk_balance_failed with what failed, for a reading by eye."""
    import pandas as pd
    from datetime import date

    from kzfunds import config, db, http

    fetched_at = fetched_at or db.now()
    have = held()
    folder = config.DATA_DIR / "uk_scans"
    folder.mkdir(exist_ok=True)
    first = date.today().replace(day=1)
    want = [(pd.Period(first, "M") - i).start_time.date().isoformat() for i in range(months)]
    rows, failed = [], []
    for fid in fund_ids:
        cands = []
        if fid in HALYK_NAMES:
            cands = [(m, u) for m in want if (fid, m) not in have for u in halyk_urls(fid, m)]
        else:
            cands = [(_date_of(u), u) for u in standard_urls(fid)]
            cands = [(m, u) for m, u in cands if m in want and (fid, m) not in have]
        done = set()
        for m, u in cands:
            if m in done:
                continue
            try:
                resp = http.get(u, attempts=1)
            except Exception:
                continue
            if not resp.content.startswith(b"%PDF"):
                continue
            path = folder / f"{fid}_{m}.pdf"
            path.write_bytes(resp.content)
            r = read_pdf(str(path))
            done.add(m)
            if r is not None and r.unit is None:  # the header not read: the fund's own unit (checked on 2024-2026)
                r.unit = DEFAULT_UNIT.get(fid)
            if r is not None and r.checked:
                rows.append(balance_row(fid, m, r, u) | {"fetched_at": fetched_at})
                prev = (pd.Period(m, "M") - 1).start_time.date().isoformat()
                if (fid, prev) not in have:
                    rows.append(balance_row(fid, prev, r, u, "start") | {"fetched_at": fetched_at})
                else:  # the month before as held against this report's «на начало»: a manager can correct a report
                    old = held_rows().get((fid, prev))
                    new = balance_row(fid, prev, r, u, "start")
                    diff = [k for k in ("repo", "payables", "liab", "nav") if old is not None and
                            abs(float(old.get(k) or 0) - float(new[k] or 0)) > (0.6 if r.unit == "usd" else 1.0)]
                    if diff:
                        failed.append({"fund_id": fid, "report_date": prev, "source": u, "file": str(path),
                                       "problems": "графа «на начало» отчёта на " + m + " расходится с сохранённым: "
                                                   + ", ".join(f"{k} {old.get(k)} → {new[k]}" for k in diff),
                                       "fetched_at": fetched_at})
            else:
                failed.append({"fund_id": fid, "report_date": m, "source": u, "file": str(path),
                               "problems": "; ".join(r.problems) if r else "нет таблицы", "fetched_at": fetched_at})
    out = pd.DataFrame(rows)
    if not out.empty:
        db.append("uk_balance", out)
    if failed:
        db.append("uk_balance_failed", pd.DataFrame(failed))
    return out


def held_rows() -> dict:
    """(fund, report date) -> the held reading (the file wins over the loader's table)."""
    import pandas as pd
    from pathlib import Path

    from kzfunds import db

    parts = []
    p = Path(__file__).with_name("uk_balance.csv")
    if p.exists():
        parts.append(pd.read_csv(p, comment="#"))
    t = db.read("uk_balance")
    if not t.empty:
        parts.append(t)
    if not parts:
        return {}
    df = pd.concat(parts, ignore_index=True).drop_duplicates(["fund_id", "report_date"])
    return {(r["fund_id"], str(r["report_date"])): r for r in df.to_dict("records")}


def held() -> set:
    """(fund, report date) already held: the file of readings checked by hand and the loader's table."""
    import pandas as pd
    from pathlib import Path

    from kzfunds import db

    out = set()
    p = Path(__file__).with_name("uk_balance.csv")
    if p.exists():
        f = pd.read_csv(p, comment="#")
        out |= set(zip(f["fund_id"], f["report_date"].astype(str)))
    t = db.read("uk_balance")
    if not t.empty:
        out |= set(zip(t["fund_id"], t["report_date"].astype(str)))
    return out
