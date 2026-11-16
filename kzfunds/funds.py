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


HALYK = "https://halykfinance.kz/investitsionnye-fondy/"
ALATAU = "https://alataucityinvest.kz/ipif/"
CENTRAS = "https://cesec.kz/"
STANDARD = "https://stdi.kz/"
BCC = "https://www.bcc-invest.kz/l/"

FUNDS: list[Fund] = [
    # Halyk Finance - data-plot JSON, share and net assets in KZT and USD.
    Fund("halyk_val", "Облигации в $", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "ipif-halyk-valyutnyy.html", "KZPF00000041", "HFINhv", ("Halyk-Валютный",),
         "история пересчитана под номинал 1 USD (сен 2026)"),
    Fund("halyk_bal", "Баланс (50/50)", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "ipif-halyk-sbalansirovannyy.html", "KZPF00000520", "HFINhs",
         ("Баланс (50/50)", "Halyk – Сбалансированный", "Halyk - Сбалансированный")),
    Fund("halyk_persp", "Глобальные акции", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "halyk-perspektivnye-investitsii.html", "KZPF00000546", "HFINhp",
         ("Halyk - Перспективные инвестиции",)),
    Fund("halyk_global", "Bolashaq – Акции будущего", "Halyk Finance", "interval", "USD", "halyk",
         HALYK + "halyk-global.html", "KZPF00000165", "HKGMhg", ("Halyk Global",)),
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
         "https://finance.forte.kz/ru/fond/tabys-capital", "KZPF00000645", "", ("TABYS Capital",),
         "только месячные отчёты"),
]

BY_ID = {f.id: f for f in FUNDS}
