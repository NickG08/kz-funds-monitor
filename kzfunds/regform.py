"""Parse the regulator's monthly fund report form (Приложение 2 к постановлению № 259) and the
BCC/Forte variant ('Отчет по активам инвестиционного фонда'): 'Итого активы', 'Итого обязательства',
'Итого чистые активы' for the end and the start of the month, and 'Количество паев ... в обращении'.
Works on pdftotext -layout output and on OCR text.

Two columns sit side by side and thousands are separated by spaces, so '24 116 874 23 423 118' can be
split several ways. In layout text the columns are separated by 2+ spaces; in OCR text we try every
cut and keep the one where, in both columns, assets - liabilities = net assets. A reading that passes
this check is marked checked=True."""
import itertools
import re

NBSP = " "
NUM = r"[0-9][0-9 .,]*[0-9]|[0-9]"


def _num(x):
    x = x.strip()
    if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", x):          # 61,231  (comma thousands)
        return float(x.replace(",", ""))
    return float(x.replace(" ", "").replace(",", "."))


def _row(text, label):
    m = re.search(label + r"([^\n]*)", text, re.I)
    if not m:
        return None
    rest = m.group(1).replace(NBSP, " ")
    fields = [f.strip(" :|[]{}!'`.;") for f in re.split(r"\s{2,}|\t", rest)]
    nums = [f for f in fields if re.fullmatch(r"-?\d{1,3}(?:[ ,]\d{3})*(?:[.,]\d+)?", f or "")]
    if len(nums) >= 2:
        return "\t".join(nums[-2:])
    m2 = re.search("(" + NUM + ")", rest)
    return m2.group(1) if m2 else None


def _splits(raw):
    raw = raw.replace(NBSP, " ").strip()
    if "\t" in raw:
        a, b = raw.split("\t")
        return [(_num(a), _num(b))]
    if re.search(r"[.,]\d{2}\b", raw):
        nums = re.findall(r"\d[\d ]*[.,]\d+", raw)
        return [(_num(nums[0]), _num(nums[1]))] if len(nums) >= 2 else []
    digits = "".join(re.findall(r"\d+", raw.replace(",", " ").replace(".", " ")))
    out = []
    for cut in range(1, len(digits)):
        a, b = digits[:cut], digits[cut:]
        if (len(a) > 1 and a[0] == "0") or (len(b) > 1 and b[0] == "0"):
            continue
        out.append((float(a), float(b)))
    return out


def parse(text):
    t = text.replace(NBSP, " ")
    unit = ("тыс. ₸" if re.search(r"тысячах\s+(?:казахстанских\s+)?те[нң]ге|мың\s+те[нң]ге", t, re.I)
            else "валюта фонда" if re.search(r"в валюте фонда|долларах США\)", t, re.I) and not re.search(r"тысячах", t, re.I)
            else "?")
    rows = {k: _row(t, lab) for k, lab in (("a", r"(?:Итого\s+активы|Активтер\s+жиынтығы)"),
                                            ("l", r"(?:Итого\s+обязательства|Міндеттемелер\s+жиынтығы)"),
                                            ("n", r"(?:Итого\s+чистые\s+активы|Таза\s+активтер\s+жиынтығы)"))}
    res = {"unit": unit, "checked": False}
    if not rows["n"]:
        # a report without the line «Итого чистые активы» (BCC «Индекс KASE» on 01.12.2026): assets - liabilities,
        # not checked here - the collector takes it when the start column equals the month before's held figure
        if rows["a"] and rows["l"]:
            for a, l in itertools.product(_splits(rows["a"]), _splits(rows["l"])):
                if a[0] >= l[0] and a[1] >= l[1]:
                    res.update(nav_end=a[0] - l[0], nav_start=a[1] - l[1], assets_end=a[0], liab_end=l[0],
                               nav_from_al=True)
                    break
        return res
    cand_n = _splits(rows["n"])
    cand_a = _splits(rows["a"]) if rows["a"] else []
    cand_l = _splits(rows["l"]) if rows["l"] else [(0.0, 0.0)]
    tol = 0.02 if re.search(r"[.,]\d{2}\b", rows["n"]) else 1.5
    for n, a, l in itertools.product(cand_n, cand_a, cand_l):
        if abs(a[0] - l[0] - n[0]) <= tol and abs(a[1] - l[1] - n[1]) <= tol:
            res.update(nav_end=n[0], nav_start=n[1], assets_end=a[0], liab_end=l[0], checked=True)
            break
    else:
        if len(cand_n) == 1:
            res.update(nav_end=cand_n[0][0], nav_start=cand_n[0][1])
    m = re.search(r"(?:ИПИФ|ОПИФ|фонд|[\"»])[^\n]{0,60}?\s(\d{1,3}(?: ?\d{3})*,\d{3,6})\s+\d", t)
    if m:
        res["units"] = float(m.group(1).replace(" ", "").replace(",", "."))
    d = re.search(r"(?:по состоянию на\s+|на\s+)(\d\d)\.(\d\d)\.(20\d\d)|(\d\d)\.(\d\d)\.(20\d\d)\s*(?:ж\.|жылғы)\s+жағдай", t)
    if d and not d.group(1):
        d = type("M", (), {"group": lambda self, i, g=d.groups(): g[i + 2]})()
    if d:
        res["as_of"] = f"{d.group(3)}-{d.group(2)}-{d.group(1)}"
    return res


MONEY = r"(\d{1,3}(?:[ ]?\d{3})*[.,]\d{2})\b"


def parse_composition(text):
    """'Отчет о составе и стоимости чистых активов Фонда' (Centras): rows 'АКТИВЫ', 'Обязательства',
    'Стоимость чистых активов', each '<share>% <value in tenge with kopecks>'. checked when A - L = N."""
    t = text.replace(NBSP, " ")
    def val(label):
        m = re.search(r"^[^\n]*?" + label + r"[^\n]*?%[^\d\n]*" + MONEY, t, re.I | re.M)
        return _num(m.group(1)) if m else None
    a, l, n = val(r"АКТИВЫ"), val(r"Обязательства"), val(r"Стоимость\s+чистых\s+активов\s+\d")
    res = {"unit": "₸", "checked": False}
    if n is None:
        return res
    res.update(nav_end=n, assets_end=a, liab_end=l)
    if a is not None and l is not None and abs(a - l - n) <= 0.02:
        res["checked"] = True
    d = re.search(r"на\s+(\d\d)\.(\d\d)\.(20\d\d)", t)
    if d:
        res["as_of"] = f"{d.group(3)}-{d.group(2)}-{d.group(1)}"
    return res
