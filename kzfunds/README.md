# KZ Funds Monitor — сборщики данных (этап 1)

Стоимость пая и СЧА открытых, интервальных и биржевых ПИФ Казахстана: 26 фондов
(28 по файлу Нацбанка без двух пустых). Отдельное приложение, код облигационного
монитора (`kzbonds/`) не используется и не меняется.

```bash
pip install -r requirements-funds.txt
python -m kzfunds.pipeline     # сбор: сайты УК, файл Нацбанка, курсы НБРК, котировки KASE
python -m kzfunds.coverage     # отчёт о покрытии: data_funds/coverage.md и coverage.csv
pytest tests/test_funds_parsers.py -q
```

Данные — SQLite в `KZFUNDS_DATA_DIR` (локально `./data_funds`, на Amvera будет `/data`).

## Источники

| Парсер | Фонды | Формат |
|---|---|---|
| `dataplot.fetch_halyk` | Halyk Finance (5) | `data-plot` JSON: пай и СЧА в KZT и USD |
| `dataplot.fetch_centras` | Сентрас (3) | `data-plot` JSON, unix-время; только пай |
| `dataplot.fetch_compressed` | Standard (3), UD Capital | сжатый `data-plot`: `x<unix>a<пай>b<СЧА>` / `x<unix>y<пай>` |
| `bcc.fetch_history` | BCC Валютный, Разумный баланс | `__NUXT_DATA__`, полная история |
| `bcc.fetch_current` | BCC Elite, Wardat, 2 ETF, Euro | только текущая цена — история копится по запускам |
| `alatau.fetch` | Alatau (4) | Next.js `historicalData`; нужен UA curl |
| `freedom.fetch` | Фридом (2) | JSON API `api.almaty-ffin.kz/api/ipif`; нужен браузерный UA |
| `forte.fetch` | TABYS Capital | месячные PDF; текст есть только с апреля 2026 |
| `nationalbank` | все | xlsx Нацбанка: СЧА по фондам на 1-е число месяца |
| `rates` | — | официальные курсы НБРК (USD, EUR) |
| `kase` | 21 фонд с тикером | текущая цена, bid/offer, дата последней сделки |

`stdi.kz` отдаёт сертификат без промежуточного (GoGetSSL RSA DV SSL CA 2). Промежуточный
лежит в `kzfunds/certs/` и добавляется к доверенным только для этого хоста; проверка
сертификата не отключается.
