# Open Tracker — техническая документация

Полный справочник по архитектуре, API, схеме БД и точкам расширения.
Краткий обзор для разработчиков — в [README.md](../README.md).
Онбординг пользователя — в [user-manual.md](../user-manual.md).

## Содержание

- [Обзор архитектуры](#обзор-архитектуры)
- [Структура модулей](#структура-модулей)
- [База данных](#база-данных)
- [Конвейер клика](#конвейер-клика)
- [Потоки и фильтры](#потоки-и-фильтры)
- [Placeholders](#placeholders)
- [Postback](#postback)
- [Outgoing S2S](#outgoing-s2s)
- [Traffic log и симуляция](#traffic-log-и-симуляция)
- [Click API v3](#click-api-v3)
- [Статистика и отчёты](#статистика-и-отчёты)
- [Интеграции](#интеграции)
- [Публичное API](#публичное-api)
- [Admin API](#admin-api)
- [Админ-UI](#админ-ui)
- [CLI](#cli)
- [Конфигурация](#конфигурация)
- [i18n](#i18n)
- [Тестирование](#тестирование)
- [Деплой](#деплой)
- [Расширение](#расширение)

---

## Обзор архитектуры

Open Tracker — server-rendered монолит на FastAPI. Три слоя:

1. **`web/`** — HTTP: маршруты, шаблоны, сериализация JSON.
2. **`core/`** — бизнес-логика: чистые функции, принимающие `sqlalchemy.engine.Connection`.
3. **`integrations/templates/`** — декларативные JSON-пресеты партнёрских сетей и источников.

Принципы:

- SQLAlchemy 2.0 **Core**, без ORM. Таблицы — `Table(...)` в `schema.py`.
- Транзакции — `with transaction(engine) as conn:` из `db.py`.
- Доступ к таблицам — `conn.engine._opentracker_metadata.tables[name]`.
- Ingest абстрагирован через `ClickIngestor` (`Protocol` в `ingest.py`).
- Статистика — единый `build_chart_payload()` → JSON для Chart.js и API.
- Деньги — integer minor units; деление на 100 только в представлении.

```
                    ┌─────────────┐
  Browser / Source  │  web/app.py │  click, postback, lp, stats
                    └──────┬──────┘
                           │
                    ┌──────▼──────┐
                    │ core/ingest │  SyncIngestor
                    └──────┬──────┘
           ┌───────────────┼───────────────┐
           ▼               ▼               ▼
    clicks.py        streams.py       filters.py
    postback.py      placeholders.py  traffic_log.py
    stats.py         outgoing_postback.py
                           │
                    ┌──────▼──────┐
                    │  SQLite/PG  │
                    └─────────────┘
```

---

## Структура модулей

```
src/opentracker/
├── cli.py                 # Typer: init-db, run, make-token, ...
├── config.py              # Settings (env vars)
├── db.py                  # create_db_engine(), transaction()
├── bootstrap.py           # init_engine() — create_all + default admin
├── i18n.py                # gettext, compile catalogs
├── core/
│   ├── schema.py          # MetaData, 24 таблицы, sync_schema_columns()
│   ├── context.py         # RequestContext (user session / API)
│   ├── security.py        # auth, passwords, API tokens, RBAC hooks
│   ├── audit.py           # sys_audit_log writes
│   ├── naming.py          # unique_slug()
│   ├── detection/
│   │   ├── geoip.py       # MaxMind GeoLite2-City/ASN
│   │   ├── device.py      # ua-parser
│   │   └── bot.py         # эвристический антибот
│   ├── filters.py         # 12+ операторов, AND/OR, uniqueness
│   ├── streams.py         # resolve_stream(), caps, schedule, binding
│   ├── binding.py         # visitor → stream/LP/offer binding
│   ├── clicks.py          # build_click_context(), record_click()
│   ├── placeholders.py    # substitute() для URL
│   ├── ingest.py          # ClickIngestor, SyncIngestor, IngestResult
│   ├── click_api.py       # Click API v3 payload + campaign token
│   ├── postback.py        # process_postback(), дедуп, статусы
│   ├── outgoing_postback.py  # fire-and-forget к источнику
│   ├── traffic_log.py     # TrafficLog, persist, list
│   ├── landings.py        # LP API helpers
│   ├── offers.py          # health check, conversion cap
│   ├── conversion_cap.py  # cap_daily + alternative offer
│   ├── integrations.py    # пресеты, cost import
│   ├── stats.py           # build_chart_payload(), drilldown
│   ├── click_log.py       # фильтры + пагинация кликов
│   ├── conversion_log.py  # аналог для conversions
│   ├── export.py          # CSV/XLSX
│   ├── ratelimit.py       # in-memory rate limiter
│   ├── webhooks.py        # глобальный JSON-webhook
│   └── demo.py            # seed_demo_data()
├── integrations/templates/
│   ├── affiliate_networks.json
│   └── traffic_sources.json
└── web/
    ├── app.py             # публичные маршруты + stats JSON
    ├── admin.py           # CRUD админки
    ├── api.py             # /api/v1 Admin REST
    ├── locale.py          # выбор локали
    └── templates/         # Jinja2
```

---

## База данных

### Префиксы таблиц

| Префикс | Назначение |
|---|---|
| `sys_*` | Пользователи, audit, settings, assets |
| `cat_*` | Справочники: источники, сети, офферы, лендинги, домены |
| `cmp_*` | Кампании, потоки, фильтры, интеграции, bindings |
| без префикса | События: `clicks`, `visitors`, `conversions`, `traffic_logs`, `outgoing_postbacks` |
| `stats_*` | Дневные агрегаты |

### Таблицы

| Таблица | Описание |
|---|---|
| `sys_users` | Пользователи, `api_token`, роли admin/manager/viewer |
| `sys_audit_log` | Аудит CRUD-операций |
| `sys_operation_log` | Операционный лог |
| `sys_settings` | Key-value настройки трекера |
| `sys_assets` | Загруженные файлы |
| `cat_traffic_sources` | Источники трафика + outgoing postback URL |
| `cat_affiliate_networks` | Партнёрские сети |
| `cat_domains` | Домены трекера |
| `cat_offers` | Офферы (+ `cap_daily`, `alternative_offer_id`) |
| `cat_landings` | Лендинги |
| `cat_groups`, `cat_group_items` | Группы офферов/лендингов |
| `cmp_campaigns` | Кампании (+ `click_api_token`, `binding_enabled`) |
| `cmp_streams` | Потоки (+ `stream_type`: forced/regular/default) |
| `cmp_stream_filters` | Условия фильтрации потока |
| `cmp_stream_targets` | Weight/A/B targets (offer/landing/group) |
| `cmp_integrations` | Интеграции кампании |
| `clicks` | Сырые клики |
| `visitors` | Уникальность (cookie/ip/ip_ua/fingerprint) |
| `cmp_visitor_bindings` | User binding stream/LP/offer |
| `conversions` | Конверсии |
| `traffic_logs` | Пошаговый лог решений ingest |
| `outgoing_postbacks` | Лог исходящих postback к источнику |
| `stats_clicks_daily` | Инкрементальные дневные клики/spend |
| `stats_conversions_daily` | Инкрементальные дневные конверсии/revenue |

### Идиома доступа

```python
from opentracker.db import transaction

def _table(conn, name: str):
    return conn.engine._opentracker_metadata.tables[name]

with transaction(engine) as conn:
    clicks = _table(conn, "clicks")
    conn.execute(clicks.insert().values(...))
```

### Миграции

Лёгкие миграции — `opentracker upgrade-db` → `sync_schema_columns()` добавляет
отсутствующие колонки без Alembic. Специальные миграции: `migrate_stream_types()`,
`migrate_click_api_tokens()` в `schema.py`.

### PostgreSQL

```bash
pip install -e ".[postgres]"
export OPENTRACKER_DATABASE_URL="postgresql://user:pass@localhost/opentracker"
opentracker init-db
```

---

## Конвейер клика

Точка входа: `GET /click/{campaign_slug}` → `SyncIngestor.handle()`.

### Шаги

1. **`clicks.build_click_context()`** — парсинг query-параметров, детект GeoIP/device/bot,
   формирование плоского dict (country, os, sub_id_1..30, hour, dow, ...).

2. **`streams.resolve_stream()`** — перебор потоков кампании:
   - `forced` → по position, без weight;
   - `regular` → фильтры + caps + расписание + weight/ab;
   - `default` → catch-all;
   - fallback → `default_action` кампании.
   - User binding (`binding.py`) — returning visitor идёт в bound stream/LP/offer.
   - Conversion cap (`conversion_cap.py`) — оффер с достигнутым cap → alternative.

3. **`clicks.record_click()`** — INSERT в `clicks`, upsert `visitors`, инкремент
   `stats_clicks_daily` (как `reg_*_totals` в open-erp).

4. **`placeholders.substitute()`** — подстановка макросов в target URL.

5. **Ответ** — HTTP 302 (или JSON при `?log=1`, `?dry_run=1`, `Accept: application/json`).

### ClickIngestor

```python
class ClickIngestor(Protocol):
    def handle(self, conn, *, campaign_slug, params, ip, user_agent, ...) -> IngestResult: ...
```

`SyncIngestor` — синхронная запись. Будущий `QueuedIngestor` — та же сигнатура,
запись в очередь/ClickHouse.

### Rate limiting

- `/click`, `/click_api/v3` — 600 req/min на IP.
- `/postback` — 120 req/min на IP.

Реализация: `core/ratelimit.py` (in-memory, per-process).

### Visitor cookie

При первом клике устанавливается `ot_visitor=<click_id>` (httponly, 30 дней)
для режима уникальности `cookie`.

---

## Потоки и фильтры

### Типы потоков (`stream_type`)

| Тип | Поведение |
|---|---|
| `forced` | Перехватывает трафик первым (по position), игнорирует weight regular |
| `regular` | Стандартный поток с фильтрами и ротацией |
| `default` | Catch-all, когда ни один regular не подошёл |

### Режимы ротации (`mode`)

| Режим | Описание |
|---|---|
| `without_rotation` | Первый подходящий поток по position |
| `weight` | Распределение по весам между подходящими |
| `ab` | A/B split (alias weight) |

### Caps и расписание

- **Caps** на потоке: `total` / `hour` / `day` — лимит кликов; при превышении поток пропускается.
- **Расписание**: окно по `dow` (0=пн) и `hour` (0..23).

### Фильтры

Условие: `{"field", "op", "value", "is_negate"}` в `cmp_stream_filters`.

**Логика:** `filter_logic` на потоке — `and` (все условия) или `or` (любое).

**Поля контекста:**

| Категория | Поля |
|---|---|
| Гео | country, region, city, isp, asn, connection_type |
| Устройство | device_type, brand, model, os, os_version, browser, browser_version, language |
| Защита | is_anonymous_proxy, is_anonymous, ua, ip |
| Атрибуция | keyword, source, creative, sub_id_1..30 |
| Время | hour, dow |
| Уникальность | uniqueness (unique/non-unique, scope campaign/stream/global) |

**Операторы:** `eq`, `ne`, `in`, `not_in`, `contains`, `regex`, `gt`, `lt`, `range`,
`version_min`, `version_max`, `ip_in`, `is_empty`.

```python
from opentracker.core.filters import evaluate, evaluate_any

evaluate(conditions, context, logic="and")  # все условия
evaluate_any(conditions, context)           # OR
```

---

## Placeholders

Модуль: `core/placeholders.py`.

| Синтаксис | Описание |
|---|---|
| `{name}` | URL-encoded значение |
| `{_name}` | Сырое значение без encoding |
| `{random:lo,hi}` | Случайное целое |
| `{date:Y-m-d}` | Текущая дата (strftime) |

Доступные имена: `subid`, `click_id`, `external_id`, `campaign_id`, `campaign_name`,
`source`, `keyword`, `creative`, `sub_id_1`…`sub_id_30`, `country`, `region`, `city`,
`browser`, `os`, `device_type`, `stream_id`, `offer_id`, `landing_id`, `revenue`,
`status`, `transaction_id`, ...

```python
from opentracker.core.placeholders import substitute, build_values

url = substitute("https://net.com/?cid={sub_id_5}&tid={click_id}", click_id, context)
```

---

## Postback

Точка входа: `GET|POST /postback` → `postback.process_postback()`.

### Параметры (с псевдонимами)

| Параметр | Псевдонимы |
|---|---|
| click_id | subid, sub_id_1 |
| transaction_id | tid, order_id |
| payout / revenue | cost, sum |
| status | — |

### Маппинг статусов

| Входящий | Внутренний |
|---|---|
| sale, approved, paid | sale |
| lead, pending, trial | lead |
| reject, declined, refunded | reject |
| rebill, recurring | rebill |

`reject` не увеличивает revenue. Дедуп по `(click_id, transaction_id)` — повтор
возвращает `{"status": "duplicate"}`.

### Pixel fallback

`GET /pixel.gif?click_id=...&payout=...` — прозрачный GIF 1×1, тот же `process_postback()`.

После записи конверсии:
- инкремент `stats_conversions_daily`;
- `outgoing_postback.fire()` к источнику (если настроен);
- глобальный webhook (`webhooks.py`).

---

## Outgoing S2S

Модуль: `core/outgoing_postback.py`.

Настройка в `cat_traffic_sources`:

- `outgoing_postback_url` — шаблон с placeholders;
- `outgoing_status_filter` — JSON `["sale","lead"]` (пусто = sale, lead, rebill);
- `external_id_param` — имя параметра click ID источника (default: `external_id`).

Лог отправок — таблица `outgoing_postbacks`.

---

## Traffic log и симуляция

Модуль: `core/traffic_log.py`.

При ingest собирается пошаговый лог:

```
Checking stream #3 → filter "country": rejected
Checking stream #5 → cap: exceeded
Stream #7 → accepted
```

**Включение:**
- `GET /click/{slug}?log=1` — JSON-ответ с `log[]`, запись в `traffic_logs`;
- `GET /click/{slug}?dry_run=1` — без записи в `clicks` / `stats_*`;
- `GET /api/v1/campaigns/{id}/simulate` — Admin API dry-run;
- `GET /api/v1/campaigns/{id}/traffic-logs` — последние N логов.

UI: кнопка «Симуляция» на странице кампании в админке.

---

## Click API v3

Server-side ingest без 302 через трекер (аналог Keitaro KClient).

```
GET /click_api/v3?token=<campaign_token>&info=1&log=1
```

| Параметр | Описание |
|---|---|
| `token` | `cmp_campaigns.click_api_token` (не Admin API token) |
| `info` | Включить блок `info` (subid, stream_id, is_bot, uniqueness) |
| `log` | Traffic log |
| `dry_run` | Без записи |
| `force_redirect_offer` | Редирект в теле ответа |
| `uniqueness_cookie` | Передать visitor cookie |

Ответ JSON: `{headers, info, log, body, status}`.

Токен генерируется при создании кампании; ротация — в админке или API.

---

## Статистика и отчёты

Модуль: `core/stats.py`.

### build_chart_payload()

```python
build_chart_payload(
    conn,
    *,
    campaign_id=None,
    date_from="2026-07-01",
    date_to="2026-07-31",
    group_by="date",          # 10 измерений
    date_mode="conversion",   # click | conversion
) -> {
    "kpis": [{"key", "label", "value", "format"}, ...],
    "trend": {"labels", "clicks", "conversions", "revenue"},
    "distribution": {"labels", "values"},
    "rows": [{"group", "clicks", "unique_clicks", "conversions", "cr", "epc", "roi", ...}],
}
```

**Группировки:** date, campaign, stream, offer, country, source, keyword, os, browser, device.

**date_mode:**
- `click` — метрики по дате клика;
- `conversion` — по дате postback (по умолчанию в API).

### Drill-down

```python
build_drilldown_payload(conn, levels="campaign,stream,offer", ...)
```

Вложенное дерево до 3 уровней. Эндпоинты:
- `GET /api/stats/drilldown`
- `GET /api/v1/reports/drilldown`

### Метрики

| Метрика | Формула |
|---|---|
| CR | conversions / clicks × 100 |
| EPC | earnings / clicks |
| CPC | spend / clicks |
| RPC | revenue / clicks |
| ROI | (revenue − spend) / spend × 100 |
| CPA | spend / conversions |

Деньги в API — minor units; в UI — через Jinja-фильтр `money`.

### Экспорт

- `GET /stats/export.xlsx`
- `GET /admin/clicks/export.csv`, `/export.xlsx`
- `GET /admin/conversions/export.csv`, `/export.xlsx`

---

## Интеграции

Модуль: `core/integrations.py`.

### Пресеты

JSON в `integrations/templates/`:

- `affiliate_networks.json` — ExoClick, PropellerAds, Generic, ...
- `traffic_sources.json` — Facebook, Google Ads, ExoClick, ...

Каждый пресет: `slug`, `offer_url_template`, `postback_template`, `param_aliases`,
опционально `cost_sync` для автоимпорта расходов.

```python
create_network_from_preset(conn, slug="exoclick", name="My ExoClick")
create_source_from_preset(conn, slug="facebook", name="FB Main", api_key="...")
```

Новый пресет — только JSON, код не трогаем.

### Cost import

```
POST /api/integrations/cost-import/{source_id}?date_from=2026-07-01&date_to=2026-07-02
```

Тянет дневной spend из API источника, распределяет на `stats_clicks_daily.spend_minor`.

---

## Публичное API

Без аутентификации (кроме campaign token в Click API v3).

### Click

```
GET /click/{campaign_slug}?source=fb&sub_id_1=123&log=1&dry_run=1
```

Зарезервированные query-параметры: `log`, `dry_run`, `country` (override для тестов).

### Postback

```
GET /postback?click_id=<id>&payout=15.50&status=sale&tid=tx001
POST /postback  (form или JSON body)
```

### LP API

```
GET  /lp/visit?click_id=<id>
     → {"offer_url": "...", "click_id": "..."}

POST /lp/register-click?campaign_slug=my-camp&source=push
     → {"click_id": "..."}
```

### Stats JSON

```
GET /api/stats/activity-data?group_by=country&date_from=...&date_to=...&date_mode=click
GET /api/stats/drilldown?levels=campaign,stream,offer&date_from=...
```

### Integrations helpers

```
GET  /api/integrations/network-presets
GET  /api/integrations/traffic-source-presets
POST /api/integrations/networks/from-preset
POST /api/integrations/sources/from-preset
POST /api/integrations/cost-import/{source_id}
```

### Health

```
GET /health  → {"status": "ok"}
```

---

## Admin API

Префикс: `/api/v1`. Аутентификация: `Authorization: Bearer <api_token>`.

Токен: `opentracker make-token admin@example.local`

### Эндпоинты

| Метод | Путь | Описание |
|---|---|---|
| GET | `/whoami` | Текущий пользователь |
| GET | `/campaigns` | Список кампаний |
| GET | `/campaigns/{id}` | Кампания |
| POST | `/campaigns` | Создать |
| PATCH | `/campaigns/{id}` | Обновить |
| DELETE | `/campaigns/{id}` | Удалить (+ streams, filters) |
| GET | `/campaigns/{id}/streams` | Потоки кампании |
| POST | `/campaigns/{id}/streams` | Создать поток |
| GET | `/campaigns/{id}/simulate` | Dry-run ingest |
| GET | `/campaigns/{id}/traffic-logs` | Traffic logs |
| GET | `/offers` | Список офферов |
| POST | `/offers` | Создать оффер |
| GET | `/clicks` | Список кликов (`?campaign_id=`) |
| GET | `/clicks/{click_id}` | Клик + geo/device JSON |
| GET | `/conversions` | Список конверсий |
| GET | `/reports/stats` | `build_chart_payload` |
| GET | `/reports/drilldown` | Drill-down дерево |
| GET | `/reports/summary` | Dashboard summary |

Деньги в ответах — minor units. JSON-колонки (`tags`, `countries`) декодируются автоматически.

### Пример

```bash
TOKEN=$(opentracker make-token admin@example.local)

curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8080/api/v1/campaigns" | jq

curl -s -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8080/api/v1/reports/stats?group_by=stream&date_mode=conversion" | jq
```

### RBAC

Роли в `sys_users.role`: `admin`, `manager`, `viewer`.
`require_write_access()` / `require_delete_access()` в `security.py` — хуки для будущего per-campaign RBAC.

---

## Админ-UI

Префикс: `/` (после логина). Сессия через cookie + `itsdangerous`.

| Раздел | Маршруты |
|---|---|
| Дашборд | `/` |
| Кампании | `/campaigns`, `/campaigns/{id}`, `/streams/{id}` |
| Офферы | `/offers`, `/offers/{id}` |
| Лендинги | `/landings` |
| Сети | `/networks` |
| Источники | `/sources`, `/sources/{id}` |
| Клики | `/clicks`, export CSV/XLSX |
| Конверсии | `/conversions`, export CSV/XLSX |
| Статистика | `/stats` |
| Домены | `/domains` |
| Настройки | `/settings` |

Локаль: `/set-locale/{ru|en}` или переключатель 🌐 в шапке.

---

## CLI

```bash
opentracker init-db              # CREATE TABLE + default admin
opentracker upgrade-db           # sync_schema_columns + migrations
opentracker seed-demo            # демо-данные
opentracker run [--host] [--port] [--reload]
opentracker set-password <email> <password>
opentracker make-token <email>   # rotate + print API token
opentracker download-geoip [--license-key KEY]
opentracker compile-translations
```

---

## Конфигурация

`config.py` → `Settings`:

```python
@dataclass(frozen=True)
class Settings:
    database_url: str          # OPENTRACKER_DATABASE_URL
    secret_key: str            # OPENTRACKER_SECRET_KEY or data/.secret_key
    default_locale: str        # OPENTRACKER_DEFAULT_LOCALE
    geoip_dir: Path            # OPENTRACKER_GEOIP_DIR
    data_dir: Path             # data/
    locales_dir: Path          # locales/
```

GeoIP: положить `GeoLite2-City.mmdb` и `GeoLite2-ASN.mmdb` в `geoip/`.
Без баз гео-фильтры не работают (поля пустые).

---

## i18n

- Каталоги: `locales/{ru,en}/LC_MESSAGES/messages.po`
- Исходный язык: **ru** (ru = 1:1, en = перевод)
- Шаблоны: `{{ _('Строка') }}`
- Компиляция: `opentracker compile-translations`
- Выбор локали: `web/locale.py` (cookie `lang` → Accept-Language → default)

---

## Тестирование

```bash
python -m pytest -q              # 200 тестов
python -m pytest tests/test_ingest.py -v
ruff check src/opentracker tests
```

**Изоляция:** `tests/conftest.py` — module-scoped SQLite (`data/test_<module>.db`).

**Покрытие по областям:**

| Область | Файл(ы) |
|---|---|
| Детект | test_detection.py |
| Фильтры | test_filters.py |
| Ingest / streams | test_ingest.py, test_streams.py |
| Postback | test_postback.py |
| Placeholders | test_placeholders.py |
| Traffic log | test_traffic_log.py |
| Click API v3 | test_click_api.py |
| Outgoing postback | test_outgoing_postback.py |
| Stats / drilldown | test_stats.py |
| Admin CRUD | test_admin.py |
| Admin API | test_api.py |
| LP API | test_landings.py |
| Интеграции | test_integrations.py |
| Hardening | test_hardening.py |

---

## Деплой

Минимальный production-запуск (без Docker, по решению проекта):

```bash
pip install -e ".[postgres]"    # при необходимости
export OPENTRACKER_DATABASE_URL="postgresql://..."
export OPENTRACKER_SECRET_KEY="..."   # обязательно задать вручную
opentracker init-db
opentracker run --host 0.0.0.0 --port 8080
```

Рекомендации:

- Reverse proxy (nginx/caddy) с TLS перед Uvicorn.
- `X-Forwarded-For` для корректного IP (используется в ingest и rate-limit).
- PostgreSQL при >10k кликов/день; ClickHouse — фаза C в roadmap.
- Регулярный backup `data/open_tracker.db` или PG dump.
- Сменить пароль дефолтного админа сразу после `init-db`.

Sizing (ориентир Keitaro): 4 GB RAM / 2 CPU до ~100k кликов/день на SQLite/PG.

---

## Расширение

### Добавить отчёт

1. Функция в `core/stats.py`: `(conn, *, date_from, date_to, ...) -> dict`.
2. Подключить в `build_chart_payload()` или отдельный route.
3. Шаблон `reports/generic.html` для табличных отчётов.

### Добавить интеграцию

1. Запись в `integrations/templates/*.json`.
2. `create_*_from_preset()` подхватит автоматически.
3. Для cost sync — блок `cost_sync` с `kind`, `endpoint`, field mapping.

### Добавить фильтр / оператор

1. Предикат в `filters.py` → `OPERATORS` dict.
2. Поле должно быть в `build_click_context()`.
3. UI редактора потоков подхватит список полей из константы.

### Добавить ingest-бэкенд

1. Класс, реализующий `ClickIngestor`.
2. Подключить в `web/app.py` вместо `SyncIngestor()` (или через factory по settings).

### Добавить таблицу

1. `Table(...)` в `schema.py` в нужной секции.
2. `sync_schema_columns()` добавит колонки на upgrade-db.
3. Для сложных миграций данных — отдельная функция `migrate_*()` в `schema.py`.

---

## Ссылки

- [README](../README.md) — быстрый старт для разработчиков
- [user-manual.md](../user-manual.md) — онбординг пользователя
- [open-tracker-plan.md](../open-tracker-plan.md) — дорожная карта
- [Keitaro Docs](https://docs.keitaro.io/)
