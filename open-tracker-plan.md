# Open Tracker — план реализации (завершён)

Открытый self-hosted аналог Keitaro Tracker для арбитража трафика и CPA-маркетинга.
В одном технологическом ключе с `open-erp` и `open-board` (Python 3.11 + FastAPI +
Jinja2 + SQLAlchemy 2.0 Core, статистика через `build_chart_payload()` → Chart.js).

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

## Решения (зафиксированы)
- **БД**: SQLite по умолчанию + PostgreSQL опционально (один движок). ClickHouse
  отложен; `ClickIngestor`/`ClickRepository` — точка роста.
- **Ingest**: синхронная запись в MVP (`SyncIngestor`).
- **i18n**: двуязычный ru/en через Babel/gettext.
- **Деплой**: без Docker (по запросу пользователя) — venv + `opentracker run`.
- Лицензия: AGPL-3.0-or-later.

## Дальнейшее развитие

Подробный поэтапный план доработки (фазы A/B/C, на основе анализа Keitaro) —
в [`open-tracker-roadmap.md`](open-tracker-roadmap.md).

## Метрики и формулы
CR = conv/clicks·100 · EPC = earnings/clicks · CPC = spend/clicks ·
RPC = revenue/clicks · ROI = (revenue−spend)/spend·100 · CPA = spend/conv.
Кампания прибыльна при EPC > CPC.
