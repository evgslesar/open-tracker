# Open Tracker

**Открытый self-hosted трекер для арбитража трафика и CPA-маркетинга** — опенсорс-аналог [Keitaro Tracker](https://keitaro.io).

Таргетирование трафика, защита от ботов, оптимизация рекламных кампаний, S2S-конверсии, отчёты (CR / EPC / CPC / ROI), интеграции с партнёрскими сетями.

> ✅ **Статус:** MVP реализован — полный конвейер клик→конверсия→статистика, админ-UI, Admin API, i18n. **134 теста, ruff чист.** Документация: [`user-manual.md`](user-manual.md) · [`docs/developer.md`](docs/developer.md) · [`open-tracker-plan.md`](open-tracker-plan.md).

---

## ✨ Возможности

- **Кампании и потоки (streams)** — входящие точки трафика с правилами маршрутизации (`without_rotation` / `weight` / `ab`), лимитами (caps) и расписанием.
- **Движок фильтров** — 25 полей × 12 операторов: гео, ISP/ASN, устройство, ОС, браузер, язык, proxy/VPN, User-Agent, IP/CIDR, ключевик, расписание, лимиты.
- **Детект** — GeoIP (MaxMind GeoLite2), парсинг User-Agent, эвристический антибот (UA-blocklist, headless, proxy/VPN, JS-челлендж).
- **S2S Postback** — трекинг конверсий с дедупликацией по `(click_id, transaction_id)`, маппинг статусов `sale/lead/reject/rebill`.
- **Лендинги и LP API** — server-side интеграция лендинга (register-click / visit), image-pixel fallback.
- **Отчёты и статистика** — графики Chart.js, группировка по 10 измерениям, KPI-карты (CR/EPC/CPC/ROI), JSON API.
- **Интеграции** — пресеты партнёрских сетей (ExoClick, PropellerAds, ...) и источников трафика (Facebook, Google Ads, ...), импорт расходов для live ROI.
- **Admin API** — REST JSON с Bearer-токеном, CRUD кампаний/потоков/офферов, чтение кликов/конверсий, отчёты.
- **i18n** — интерфейс на русском и английском, переключатель 🌐.
- **Hardening** — rate-limiting на /click и /postback, audit-лог админ-действий.

---

## 🧱 Технологический стек

Трекер написан **в том же ключе**, что и соседние проекты [`open-erp`](../open-erp) и [`open-board`](../open-board):

| Слой | Технология |
|---|---|
| Backend | Python 3.11+, **FastAPI** |
| Шаблоны | Jinja2 (server-rendered, без SPA) |
| Фронтенд | Tailwind CSS, HTMX, Alpine.js, Chart.js — через CDN, без сборки |
| БД | **SQLAlchemy 2.0 Core** (без ORM); SQLite по умолчанию, PostgreSQL опционально |
| CLI | Typer |
| i18n | Babel / gettext |
| Лицензия | AGPL-3.0-or-later |

Архитектурные принципы: чистые функции, принимающие `Connection`; идиома `_table(conn, name)` + `engine._opentracker_metadata`; статистика как `build_chart_payload()` → JSON в Chart.js; агрегации в стиле `*_totals` (как `registers.py` из open-erp) и Python `defaultdict` с zero-fill по дате (как `stats.py` из open-board).

---

## 🚀 Быстрый старт

```bash
# 1. Установка (режим разработки)
cd open-tracker
python -m venv .venv
source .venv/Scripts/activate   # Windows (Git Bash)
pip install -e ".[dev]"

# 2. Инициализация БД + дефолтный админ
opentracker init-db
# -> Login: admin@example.local  Password: admin

# 3. Демо-данные (2 кампании, ~50k кликов, конверсии за 30 дней)
opentracker seed-demo

# 4. Запуск
opentracker run --port 8080
# или
.\.venv\Scripts\opentracker run --port 8080

# -> http://127.0.0.1:8080
```

### Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `OPENTRACKER_DATABASE_URL` | `sqlite:///data/open_tracker.db` | URL БД (`postgresql://...` для Postgres) |
| `OPENTRACKER_SECRET_KEY` | авто-генерация в `data/.secret_key` | Секрет сессий |
| `OPENTRACKER_DEFAULT_LOCALE` | `ru` | Язык по умолчанию (`ru` / `en`) |
| `OPENTRACKER_GEOIP_DIR` | `geoip` | Каталог `.mmdb` баз MaxMind |

### GeoIP

```bash
opentracker download-geoip --license-key YOUR_KEY   # бесплатно на maxmind.com
```

---

## 📊 Метрики

| Метрика | Формула |
|---|---|
| **CR** | conversions / clicks × 100 |
| **EPC** | earnings / clicks |
| **CPC** | spend / clicks |
| **RPC** | revenue / clicks |
| **ROI** | (revenue − spend) / spend × 100 |
| **CPA** | spend / conversions |

Кампания прибыльна, когда **EPC > CPC** (или RPC > CPC).

---

## 🗺️ Дорожная карта

MVP (этапы 0–13) — в [`open-tracker-plan.md`](open-tracker-plan.md).
План доработки post-MVP (фазы A/B/C) — в [`open-tracker-roadmap.md`](open-tracker-roadmap.md).

- [x] **Этап 0** — каркас проекта
- [x] **Этап 1** — доменная модель и схема БД (22 таблицы)
- [x] **Этап 2** — детект (GeoIP / Device / Bot)
- [x] **Этап 3** — движок фильтров (12 операторов)
- [x] **Этап 4** — ingest клика + редирект (`SyncIngestor`)
- [x] **Этап 5** — S2S Postback (дедуп по `transaction_id`)
- [x] **Этап 6** — интеграции (пресеты сетей/источников, cost import)
- [x] **Этап 7** — отчёты и статистика (`build_chart_payload`)
- [x] **Этап 8** — лендинги и LP API
- [x] **Этап 9** — админ-UI CRUD + i18n (ru/en)
- [x] **Этап 10** — Admin API (REST JSON, Bearer-токен)
- [x] **Этап 11** — защита/лимиты/расписания + hardening
- [x] **Этап 12** — демо-данные, 134 теста, ruff чист
- [x] **Этап 13** — документация (README, user-manual, developer.md)

---

## 📄 Лицензия

AGPL-3.0-or-later. См. [LICENSE](LICENSE).
