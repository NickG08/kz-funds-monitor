"""The funds the monitor covers and where each one's data comes from.

Open, interval and exchange-traded funds of Kazakhstan's managers (ISIN
KZPF...), 28 per the National Bank's file less the two empty ones (ADAL
INVEST, SBI Устойчивый). Closed funds report once a year and are a later
block.

`source` names the parser in kzfunds.sources; `ref` is what that parser
needs (a page path, an API key). `nb` lists the names the fund goes by in
the National Bank's monthly file - the file renames funds from month to
month ("Halyk Tenge" became "KZ - Облигации").
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Fund:
    id: str
    name: str
    manager: str
    kind: str  # "interval", "open", "etf"
    currency: str  # currency of the unit price
    source: str
    ref: str
    isin: str = ""
    kase: str = ""  # KASE trading code, if listed
    nb: tuple[str, ...] = field(default_factory=tuple)
    note: str = ""
    # money / bonds / mixed / equity (see _CATEGORIES for the basis).
    category: str = ""
    category_checked: bool = False


HALYK = "https://halykfinance.kz/investitsionnye-fondy/"
ALATAU = "https://alataucityinvest.kz/ipif/"
CENTRAS = "https://cesec.kz/"
STANDARD = "https://stdi.kz/"
BCC = "https://www.bcc-invest.kz/l/"

FUNDS: list[Fund] = [
    # Halyk Finance - data-plot JSON, share and net assets in KZT and USD.
    Fund("halyk_val", "Облигации в $", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "ipif-halyk-valyutnyy.html", "KZPF00000041", "HFINhv", ("Halyk-Валютный", "Облигации в $"),
         "история пересчитана под номинал 1 USD (сен 2026)"),
    Fund("halyk_bal", "Баланс (50/50)", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "ipif-halyk-sbalansirovannyy.html", "KZPF00000520", "HFINhs",
         ("Баланс (50/50)", "Halyk – Сбалансированный", "Halyk - Сбалансированный")),
    Fund("halyk_persp", "Глобальные акции", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "halyk-perspektivnye-investitsii.html", "KZPF00000546", "HFINhp",
         ("Halyk - Перспективные инвестиции", "Глобальные акции")),
    Fund("halyk_global", "Bolashaq – Акции будущего", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "halyk-global.html", "KZPF00000165", "HKGMhg", ("Halyk Global", "Bolashaq")),
    Fund("halyk_kzbonds", "KZ – Облигации", "Halyk Finance", "interval", "KZT", "halyk",
         HALYK + "ipif-halyk-tenge.html", "KZPF00000801", "", ("KZ - Облигации", "Halyk Tenge")),
    # BCC Invest - __NUXT_DATA__; full history only for the two oldest funds.
    Fund("bcc_val", "ЦентрКредит – Валютный", "BCC Invest", "interval", "USD", "bcc_history",
         BCC + "val", "KZPF00000058", "BCCI_cc", ("ЦентрКредит - Валютный",),
         "номинал 100→10 USD (авг 2026), история пересчитана"),
    Fund("bcc_rb", "ЦентрКредит – Разумный баланс", "BCC Invest", "interval", "KZT", "bcc_history",
         BCC + "rb", "KZPF00000231", "BCCIrb", ("ЦентрКредит - Разумный баланс",)),
    Fund("bcc_elite", "BCC Elite", "BCC Invest", "interval", "KZT", "bcc_current",
         "/l/bcc-elite", "KZPF00000553", "BCCIbe", ("BCC Elite",)),
    Fund("bcc_wardat", "Wardat al Hayat", "BCC Invest", "interval", "USD", "bcc_current",
         "/l/wardat-al-hayat", "KZPF00000900", "BCCIwah", ("Wardat al hayat",)),
    Fund("bcc_kasx", "ETF «Индекс KASE»", "BCC Invest", "etf", "KZT", "bcc_current",
         "/l/index-kase", "KZPF00000983", "KASXf", ("Индекс KASE",)),
    Fund("bcc_mbm", "ETF «MBM Index KASE»", "BCC Invest", "etf", "KZT", "bcc_current",
         "/l/mbm-index-kase", "KZPF00000991", "MBM_f", ("MBM Index KASE",)),
    Fund("bcc_euro", "BCC Euro", "BCC Invest", "interval", "EUR", "bcc_current",
         "/l/bcc-euro", "KZPF00001007", "BCCIeur", ("BCC Euro",)),
    # Alatau City Invest - Next.js flight data, block historicalData.
    Fund("alatau_harmoney", "harMONEY", "Alatau City Invest", "interval", "KZT", "alatau",
         ALATAU + "harmoney", "KZPF00000124", "FHJIhm", ("harMONEY",)),
    Fund("alatau_allem", "allEM", "Alatau City Invest", "interval", "USD", "alatau",
         ALATAU + "allem", "KZPF00000140", "FHJIpc", ("állEM", "allEM")),
    Fund("alatau_allga", "allGA", "Alatau City Invest", "interval", "USD", "alatau",
         ALATAU + "allga", "KZPF00000132", "FHJIag", ("allGA",)),
    Fund("alatau_dostar", "doSTAR", "Alatau City Invest", "interval", "KZT", "alatau",
         ALATAU + "dostar", "KZPF00000173", "FHJIds", ("doSTAR",)),
    # Centras Securities - data-plot JSON with unix time; unit price only.
    Fund("centras_kazn", "Казначейство", "Сентрас Секьюритиз", "open", "KZT", "centras",
         CENTRAS + "opif-kaznacheystvo/", "KZPF00000280", "CSECtf", ("Казначейство",),
         "СЧА не публикуется — берётся из файла Нацбанка"),
    Fund("centras_euro", "Фонд еврооблигаций", "Сентрас Секьюритиз", "interval", "USD", "centras",
         CENTRAS + "ipif-fond-evroobligaciy/", "KZPF00000025", "CSECfe", ("Фонд еврооблигаций",)),
    Fund("centras_global", "Сентрас – Глобальные рынки", "Сентрас Секьюритиз", "interval", "USD", "centras",
         CENTRAS + "ipif-sentras-globalnye-rynki/", "KZPF00000033", "CSECgm", ("Сентрас-Глобальные рынки",)),
    # Freedom Finance - one JSON API, one key per fund.
    Fund("ffin_fixed", "Fixed Income USD", "Фридом Финанс", "interval", "USD", "freedom",
         "37", "KZPF00000082", "FFIN_or", ("Fixed Income",),
         "скачок номинала 28.11.2019 (вне окна)"),
    Fund("ffin_goodwill", "GoodWill KZT", "Фридом Финанс", "interval", "KZT", "freedom",
         "32", "KZPF00000090", "FFINgw", ("GoodWill",)),
    # Investment Company Standard - compressed data-plot "x<unix>a<unit>b<net assets>".
    Fund("std_prime", "Standard Prime", "ИК Standard", "open", "KZT", "standard",
         STANDARD + "opif-standard-prime/", "KZPF00001015", "STDIprm", ("Standard Prime",)),
    Fund("std_euro", "Standard – Еврооблигации", "ИК Standard", "interval", "USD", "standard",
         STANDARD + "ipif-standard-evroobligatsii/", "KZPF00000843", "", ("Standard-Еврооблигации",),
         "ISIN уточнить"),
    Fund("std_spif", "S&Pif", "ИК Standard", "interval", "USD", "standard",
         STANDARD + "ipif-spif/", "KZPF00000892", "", ("S&Pif", "Wealth IQ Solutions"),
         "ISIN уточнить"),
    # UD Capital - compressed data-plot "x<unix>y<unit>"; no net assets.
    Fund("udc_progress", "UDC Progress", "UD Capital", "interval", "USD", "udc",
         "https://udcapital.kz/intervalnyy-paevoy-investitsionnyy-fond-udc-progress/", "KZPF00000751", "",
         ("UDC Progress",), "СЧА не публикуется — берётся из файла Нацбанка"),
    # ForteFinance - monthly PDF reports.
    Fund("forte_tabys", "TABYS Capital", "ForteFinance", "interval", "USD", "forte",
         "https://finance.forte.kz/ru/fond/tabys-capital", "KZPF00000645", "", ("TABYS Capital",)),
]

CATEGORY_NAMES = {"money": "Денежный рынок", "bonds": "Облигации", "mixed": "Смешанные", "equity": "Акции"}
KIND_NAMES = {"interval": "Интервальный", "open": "Открытый", "etf": "Биржевой"}

# Categories checked against the asset structure in the National Bank's file
# (sheet of 01.10.2026 and the 12-month average) and the manager's own strategy
# text; units of other funds (ETFs) are judged by what the manager says they hold.
# Equity / bonds: that class is the bulk of the portfolio; money: deposits, repo
# and cash; mixed: neither dominates.
_CATEGORIES = {
    "halyk_val": ("bonds", True),        # eurobonds 97%
    "halyk_bal": ("mixed", True),        # bonds 40, shares 33, ETFs 21
    "halyk_persp": ("equity", True),     # shares 55 + equity ETFs 26
    "halyk_global": ("mixed", True),     # "Акции будущего", but shares 38, bonds 29, cash 18, units 15
    "halyk_kzbonds": ("bonds", True),    # bonds 79, cash/repo 21
    "bcc_val": ("bonds", True),          # bonds 81, shares 16
    "bcc_rb": ("bonds", True),           # "Разумный баланс", but bonds 81, shares 17: "преимущественно облигации"
    "bcc_elite": ("money", True),        # money market 74% (rules: not less than 50%)
    "bcc_wardat": ("bonds", True),       # sukuk 92%
    "bcc_kasx": ("equity", True),        # KASE shares 99%
    "bcc_mbm": ("bonds", True),          # index: Minfin bonds 2-5 y 75% + money market 25%
    "bcc_euro": ("bonds", True),         # strategy: bonds 80%, European blue chips 15-20%
    "alatau_harmoney": ("mixed", True),  # ETFs: US Treasuries + sector equities, risk parity
    "alatau_allem": ("bonds", True),     # EM sovereign and corporate bonds
    "alatau_allga": ("equity", True),    # equity ETFs 90%
    "alatau_dostar": ("mixed", True),    # money market 63, KZ shares 33
    "centras_kazn": ("bonds", True),     # short-term KZ corporate bonds 97%
    "centras_euro": ("bonds", True),     # eurobonds 94%
    "centras_global": ("equity", True),  # foreign shares 97%
    "ffin_fixed": ("bonds", True),       # bonds 100% (with repo leverage)
    "ffin_goodwill": ("bonds", True),    # bonds 100%
    "std_prime": ("money", True),        # deposits, repo, cash 100%
    "std_euro": ("bonds", True),         # eurobonds 95%
    "std_spif": ("equity", True),        # shares 46 + index ETFs 50
    "udc_progress": ("mixed", True),     # sector, S&P 500 and bond ETFs plus shares
    "forte_tabys": ("mixed", True),      # report 09.2026: shares 59, US Treasuries 38
}
# Shown in the fund card where the category is not what the name suggests,
# or the portfolio has been moving between classes.
CATEGORY_NOTES = {
    "halyk_global": "Несмотря на название, акции — лишь около 40% портфеля: остальное облигации, деньги и паи фондов.",
    "bcc_rb": "Несмотря на название, портфель преимущественно облигационный (так его описывает и УК); акции — около 17%.",
    "bcc_elite": "В начале 2026 года больше половины портфеля были облигации; к октябрю фонд перешёл в основном в обратное РЕПО.",
    "alatau_dostar": "По стратегии — денежный рынок и акции крупных казахстанских компаний; после продажи российских акций (июнь 2024) больше половины портфеля — деньги и РЕПО.",
    "centras_kazn": "Краткосрочные облигации казахстанских компаний; сроков погашения в данных Нацбанка нет, поэтому фонд отнесён к облигационным, а не к денежному рынку.",
    "bcc_mbm": "Биржевой фонд на индекс KASE MBM: облигации Минфина на 2–5 лет (75%) и инструменты денежного рынка (25%).",
}

FUNDS = [
    Fund(**{**f.__dict__, "category": _CATEGORIES[f.id][0], "category_checked": _CATEGORIES[f.id][1]})
    for f in FUNDS
]

BY_ID = {f.id: f for f in FUNDS}
