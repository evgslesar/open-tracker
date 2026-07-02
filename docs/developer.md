# Open Tracker — руководство разработчика

Архитектура, паттерны и точки расширения. Проект написан в одном
технологическом ключе с `open-erp` и `open-board` — Python 3.11 + FastAPI +
Jinja2 + SQLAlchemy 2.0 Core, server-rendered, без SPA и сборки фронтенда.

## Содержание
- [Структура проекта](#структура-проекта)
- [База данных: идиома `_table`](#база-данных-идиома-_table)
- [Конвейер клика](#конвейер-клика)
- [Статистика: `build_chart_payload`](#статистика-build_chart_payload)
- [Как добавить отчёт](#как-добавить-отчёт)
- [Как добавить интеграцию](#как-добавить-интеграцию)
- [i18n](#i18n)
- [Тестирование](#тестирование)

---

## Структура проекта

```
src/opentracker/
├── __init__.py  config.py  db.py  bootstrap.py  cli.py  i18n.py
├── core/                      # бизнес-логика (чистые функции, Connection)
│   ├── schema.py              # 22 таблицы SQLAlchemy Core (Table/MetaData)
│   ├── context.py  security.py  audit.py  naming.py
│   ├── detection/{geoip,device,bot}.py
│   ├── filters.py             # движок фильтров (12 операторов)
│   ├── streams.py             # выбор потока (режимы/caps/расписание)
│   ├── clicks.py              # запись клика + visitor + totals
│   ├── postback.py            # S2S конверсии + дедуп
│   ├── ingest.py              # ClickIngestor (Protocol) + SyncIngestor
│   ├── landings.py            # LP API
│   ├── integrations.py        # пресеты сетей/источников + cost import
│   ├── stats.py               # агрегации + build_chart_payload
│   ├── ratelimit.py           # in-memory rate limiter
│   └── demo.py                # seed-demo
├── integrations/templates/    # JSON-пресеты партнёрских сетей/источников
└── web/
    ├── app.py                 # FastAPI: public routes (click/postback/lp/stats)
    ├── admin.py               # админ-CRUD (кампании/потоки/офферы/...)
    ├── api.py                 # Admin REST API (Bearer-токен)
    ├── locale.py              # выбор локали (cookie + Accept-Language)
    └── templates/             # Jinja2 (base.html + страницы)
```

## База данных: идиома `_table`

SQLAlchemy 2.0 **Core** (без ORM). Схема описана императивно через `Table(...)`
в `core/schema.py`; `create_all()` строит `MetaData` и вешает на движок как
`engine._opentracker_metadata`. Везде используется хелпер:

```python
def _table(conn: Connection, name: str):
    return conn.engine._opentracker_metadata.tables[name]
```

Транзакция — через контекстный менеджер:
```python
with transaction(engine) as conn:
    conn.execute(...)
```

Префиксы таблиц: `sys_*` (система), `cat_*` (справочники), `cmp_*` (кампании),
без префикса — события (`clicks`, `visitors`, `conversions`), `stats_*` —
агрегаты. Деньги — integer minor units (копейки/центы), делятся на 100 только
на уровне представления.

## Конвейер клика

`GET /click/{slug}` → `SyncIngestor.handle()`:
1. `clicks.build_click_context()` — парсинг параметров + детект
   (geoip/device/bot) → плоский dict контекста.
2. `streams.resolve_stream()` — выбор потока (фильтры + расписание + caps,
   режимы without_rotation/weight/ab, catch-all fallback).
3. `clicks.record_click()` — INSERT clicks + visitor (уникальность по ip+ua) +
   обновление `stats_clicks_daily` (инкрементально, как `reg_*_totals` в open-erp).
4. Подстановка макросов `{subid}` в URL оффера → **302 redirect**.

`ClickIngestor` — `Protocol`, точка роста на очередь/ClickHouse без переделки
верхних слоёв.

## Статистика: `build_chart_payload`

`core/stats.py` — чистые функции, возвращающие JSON-совместимые dict'ы. Паттерн
(как `stats.py` в open-board): sparse SQL `GROUP BY` → Python `defaultdict` +
zero-fill по дате → `{labels, values}`.

```python
build_chart_payload(conn, *, campaign_id, date_from, date_to, group_by) -> {
    "kpis": [...], "trend": {labels, clicks, conversions},
    "distribution": {labels, values}, "rows": [...]
}
```

Один и тот же payload питает HTML-страницу (`/stats`), JSON API
(`/api/stats/activity-data`) и Admin API (`/api/v1/reports/stats`).

## Как добавить отчёт

1. Добавьте функцию в `core/stats.py` вида
   `(conn, *, date_from, date_to, ...) -> dict`.
2. Подключите её в `build_chart_payload()` или как отдельный handler.
3. Для табличного отчёта с экспортом — handler возвращает `list[dict]`,
   шаблон `reports/generic.html` рендерит по ключам строк (data-driven).

## Как добавить интеграцию

1. Добавьте запись в `integrations/templates/affiliate_networks.json` (или
   `traffic_sources.json`) с slug, макросом offer-URL, postback-шаблоном и
   `param_aliases`.
2. `create_network_from_preset()` / `create_source_from_preset()` автоматически
   создадут запись. Новых пресетов кода не требуется — они подхватываются.
3. Для cost auto-import укажите `cost_sync` с `kind: "api"`, endpoint'ом и
   field-mapping'ом; `_extract_cost_rows()` маппит ответ API.

## i18n

Babel/gettext. Каталоги в `locales/{ru,en}/LC_MESSAGES/messages.po`. Исходные
строки в шаблонах — русские (ru = исходный язык, перевод 1:1). en — перевод.
Команда:
```bash
opentracker compile-translations
```
Все строки UI — через Jinja-вызов `_('...')`. Локаль выбирается в
`web/locale.py` (cookie `lang` → Accept-Language → default).

## Тестирование

```bash
python -m pytest -q          # 134 теста
ruff check src/opentracker tests
```

Изоляция БД — `tests/conftest.py` даёт каждому тестовому модулю свой SQLite-файл
(`data/test_<module>.db`) через module-scoped autouse-фикстуру. Настройка/чтение
через короткие транзакции, чтобы TestClient (отдельное соединение) видел
зафиксированные данные. 134 теста покрывают: детект (14), фильтры (37), ingest
(6), postback (15), LP API (7), интеграции (17), admin CRUD (13), Admin API
(12), hardening (7), smoke (6).
