# Open Tracker — план и дорожная карта

Открытый self-hosted аналог Keitaro Tracker для арбитража трафика и CPA-маркетинга.
В одном технологическом ключе с `open-erp` и `open-board` (Python 3.11 + FastAPI +
Jinja2 + SQLAlchemy 2.0 Core, статистика через `build_chart_payload()` → Chart.js).

---

## Статус: ✅ MVP завершён (все 13 этапов)

| Этап | Содержание | Тесты |
|---|---|---|
| 0 | Каркас проекта | — |
| 1 | Доменная модель и схема БД (22 таблицы) | — |
| 2 | Детект: GeoIP / Device / Bot | 14 |
| 3 | Движок фильтров (12 операторов) | 37 |
| 4 | Ingest: приём клика, выбор потока, редирект (`SyncIngestor`) | 6 |
| 5 | S2S Postback и трекинг конверсий (дедуп) | 15 |
| 6 | Интеграции (пресеты сетей/источников, cost import) | 17 |
| 7 | Отчёты и статистика (`build_chart_payload`, 10 группировок) | 6 |
| 8 | Лендинги и LP API | 7 |
| 9 | Админ-UI CRUD + i18n (ru/en) | 13 |
| 10 | Admin API (REST JSON, Bearer-токен) | 12 |
| 11 | Защита/лимиты/расписания + hardening (rate-limit, audit, Click API) | 7 |
| 12 | Демо-данные, 134 теста, ruff чист | — |
| 13 | Документация (README, user-manual.md, docs/developer.md) | — |

**Итого: 134 теста зелёные, ruff чист.**

## Что реализовано (полный конвейер)

- **Inbound**: `GET /click/{slug}` → детект → выбор потока (фильтры + расписание
  + caps) → запись клика + visitor + daily-totals → 302 с подстановкой макросов.
- **Conversions**: `GET|POST /postback` (дедуп по `(click_id, transaction_id)`,
  маппинг статусов), `GET /pixel.gif` (image fallback).
- **Landings**: LP API (`/lp/register-click`, `/lp/visit`).
- **Admin**: CRUD кампаний/потоков (визуальный редактор фильтров) +
  офферы/лендинги/сети/источники, пресеты одним кликом.
- **API**: `/api/v1/*` REST (Bearer-токен) — campaigns/streams/offers,
  clicks/conversions, reports.
- **Статистика**: дашборд + `/stats` (KPI/графики/таблица, 10 группировок) + JSON API.
- **i18n**: ru/en, переключатель 🌐.
- **Hardening**: rate-limiting (/click 600/мин, /postback 120/мин), audit-лог.

## Архитектурные принципы

1. Server-rendered монолит, без SPA и сборки; CDN для Tailwind/HTMX/Alpine/Chart.js.
2. SQLAlchemy 2.0 Core; идиома `_table(conn, name)` + `engine._opentracker_metadata`.
3. Чистые функции, принимающие `Connection`; транзакция через `transaction(engine)`.
4. Статистика = `build_chart_payload()` → JSON в Chart.js; sparse SQL GROUP BY +
   Python zero-fill; инкрементальные `stats_*_daily` totals.
5. Ingest за интерфейсом `ClickIngestor` (Protocol) — точка роста на очередь/ClickHouse.
6. Typer CLI, ruff (`E,F,I,UP,B`, line 100, py311), pytest; тесты изолированы БД-на-модуль.
7. Новый ingest — только через `ClickIngestor` Protocol.
8. Новые отчёты — через `build_chart_payload()` или отдельные функции в `core/stats.py`.
9. Пресеты интеграций — JSON-шаблоны, без правки кода.
10. Каждая фаза доработки — с тестами (pytest) и ruff clean.
11. i18n: все строки UI через `_('...')`, ru + en.

## Решения (зафиксированы)

- **БД**: SQLite по умолчанию + PostgreSQL опционально (один движок). ClickHouse
  отложен; `ClickIngestor`/`ClickRepository` — точка роста.
