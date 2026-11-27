"""The managers' monthly report loader: finding reports (with the real oddities of the managers' pages),
guessing missing file names, and turning a disagreement into a data issue instead of a silent choice."""

import pandas as pd

from kzfunds import metrics, uk_reports as u

CENTRAS_PAGE = (
    '{"id":"1","title":"Отчёт о составе активов фонда Казначейство на 1 апреля 2025 г.",'
    '"filename":"Otchet_o_sostave_aktivov_fonda_Kaznacheystvo\\/IPIF_Kaznacheystvo_na_01.04.2025.pdf",'
    '"category_title":"Отчеты о составе и стоимости активов фонда"},'
    # the title says May, the file is June's (as on cesec.kz)
    '{"id":"2","title":"Отчёт о составе активов фонда Казначейство на 1 мая 2025 г.",'
    '"filename":"Otchet_o_sostave_aktivov_fonda_Kaznacheystvo\\/IPIF_Kaznacheystvo_na_01.06.2025.pdf",'
    '"category_title":"Отчеты о составе и стоимости активов фонда"},'
    # the same file listed twice
    '{"id":"3","title":"Отчёт о составе активов фонда Казначейство на 1 июня 2025 г.",'
    '"filename":"Otchet_o_sostave_aktivov_fonda_Kaznacheystvo\\/IPIF_Kaznacheystvo_na_01.06.2025.pdf",'
    '"category_title":"Отчеты о составе и стоимости активов фонда"},'
    # a Казначейство report in the Глобальные рынки folder
    '{"id":"4","title":"Отчёт о составе активов фонда Казначейство на 1 ноября 2024 г.",'
    '"filename":"Otchet_o_sostave_aktivov_fonda_globalnye_rynki_\\/IPIF_Kaznacheystvo_na_01.11.2024.pdf",'
    '"category_title":"Отчеты о составе и стоимости активов фонда"},'
    # not a monthly report
    '{"id":"5","title":"Правила фонда","filename":"kaznacheystvo\\/Pravila_Kaz-vo_2025.pdf",'
    '"category_title":"Правила"}'
)


def test_dates_from_titles_and_file_names():
    assert u._date_in("Отчёт о составе активов фонда на 1 октября 2025 г.") == "2025-10-01"
    assert u._date_in("IPIF_FE_na_01_02_2025_pdf.pdf") == "2025-02-01"
    assert u._date_in("20260501.pdf") == "2026-05-01"
    assert u._date_in("2023_11.pdf") == "2023-11-01"
    assert u._date_in("Otchet_FE_sentyabr_2025_SCAN.pdf") is None


def test_centras_list_uses_file_name_date_and_fund_name_not_folder():
    rs = u.centras_listed(CENTRAS_PAGE, "centras_kazn", u.FUNDS["centras_kazn"][2])
    assert sorted(r.report_date for r in rs) == ["2024-11-01", "2025-04-01", "2025-06-01"]
    assert not u.centras_listed(CENTRAS_PAGE, "centras_global", u.FUNDS["centras_global"][2])


def test_missing_month_is_guessed_from_a_neighbour_name():
    rs = u.centras_listed(CENTRAS_PAGE, "centras_kazn", u.FUNDS["centras_kazn"][2])
    g = u.guessed(rs, u._months("2025-04-01", "2025-06-01"))
    # candidates tried in turn, the nearest neighbours' naming first
    assert {x.report_date for x in g} == {"2025-05-01"}
    assert g[0].url.endswith("Kaznacheystvo/IPIF_Kaznacheystvo_na_01.05.2025.pdf") and g[0].guessed


def test_udc_names_in_both_formats_and_year_folders():
    page = ('<a href="/downloads/files/Progress_ezhemesyachnye_otchety_ot_BEK/2026/01.04.2026.pdf">'
            '<a href="/downloads/files/Progress_ezhemesyachnye_otchety_ot_BEK/2026/20260601.pdf">')
    rs = u.udc_listed({2026: page})
    assert [r.report_date for r in rs] == ["2026-04-01", "2026-06-01"]
    g = u.guessed(rs, u._months("2026-04-01", "2026-06-01"))
    assert len(g) >= 1 and g[0].report_date == "2026-05-01"
    assert g[0].url.endswith("/2026/20260501.pdf") or g[0].url.endswith("/2026/01.05.2026.pdf")


def test_disagreements_become_data_issues(monkeypatch):
    monkeypatch.setattr(metrics, "_uk_reports", lambda: {"centras_kazn": {"2025-04-01": 100_000_000.0}})
    auto = pd.DataFrame([{"fund_id": "centras_kazn", "report_date": "2025-04-01", "net_assets_kzt": 100_500_000.0},
                         {"fund_id": "centras_kazn", "report_date": "2025-05-01", "net_assets_kzt": 101_000_000.0}])
    monkeypatch.setattr(metrics.db, "read", lambda t: auto if t == "uk_reports" else pd.DataFrame())
    nb = pd.DataFrame([{"fund_id": "centras_kazn", "report_date": "2025-05-01", "net_assets_kzt": 105_000_000.0}])
    metrics.refresh_uk_reports(nb)
    assert metrics.UK_REPORTS["centras_kazn"]["2025-05-01"] == 101_000_000.0   # a new month from the loader
    assert metrics.UK_REPORTS["centras_kazn"]["2025-04-01"] == 100_000_000.0   # the checked history stays
    texts = " | ".join(metrics.UK_ISSUES["centras_kazn"])
    assert "01.04.2025" in texts and "проверенной истории" in texts
    assert "01.05.2025" in texts and "Нацбанка" in texts
