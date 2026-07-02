# Open Tracker — план доработки (post-MVP)

Поэтапный план развития open-tracker на основе анализа [документации Keitaro](https://docs.keitaro.io/).
MVP завершён — см. [`open-tracker-plan.md`](open-tracker-plan.md).

**Цель:** закрыть разрыв с Keitaro в операционных инструментах арбитражника (отладка потоков,
сквозная передача параметров, outgoing S2S, продвинутая ротация и аналитика), сохраняя
архитектурные принципы проекта (монолит, SQLAlchemy Core, `ClickIngestor`, `build_chart_payload`).

---

## Сводка: что уже есть vs Keitaro

| Область | Keitaro | Open Tracker (MVP) | Статус |
|---|---|---|---|
| Кампании + потоки | Flows, caps, расписание | `cmp_streams`, `resolve_stream()` | ✅ |
| Ротация LP/offer | Weight-based split | `weight` / `ab`, `cmp_stream_targets` | ✅ |
| Фильтры | Geo, device, UA, IP, параметры | 25 полей × 12 операторов | ✅ |
| Postback (входящий) | S2S, дедуп по tid | `postback.py`, sale/lead/reject/rebill | ✅ |
| Уникальность | Cookie / IP / fingerprint | `uniqueness_mode`, `visitors` | ✅ |
| Отчёты | CR/EPC/CPC/ROI, группировки | `build_chart_payload()`, 10 измерений | ✅ |
| Интеграции | Пресеты сетей/источников | JSON-шаблоны + cost import | ✅ |
| Admin API | REST + Bearer | `/api/v1/*` | ✅ |
| Click lookup API | Click API v3 (удалённый ingest) | `GET /api/v1/clicks/{id}` (только чтение) | ⚠️ частично |
| Traffic log | Лог прохождения фильтров | — | ❌ |
| Типы потоков | Forced / Regular / Default | catch-all = последний по position | ❌ |
| User binding | Привязка к stream/LP/offer | Независимый random на каждый клик | ❌ |
| Placeholders | ~40+ макросов | 6 макросов в `substitute_macros()` | ❌ |
| Outgoing S2S | Postback к источнику при конверсии | Глобальный JSON-webhook | ❌ |
| Conversion cap | На оффере, с alternative offer | Caps только на потоке (клики) | ❌ |
| Drill-down отчёты | Дерево до 5 уровней | Плоская группировка | ❌ |
| Custom metrics | Формулы (uCR и т.д.) | Фиксированные KPI | ❌ |
| Лендинги Local/Preload | ZIP-хостинг, прокси без редиректа | Redirect + LP API | ❌ |
| Flow monitoring | Проверка URL, автоотключение | `health_ok` без cron | ❌ |

---

## Фаза A — «как Keitaro для арбитражника»

*Оценка: 2–4 недели. Максимальная польза при минимальном diff.*

### A1. Traffic Log + Traffic Simulation

**Референс Keitaro:** [Flows → Traffic Log](https://docs.keitaro.io/en/campaigns-and-streams/streams.html),
[Filters → тестирование](https://docs.keitaro.io/en/campaigns-and-streams/filtering.html),
[Click API v3 `log`](https://docs.keitaro.io/en/development/click-api.html).

**Задача:** при ingest собирать пошаговый лог решений движка потоков:

```
Checking stream #3 → filter "country": rejected
Checking stream #5 → cap: exceeded
Stream #7 → accepted
```

**Реализация:**
- `core/traffic_log.py` — сбор шагов в `resolve_stream()` и `filters.evaluate()`
- Флаг `?log=1` на `/click/{slug}` и в Admin API
- **Traffic Simulation** — dry-run ingest без записи в `clicks` / `stats_*` (отдельный
  endpoint или `?dry_run=1`)
- UI: вкладка «Traffic log» в кампании + просмотр последних N записей

**Точки в коде:** `core/streams.py`, `core/ingest.py`, `web/app.py`, `web/admin.py`

**Критерий готовности:** можно объяснить, почему клик не попал в нужный поток, без SQL.

---

### A2. Типы потоков: Forced / Regular / Default

**Референс Keitaro:** [Flows — типы](https://docs.keitaro.io/en/campaigns-and-streams/streams.html).

**Задача:** явная семантика потоков вместо «последний = catch-all».

**Реализация:**
- Колонка `stream_type` в `cmp_streams`: `forced` / `regular` / `default`
- Изменить `resolve_stream()`:
  1. Forced (по `position`)
  2. Regular (с weight/binding — binding в фазе B)
  3. Default
  4. `default_action` кампании
- UI: выбор типа в редакторе потока
- Миграция: существующие потоки → `regular`, последний → `default`

**Критерий готовности:** forced-поток перехватывает трафик до regular независимо от position regular.

---

### A3. Расширенные placeholders (макросы)

**Референс Keitaro:** [Placeholders](https://docs.keitaro.io/en/landing-pages-and-offers/placeholders.html),
[S2S postback placeholders](https://docs.keitaro.io/en/campaigns-and-streams/s2s-postback-placeholders.html).

**Задача:** единая подстановка макросов для offer URL, лендингов, outgoing postback.

**Реализация:**
- `core/placeholders.py` — реестр макросов из `context` + geo/device + campaign meta
- Минимальный набор v1:
  - `{subid}`, `{click_id}`, `{external_id}`, `{campaign_id}`, `{campaign_name}`
  - `{source}`, `{keyword}`, `{creative}`, `{sub_id_1}` … `{sub_id_30}`
  - `{country}`, `{region}`, `{city}`, `{browser}`, `{os}`, `{device_type}`
  - `{stream_id}`, `{offer_id}`, `{landing_id}`
  - `{random:min,max}`, `{date:Y-m-d}`
  - `{_name}` — сырое значение без URL-encoding
- Заменить `substitute_macros()` в `clicks.py` на вызов `placeholders.substitute()`
- Документация макросов в `user-manual.md`

**Критерий готовности:** параметры источника проходят сквозь трекер в URL оффера через `{sub_id_N}`.

---

### A4. Outgoing S2S postback к источнику трафика

**Референс Keitaro:** [Traffic source S2S postback](https://docs.keitaro.io/en/traffic-sources/traffic-source-postback.html),
[Passing traffic source parameters](https://docs.keitaro.io/en/traffic-sources/passing-traffic-source-parameters.html).

**Задача:** при конверсии отправлять postback обратно в Facebook/ExoClick и т.д.

**Реализация:**
- Поля в `cat_traffic_sources`:
  - `outgoing_postback_url` (шаблон с placeholders)
  - `outgoing_status_filter` (JSON: какие статусы слать)
  - `external_id_param` (имя параметра click ID источника, по умолчанию `external_id`)
- `core/outgoing_postback.py` — fire-and-forget HTTP GET после `record_conversion()`
- Таблица `outgoing_postbacks` — лог отправок (URL, response code, error)
- UI: настройка в форме источника + просмотр лога отправок
- Заменить/дополнить глобальный webhook из `webhooks.py`

**Критерий готовности:** конверсия → HTTP-запрос к источнику с `{external_id}` и `{revenue}`.

---

### A5. Click log + Conversion log (UI)

**Референс Keitaro:** [Click log](https://docs.keitaro.io/en/reports/clicks-report.html),
[Conversion log](https://docs.keitaro.io/en/conversions-and-postback/conversions-report.html).

**Задача:** полноценные логи с фильтрами, выбором колонок и экспортом.

**Реализация:**
- Расширить `core/click_log.py` — больше фильтров (country, sub_id, is_unique)
- `core/conversion_log.py` — аналог для `conversions`
- Admin UI: `/admin/clicks`, `/admin/conversions` (улучшить существующий list)
- Фильтры: campaign, stream, date range, status, click_id
- Экспорт CSV (уже есть `clicks_to_csv`) + XLSX через `export.py`
- Pagination + limit/offset

**Критерий готовности:** арбитражник находит клик/конверсию и экспортирует без SQL.

---

## Фаза B — «оптимизация кампаний»

*Оценка: 4–6 недель.*

### B1. User Binding (привязка visitor → stream/LP/offer)

**Референс Keitaro:** [Split Testing — User Binding](https://docs.keitaro.io/en/campaigns-and-streams/split-landing-pages-and-offers.html).

**Задача:** при weight-ротации повторные визиты идут в тот же stream/LP/offer.

**Реализация:**
- Поля в `visitors` или JSON в cookie: `bound_stream_id`, `bound_landing_id`, `bound_offer_id`
- Флаг `binding_enabled` на кампании
- В `resolve_stream()`: если binding есть — использовать его (weight=0% не ломает bound)
- Опция сброса binding по TTL (`cookie_ttl_hours`)

**Критерий готовности:** A/B-тест стабилен для returning visitor.

---

### B2. Conversion Cap на оффере

**Референс Keitaro:** [Conversion Cap](https://docs.keitaro.io/en/landing-pages-and-offers/conversion-cap.html).

**Задача:** дневной лимит конверсий на оффер с alternative offer.

**Реализация:**
- Поля в `cat_offers`: `cap_daily`, `cap_timezone`, `alternative_offer_id`
- Счётчик из `stats_conversions_daily` по `offer_id` + `status`
- В `_pick_stream_target()` / `resolve_stream()`: пропуск оффера при достижении cap
- UI: индикатор cap (зелёный/красный/синий как в Keitaro)
- Опция `allow_upsells` — rebill не считается в cap, но увеличивает revenue

**Критерий готовности:** при cap трафик уходит на alternative offer автоматически.

---

### B3. Click API v3 (удалённый ingest)

**Референс Keitaro:** [Click API](https://docs.keitaro.io/en/development/click-api.html).

**Задача:** server-side ingest без редиректа через трекер (KClient-аналог).

**Реализация:**
- `GET /click_api/v3?token=...&info=1&log=1`
- Campaign token в `cmp_campaigns` (отдельно от Admin API token)
- JSON-ответ: `headers`, `info` (sub_id, stream_id, is_bot, uniqueness), `log`, `uniqueness_cookie`
- `force_redirect_offer=1` — редирект в body
- Переиспользовать `SyncIngestor` + traffic log из A1

**Критерий готовности:** PHP/WordPress-клиент получает subid и offer URL без 302 через трекер.

---

### B4. Отчёты: conversion date + drill-down

**Референс Keitaro:** [Create report](https://docs.keitaro.io/en/reports/custom-report.html),
[Drill-down reports](https://docs.keitaro.io/en/maintenance/drilldowns.html),
[Conversion log — дата](https://docs.keitaro.io/en/conversions-and-postback/conversions-report.html).

**Задача:** отчёты по дате конверсии и многоуровневая аналитика.

**Реализация:**
- `date_mode=click|conversion` в `build_chart_payload()`
- Drill-down API: вложенные `group_by` (до 3 уровней в v1: campaign → stream → offer)
- UI: переключатель режима даты + expandable rows в `/stats`
- Предупреждение в UI: расхождение click-date vs conversion-date stats

**Критерий готовности:** ROI по дате postback совпадает с conversion log.

---

### B5. Фильтры: OR-группы, uniqueness filter, @empty

**Референс Keitaro:** [Filters](https://docs.keitaro.io/en/campaigns-and-streams/filtering.html).

**Задача:** гибкая логика фильтров как в Keitaro.

**Реализация:**
- `filter_logic` на потоке: `and` / `or` (или группы условий в JSON)
- Фильтр `uniqueness` — unique/non-unique в scope: campaign / stream / global
- Оператор `@empty` / `is_empty` для пустых параметров
- `evaluate_any()` уже есть в `filters.py` — подключить в UI редактора потоков

**Критерий готовности:** схема «Facebook OR Instagram» настраивается без дублирования потоков.

---

## Фаза C — «enterprise и масштаб»

*Backlog. Приоритет — по нагрузке и запросам пользователей.*

### C1. Производительность: QueuedIngestor + ClickHouse

**Референс Keitaro:** [ClickHouse](https://docs.keitaro.io/), sizing table (4 GB / 2 CPU до 100k кликов/день).

**Задача:** выдерживать >100k–500k кликов/день.

**Реализация:**
- `QueuedIngestor` — запись в очередь (Redis/RQ или in-process batch)
- `ClickRepository` — абстракция чтения сырых кликов (SQLite/PG → ClickHouse)
- Рекомендации по sizing в `docs/developer.md`
- Бенчмарк-тест ingest

---

### C2. Лендинги: Local / Preload / Redirect

**Референс Keitaro:** [Local](https://docs.keitaro.io/en/landing-pages-and-offers/landing-page-local.html),
[Preload](https://docs.keitaro.io/en/landing-pages-and-offers/landing-page-preload.html).

**Задача:** хостинг LP на трекере и прокси без редиректа.

**Реализация:**
- `landing_type`: `redirect` | `preload` | `local`
- Local: загрузка ZIP, раздача `index.html`, JS adapter
- Preload: httpx fetch + rewrite `<base href>` + placeholders `{offer}`
- Execution timeout (как в Keitaro — до 9 сек)

---

### C3. Flow monitoring

**Референс Keitaro:** [Edition plans — Flow monitoring](https://docs.keitaro.io/en/site/edition-plans.html).

**Задача:** cron-проверка URL офферов/лендингов, автоотключение потока.

**Реализация:**
- CLI: `opentracker check-health`
- Расширить `health_ok` / `health_checked_at` на потоки
- Действия при падении: disable stream / swap URL / webhook
- UI: статус health в списке офферов

---

### C4. Custom metrics + conversion types

**Референс Keitaro:** [Custom metrics](https://docs.keitaro.io/en/settings/custom-metrics.html).

**Задача:** пользовательские формулы и типы конверсий.

**Реализация:**
- Таблица `sys_custom_metrics` (formula, format)
- Таблица `sys_conversion_types` (slug, label)
- Парсер формул: `#clicks`, `#conversions`, `#unique_clicks`, арифметика
- uCR = `conversions / unique_clicks * 100` из коробки

---

### C5. CAPI-интеграции (Facebook / Google / TikTok)

**Референс Keitaro:** [Facebook Conversions](https://docs.keitaro.io/), Google Ads, TikTok.

**Задача:** server-side отправка событий в рекламные сети.

**Реализация:**
- Расширить `cmp_integrations` (kind: `facebook_capi`, `google_ads`, `tiktok`)
- Отправка при конверсии с маппингом статусов
- UI: настройка pixel ID / access token

---

### C6. Прочее (низкий приоритет)

| Задача | Референс Keitaro |
|---|---|
| Black/White lists (IP/UA) | Reports → Black and White lists |
| Cleaning statistics | Cleaning statistics |
| Multioffers (один LP → N офферов) | Multioffers |
| Landing pages editor | Landing pages editor |
| Team permissions (per-campaign) | User permissions |
| Geo profiles | Geo profiles |
| GTM server-side | Campaign integrations |
| Мульти-тенантность | — |
| Поведенческий антибот | — |

---

## Порядок реализации (рекомендуемый)

```
Фаза A (параллельно где возможно):
  A1 Traffic Log ──┐
  A2 Stream types ─┼── A3 Placeholders ── A4 Outgoing S2S
  A5 Click/Conv log┘

Фаза B (после A):
  B1 User Binding
  B2 Conversion Cap
  B3 Click API v3  (зависит от A1)
  B4 Drill-down reports
  B5 Filter OR/uniqueness

Фаза C (по необходимости):
  C1 Performance
  C2 Landings Local/Preload
  C3 Flow monitoring
  C4 Custom metrics
  C5 CAPI
  C6 Misc
```

**Первая задача для старта:** **A1 Traffic Log** — минимальный diff, максимальная польза при настройке кампаний.

---

## Принципы реализации (не менять)

1. Чистые функции с `Connection`; без ORM.
2. Новый ingest — только через `ClickIngestor` Protocol.
3. Новые отчёты — через `build_chart_payload()` или отдельные функции в `core/stats.py`.
4. Пресеты интеграций — JSON-шаблоны, без правки кода.
5. Каждая фаза — с тестами (pytest) и ruff clean.
6. i18n: все строки UI через `_('...')`, ru + en.

---

## Ссылки

- [Keitaro Docs](https://docs.keitaro.io/)
- [MVP план](open-tracker-plan.md)
- [Руководство разработчика](docs/developer.md)
- [User manual](user-manual.md)