- **Ingest**: синхронная запись в MVP (`SyncIngestor`).
- **i18n**: двуязычный ru/en через Babel/gettext.
- **Деплой**: без Docker (по запросу пользователя) — venv + `opentracker run`.
- Лицензия: AGPL-3.0-or-later.

## Метрики и формулы

CR = conv/clicks·100 · EPC = earnings/clicks · CPC = spend/clicks ·
RPC = revenue/clicks · ROI = (revenue−spend)/spend·100 · CPA = spend/conv.
Кампания прибыльна при EPC > CPC.

---

## Дальнейшее развитие (post-MVP)

Поэтапный план развития на основе анализа [документации Keitaro](https://docs.keitaro.io/).

**Цель:** закрыть разрыв с Keitaro в операционных инструментах арбитражника (отладка потоков,
сквозная передача параметров, outgoing S2S, продвинутая ротация и аналитика), сохраняя
архитектурные принципы проекта.

### Сводка: что уже есть vs Keitaro

| Область | Keitaro | Open Tracker | Статус |
|---|---|---|---|
| Кампании + потоки | Flows, caps, расписание | `cmp_streams`, `resolve_stream()` | ✅ |
| Ротация LP/offer | Weight-based split | `weight` / `ab`, `cmp_stream_targets` | ✅ |
| Фильтры | Geo, device, UA, IP, параметры | 25 полей × 12 операторов + OR-логика + `@empty` | ✅ |
| Postback (входящий) | S2S, дедуп по tid | `postback.py`, sale/lead/reject/rebill | ✅ |
| Уникальность | Cookie / IP / fingerprint | `uniqueness_mode`, `visitors`, фильтр по scope | ✅ |
| Отчёты | CR/EPC/CPC/ROI, группировки | `build_chart_payload()`, 10 измерений, drill-down | ✅ |
| Интеграции | Пресеты сетей/источников | JSON-шаблоны + cost import | ✅ |
| Admin API | REST + Bearer | `/api/v1/*` | ✅ |
| Click lookup API | Click API v3 (удалённый ingest) | `GET /click_api/v3` (token, info/log/dry_run) | ✅ |
| Traffic log | Лог прохождения фильтров | `core/traffic_log.py`, `?log=1`/`?dry_run=1` | ✅ |
| Типы потоков | Forced / Regular / Default | `stream_type` в `resolve_stream()` | ✅ |
| User binding | Привязка к stream/LP/offer | `cmp_visitor_bindings`, TTL | ✅ |
| Placeholders | ~40+ макросов | `core/placeholders.py`, ~30 макросов | ✅ |
| Outgoing S2S | Postback к источнику при конверсии | `core/outgoing_postback.py` (+ глобальный webhook) | ✅ |
| Conversion cap | На оффере, с alternative offer | `core/conversion_cap.py`, cap_daily + alternative_offer_id | ✅ |
| Drill-down отчёты | Дерево до 5 уровней | 3 уровня (campaign→stream→offer), не сворачиваемо в UI | ⚠️ частично |
| Custom metrics | Формулы (uCR и т.д.) | `core/custom_metrics.py`, формулы + uCR из коробки | ✅ |
| Лендинги Local/Preload | ZIP-хостинг, прокси без редиректа | `core/landing_serve.py` | ✅ |
| Flow monitoring | Проверка URL, автоотключение | `core/health_monitor.py` + CLI, без cron-планировщика | ⚠️ частично |
| CAPI (Facebook/Google/TikTok) | Server-side события | `core/capi.py`, скоуп по кампании | ✅ |

*Фазы A, B и C2–C5 реализованы и прошли аудит (см. пометки «Известные ограничения» в
каждом разделе ниже); C1 (производительность) и C6 (прочее) сознательно отложены.*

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

**Статус:** ✅ реализовано (лог собирается в `streams._stream_passes_checks()`, а не в
`filters.evaluate()` — семантика та же, только расположение иное).

**Известные ограничения:**
- `?log=1` без `?dry_run=1` одновременно и пишет реальный клик, и возвращает JSON —
  под нагрузкой такой запрос от мониторинга засорит `traffic_logs`.
- Дневные/часовые caps при dry-run считаются по реальным данным `clicks` — это
  осознанно (симуляция должна учитывать текущую нагрузку), но стоит помнить об этом.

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

**Статус:** ✅ реализовано, включая миграцию `migrate_stream_types()`.

**Известные ограничения:**
- Миграция при каждом запуске проверяет наличие `default`-потока в кампании и
  проставляет его повторно, если такого потока нет — если админ намеренно сделал
  все потоки `regular`, после рестарта один из них снова станет `default`.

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

**Статус:** ✅ реализовано (`core/placeholders.py`, `KNOWN_MACROS`, документация в
`user-manual.md`).

**Известные ограничения:**
- Настройки ремаппинга параметров источника (`source_param`, `sub_id_params` и т.п.
  на `cat_traffic_sources`) хранятся и показываются в UI, но не применяются в
  `build_click_context()` при ingest — маппинг `utm_source → source` нужно доделать.
- Фильтр `sub_id` в логе кликов проверяет только `sub_id_1`, не `sub_id_2..30`.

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

**Статус:** ✅ реализовано. Глобальный webhook (`webhooks.py`) сохранён и срабатывает
параллельно с per-source postback (дополняет, не заменяет — расходится с
формулировкой плана, но осознанно).

**Известные ограничения:**
- HTTP-запрос синхронный (внутри транзакции постбэка), а не honest
  fire-and-forget — при недоступности источника трафика ответ на `/postback`
  задерживается на таймаут (10 c). См. также заметку в C1 (производительность).
- `status_allowed()` при явном пустом списке статусов раньше трактовал это как
  «слать всегда»; исправлено в этом ревью — теперь пустой список = не слать.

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

**Статус:** ✅ реализовано (роуты `/clicks`, `/conversions`, не под префиксом `/admin`
как в первоначальной формулировке — это единственное расхождение с планом).

**Известные ограничения:**
- Нет выбора колонок (только фиксированный набор).
- Фильтр по `country` в логе кликов делает `LIKE '%"country": "RU"%'` по
  `geo_json` вместо структурного разбора — хрупко при изменении формата JSON.
- Экспорт конверсий (CSV/XLSX) не покрыт тестами (только клики).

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

**Статус:** ✅ реализовано (`core/binding.py`, `cmp_visitor_bindings`, TTL).

**Известные ограничения:**
- Forced-потоки проверяются раньше binding — возвращающийся визитор может быть
  перехвачен forced-потоком до того, как применится его привязка.
- Просроченные привязки не удаляются из БД (просто игнорируются) — данные копятся.
- Нет теста на истечение TTL.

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

**Статус:** ✅ реализовано (`core/conversion_cap.py`). Счётчик считается напрямую по
`conversions` (с учётом timezone), а не по `stats_conversions_daily` — в этой
дневной агрегатной таблице нет колонки `offer_id`, так что вариант из плана
физически неприменим для cap per-offer; текущая реализация корректнее.

**Известные ограничения / исправлено в этом ревью:**
- 🐛 **Исправлено:** при ротации по нескольким офферам, если ВСЕ офферы в потоке
  достигли cap и ни у одного нет доступной альтернативы, код раньше тихо
  игнорировал cap и всё равно отправлял трафик на один из капнутых офферов.
  Теперь в этом случае поток возвращает «нет цели», и применяется
  `default_action` кампании (см. `core/streams.py::_pick_stream_target`).
- Только одна альтернатива (`alternative_offer_id`), без цепочек fallback.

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

**Статус:** ✅ реализовано (`GET /click_api/v3`, `core/click_api.py`).

**Известные ограничения:**
- `info.uniqueness` возвращает одно и то же значение для `campaign`/`stream`/`global`
  вместо раздельных флагов по каждому scope.
- Нет теста на `dry_run=1` в Click API v3.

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

**Статус:** ✅ реализовано (`build_drilldown_payload()`, `date_mode` в `core/stats.py`).

**Известные ограничения:**
- Строки drill-down в UI рендерятся сразу все раскрытые — визуально дерево, но
  нет collapse/expand JS (не интерактивно, как заявлено «expandable rows»).
- Клики в distribution всегда группируются по дате клика, даже при
  `date_mode=conversion` — только конверсии учитывают режим даты (это отражено в
  предупреждении в UI, но стоит иметь в виду при сравнении цифр).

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

**Статус:** ✅ реализовано (`filter_logic` and/or, `uniqueness` со scope, `@empty`/`is_empty`).

**Известные ограничения:**
- Только плоские AND/OR на уровне потока — вложенных групп условий («(A OR B) AND C»)
  из плана нет.
- Формат значения uniqueness-фильтра — свободный текст (`unique:campaign`), без
  подсказки/валидации в UI.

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

**Статус:** ❌ отложено (по запросу пользователя).

**Заметка из аудита A4/C5:** обработка `/postback` сейчас синхронно дожидается
до трёх последовательных исходящих HTTP-вызовов (глобальный webhook, outgoing
postback источнику, CAPI на каждую активную интеграцию), удерживая открытой
транзакцию БД на всё это время. При масштабировании стоит либо вынести эти
side-effects за пределы транзакции (fire-and-forget через `QueuedIngestor`-подобный
механизм), либо ограничить таймауты. Для текущей нагрузки (SQLite, разумное число
интеграций) это не блокер.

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

**Статус:** ✅ реализовано (`core/landing_serve.py`, роуты `/lp/serve`, `/lp/static`).

**Исправлено в этом ревью:**
- 🐛 **Zip-slip:** `extract_landing_zip()` распаковывал ZIP без проверки путей внутри
  архива — вредоносный ZIP с `../../` мог записать файлы вне
  `data/landings/{id}/`. Добавлена проверка каждого пути архива.
- 🐛 **Локальные лендинги с несколькими файлами были фактически не рабочими:**
  относительные ссылки на CSS/JS/картинки в `index.html` резолвились от URL
  `/lp/serve?click_id=...`, а не от `/lp/static/{id}/...`, поэтому подключаемые
  ресурсы не находились. Теперь в HTML локального лендинга инжектится
  `<base href="/lp/static/{id}/">`, а сам роут `/lp/static/{id}/{path}` больше не
  требует `click_id` (ассеты — общие статические файлы лендинга, а не привязаны
  к конкретному клику).
- 🐛 Проверка обхода каталога (`_serve_local_asset`) сравнивала пути как строковый
  префикс — потенциально пропускала соседние каталоги с совпадающим числовым
  префиксом (`landings/1` vs `landings/10`). Заменено на сравнение по `Path.parents`.

**Известные ограничения:**
- Preload не проверяет `Content-Type` ответа — не-HTML контент (PDF/бинарник) всё
  равно будет декодирован как текст и подан с `text/html`.
- `{offer}` в `substitute()` URL-кодируется; для `href="{offer}"` внутри HTML это
  ок, но для составных URL с уже готовым query нужно использовать `{_offer}` —
  это не задокументировано в UI лендингов.
- Создание лендинга с `landing_type=local` без загрузки ZIP не показывает
  предупреждение в UI (только ошибка при первом обращении посетителя).

---

### C3. Flow monitoring

**Референс Keitaro:** [Edition plans — Flow monitoring](https://docs.keitaro.io/en/site/edition-plans.html).

**Задача:** cron-проверка URL офферов/лендингов, автоотключение потока.

**Реализация:**
- CLI: `opentracker check-health`
- Расширить `health_ok` / `health_checked_at` на потоки
- Действия при падении: disable stream / webhook (swap URL отложено)
- UI: статус health в списке офферов

**Статус:** ✅ реализовано (`core/health_monitor.py`, CLI, UI-индикаторы).

**Исправлено в этом ревью:**
- 🐛 `check_url()` и вебхук-уведомление ловили только `httpx.HTTPError`. Ошибки
  вне этой иерархии (например, некорректно настроенный прокси через переменные
  окружения — именно так упал `opentracker check-health` при первом прогоне
  тестов в этом ревью) приводили к падению всей команды `check-health` вместо
  того, чтобы просто пометить один URL как недоступный. Расширено до `Exception`
  во всех health-check и best-effort HTTP-вызовах (`health_monitor.py`,
  `webhooks.py`, `outgoing_postback.py`, `landing_serve.py`, `capi.py`).

**Известные ограничения:**
- Действие «swap URL» (переключение на альтернативный URL оффера/лендинга при
  падении) не реализовано — есть только `disable` и `webhook`. Отложено сознательно.
- Нет планировщика/cron внутри приложения — `check-health` нужно вызывать извне
  (системный cron / systemd timer).
- Health-check потока, использующего preload-лендинг, проверяет только `url`
  лендинга, не сам `/lp/serve` (не критично, т.к. это как раз тот URL, что
  проксируется).

---

### C4. Custom metrics + conversion types

**Референс Keitaro:** [Custom metrics](https://docs.keitaro.io/en/settings/custom-metrics.html).

**Задача:** пользовательские формулы и типы конверсий.

**Реализация:**
- Таблица `sys_custom_metrics` (formula, format)
- Таблица `sys_conversion_types` (slug, label)
- Парсер формул: `#clicks`, `#conversions`, `#unique_clicks`, арифметика
- uCR = `conversions / unique_clicks * 100` из коробки

**Статус:** ✅ реализовано (`core/custom_metrics.py`). Формула безопасна: после
подстановки `#token` значений выражение проверяется белым списком символов
(цифры, `+-*/().`) перед `eval()` — инъекция кода невозможна даже с учётом
админского доступа к полю формулы.

**Известные ограничения:**
- Типы конверсий (`sys_conversion_types`) редактируются только через seed —
  в UI нет создания/удаления пользовательских типов (только просмотр).
- Нет теста, что `delete_custom_metric()` отклоняет удаление builtin-метрики (uCR).

---

### C5. CAPI-интеграции (Facebook / Google / TikTok)

**Референс Keitaro:** [Facebook Conversions](https://docs.keitaro.io/), Google Ads, TikTok.

**Задача:** server-side отправка событий в рекламные сети.

**Реализация:**
- Расширить `cmp_integrations` (kind: `facebook_capi`, `google_ads`, `tiktok`)
- Отправка при конверсии с маппингом статусов
- UI: настройка pixel ID / access token

**Статус:** ✅ реализовано (`core/capi.py`, `web/templates/integrations/list.html`).

**Исправлено в этом ревью:**
- 🐛 **Интеграции срабатывали глобально для всех кампаний.** Любая активная
  CAPI-интеграция (Facebook/Google/TikTok) отправляла событие при КАЖДОЙ
  конверсии в системе, независимо от того, какой кампании принадлежит интеграция.
  При нескольких кампаниях с разными рекламными кабинетами это означало, что,
  например, конверсия из кампании A улетала и в Facebook-пиксель, настроенный
  для кампании B. Добавлена колонка `cmp_integrations.campaign_id` (nullable):
  `NULL` = глобальная интеграция (как раньше, для обратной совместимости),
  заполненное значение = интеграция срабатывает только для конверсий этой
  кампании. Поле выбирается в форме создания интеграции.
- 🐛 **Секреты в логах:** `access_token` (Facebook/TikTok) и `api_secret` (Google)
  сохранялись в открытом виде в `capi_events.request_body`/`request_url`.
  Значения теперь маскируются (`***`) перед записью в лог.

**Известные ограничения:**
- Нет UI для привязки интеграции к конкретному потоку через
  `cmp_streams.integration_id` (колонка есть в схеме, но форма потока её не
  показывает) — сейчас единственный способ скоупинга — привязка к кампании.
- Только Facebook-путь покрыт тестами; Google/TikTok обработчики не тестировались
  против реальных API (payload собран по документации, не проверен вживую).
- HTTP-запросы к CAPI выполняются синхронно внутри транзакции постбэка (см.
  аналогичную заметку в A4/C1).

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

## Ссылки

- [Keitaro Docs](https://docs.keitaro.io/)
- [Руководство разработчика](docs/developer.md)
- [User manual](user-manual.md)
