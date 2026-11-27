"""Builds the page from the stored data, like kzbonds.site.

One template, two outputs: the full HTML document served by the app, and the
same page without the document skeleton - the form a Claude artifact takes,
used to review the layout.
"""

from __future__ import annotations

import argparse
import html
import json
import math
from datetime import UTC, date, datetime
from pathlib import Path

from kzfunds import config, metrics
from kzfunds.funds import CATEGORY_NAMES

TEMPLATE = Path(__file__).with_name("site_template.html")
_DOC = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
{head}</head>
<body>
{body}</body>
</html>
"""


def _json_default(o):
    if hasattr(o, "item"):  # numpy scalars
        o = o.item()
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    if isinstance(o, date | datetime):
        return o.isoformat()
    return o


def _clean(o):
    """NaN -> None all the way down; json.dumps would write NaN, which JS can't parse."""
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    o = _json_default(o)
    return o


def _pct(v, d=1) -> str:
    if v is None:
        return "—"
    s = f"{v * 100:+.{d}f}%".replace(".", ",").replace("-", "−")
    return s


def _bln(v) -> str:
    return f"{v / 1e9:.1f}".replace(".", ",")


def note(data: dict) -> str:
    """The analytical note: the main facts of the period in a few paragraphs."""
    funds = data["funds"]
    esc = html.escape
    parts = [f'<div class="notemeta">Черновик записки по данным на {date.today():%d.%m.%Y}. Доходность — прирост пая, % за период.</div>']

    # Market size and its change by the National Bank's sheets
    tot = data["nb_total"]
    nav = sum(f["nav_kzt"] or 0 for f in funds)
    fx = sum(f["nav_kzt"] or 0 for f in funds if f["ccy"] != "KZT")
    parts.append("<h2>Рынок</h2>")
    line = f"СЧА 26 фондов — {_bln(nav)} млрд ₸, из них {fx / nav:.0%} в валютных фондах."
    if len(tot) > 1:
        chg = tot[-1][1] / tot[-2][1] - 1
        line += f" По данным Нацбанка за месяц до {date.fromisoformat(tot[-1][0]):%d.%m.%Y} СЧА изменилась на {_pct(chg)}."
    parts.append(f"<p>{line}</p>")

    # Concentration by manager
    by_m: dict[str, float] = {}
    for f in funds:
        by_m[f["manager"]] = by_m.get(f["manager"], 0) + (f["nav_kzt"] or 0)
    top = sorted(by_m.items(), key=lambda x: -x[1])[:3]
    parts.append("<p>Крупнейшие УК по СЧА: " + ", ".join(f"{esc(m)} — {v / nav:.0%}" for m, v in top) +
                 f". На три компании приходится {sum(v for _, v in top) / nav:.0%} рынка.</p>")

    # Leaders over a year by category
    parts.append("<h2>Лидеры за год</h2><ul>")
    for cat, name in CATEGORY_NAMES.items():
        for group, label in (("KZT", "в тенге"), ("FX", "в валюте")):
            pool = [f for f in funds if f["cat"] == cat and (f["ccy"] == "KZT") == (group == "KZT") and f["ret"].get("1y")]
            if not pool:
                continue
            best = max(pool, key=lambda f: f["ret"]["1y"]["c"])
            extra = f" (из {len(pool)})" if len(pool) > 1 else ""
            parts.append(f"<li>{name}, {label}: <b>{esc(best['name'])}</b> ({esc(best['manager'])}) {_pct(best['ret']['1y']['c'])}{extra}</li>")
    parts.append("</ul>")

    # Currency effect
    usd = [f for f in funds if f["ccy"] == "USD" and f["ret"].get("1y")]
    if usd:
        f0 = usd[0]["ret"]["1y"]
        fx_move = (1 + f0["ck"]) / (1 + f0["c"]) - 1
        med_usd = sorted(f["ret"]["1y"]["c"] for f in usd)[len(usd) // 2]
        med_kzt = sorted(f["ret"]["1y"]["ck"] for f in usd)[len(usd) // 2]
        parts.append("<h2>Курс</h2>")
        parts.append(f"<p>За год доллар к тенге изменился на {_pct(fx_move)}. Поэтому медианный долларовый фонд "
                     f"заработал {_pct(med_usd)} в долларах, но {_pct(med_kzt)} в пересчёте на тенге.</p>")

    # Flows over the month
    fl = [(f, f["flow"]["1m"]["v"]) for f in funds if f["flow"].get("1m") and f["flow"]["1m"]["v"] is not None]
    fl = [(f, v) for f, v in fl if abs(v) >= 5e6]
    if fl:
        parts.append("<h2>Потоки за месяц</h2><ul>")
        for f, v in sorted(fl, key=lambda x: -x[1])[:3]:
            if v > 0:
                parts.append(f"<li>Приток: <b>{esc(f['name'])}</b> +{v / 1e6:,.0f} млн ₸</li>".replace(",", " "))
        for f, v in sorted(fl, key=lambda x: x[1])[:3]:
            if v < 0:
                parts.append(f"<li>Отток: <b>{esc(f['name'])}</b> −{-v / 1e6:,.0f} млн ₸</li>".replace(",", " "))
        parts.append("</ul><p>Интервальные фонды выдают и выкупают паи только в установленные окна, поэтому у многих поток за месяц нулевой.</p>")

    # Data quality
    flagged = [f for f in funds if any(x["k"] in ("stale", "jump", "nb") for x in f["flags"])]
    nohist = [f for f in funds if any(x["k"] == "nohist" for x in f["flags"])]
    parts.append("<h2>Данные</h2><ul>")
    if nohist:
        parts.append(f"<li>Без истории ({len(nohist)}): " + ", ".join(esc(f["name"]) for f in nohist) + ". УК публикует только текущую цену пая, монитор сохраняет её каждый день; часть этих фондов запущена в 2026 году.</li>")
    for f in flagged:
        for x in f["flags"]:
            if x["k"] in ("stale", "jump", "nb"):
                parts.append(f"<li>{esc(f['name'])}: {esc(x['t'])}</li>")
    parts.append("<li>Закрытые фонды (ЗПИФРИ) войдут отдельным блоком: их СЧА раскрывается раз в год.</li></ul>")
    return "\n".join(parts)


def render(data: dict) -> str:
    tpl = TEMPLATE.read_text(encoding="utf-8")
    now = datetime.now(UTC)
    payload = json.dumps(_clean(data), ensure_ascii=False, separators=(",", ":"), default=_json_default)
    payload = payload.replace("</", "<\\/")
    return (
        tpl.replace("__DATA_JSON__", payload)
        .replace("__NOTE_HTML__", note(data))
        .replace("__GENERATED_ISO__", now.isoformat(timespec="seconds"))
        .replace("__GENERATED_AT__", f"{now:%d.%m.%Y %H:%M} UTC")
    )


def build(artifact_path: Path | None = None) -> Path:
    page = render(metrics.build())
    out_dir = config.DATA_DIR / "site"
    out_dir.mkdir(parents=True, exist_ok=True)
    head, _, body = page.partition("</style>\n")
    (out_dir / "index.html").write_text(_DOC.format(head=head + "</style>\n", body=body), encoding="utf-8")
    target = artifact_path or out_dir / "artifact.html"
    target.write_text(page, encoding="utf-8")
    return target


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifact", type=Path, help="where to write the artifact version")
    print(build(ap.parse_args().artifact))
