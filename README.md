# Open Tracker

**Открытый self-hosted трекер для арбитража трафика и CPA-маркетинга** — опенсорс-аналог [Keitaro Tracker](https://keitaro.io).

Python-монолит: приём кликов, маршрутизация по потокам, S2S-конверсии, отчёты CR/EPC/CPC/ROI, Admin API. Написан в одном технологическом ключе с [`open-erp`](../open-erp) и [`open-board`](../open-board).

> ✅ **Статус:** MVP + post-MVP фазы A/B частично реализованы. **200 тестов, ruff чист.**

| Документ | Для кого |
|---|---|
| [`user-manual.md`](user-manual.md) | Пользователь — онбординг и ежедневная работа в админке |
| [`docs/developer.md`](docs/developer.md) | Полная техническая документация (API, схема БД, модули) |
| [`open-tracker-plan.md`](open-tracker-plan.md) | План MVP и дорожная карта post-MVP |

---

## Для разработчиков

### Требования

- Python **3.11+**
- Git
- (опционально) MaxMind GeoLite2 для гео-фильтров
- (опционально) PostgreSQL — `pip install -e ".[postgres]"`

### Быстрый старт

```bash
git clone <repo-url> open-tracker
cd open-tracker

python -m venv .venv
# Windows (PowerShell):  .\.venv\Scripts\Activate.ps1
# Windows (Git Bash):    source .venv/Scripts/activate
# Linux/macOS:           source .venv/bin/activate

pip install -e ".[dev]"

opentracker init-db          # таблицы + admin@example.local / admin
opentracker seed-demo        # 2 кампании, ~1,2–6 тыс. кликов за 30 дней
opentracker run --port 8080    # http://127.0.0.1:8080
```

После обновления кода на существующей БД:

```bash
opentracker upgrade-db
```

### Переменные окружения

| Переменная | По умолчанию | Описание |
|---|---|---|
| `OPENTRACKER_DATABASE_URL` | `sqlite:///data/open_tracker.db` | URL БД (`postgresql://user:pass@host/db`) |
| `OPENTRACKER_SECRET_KEY` | авто в `data/.secret_key` | Секрет сессий |
| `OPENTRACKER_DEFAULT_LOCALE` | `ru` | Язык по умолчанию (`ru` / `en`) |
| `OPENTRACKER_GEOIP_DIR` | `geoip` | Каталог `.mmdb` баз MaxMind |

### Структура репозитория

```
open-tracker/
├── src/opentracker/
│   ├── cli.py              # Typer CLI
│   ├── config.py           # Settings из env
│   ├── db.py               # engine + transaction()
│   ├── bootstrap.py        # init_engine()
│   ├── core/               # бизнес-логика (чистые функции, Connection)
│   │   ├── schema.py       # SQLAlchemy Core, 24+ таблицы
│   │   ├── ingest.py       # ClickIngestor + SyncIngestor
│   │   ├── streams.py      # resolve_stream(), caps, binding
│   │   ├── filters.py      # движок фильтров
│   │   ├── clicks.py       # контекст клика, запись, visitors
│   │   ├── postback.py     # входящие S2S-конверсии
│   │   ├── outgoing_postback.py
│   │   ├── traffic_log.py  # лог решений движка
│   │   ├── placeholders.py # макросы в URL
│   │   ├── stats.py        # build_chart_payload(), drill-down
│   │   └── detection/      # geoip, device, bot
│   ├── integrations/templates/   # JSON-пресеты сетей/источников
│   └── web/
│       ├── app.py          # публичные маршруты (click, postback, stats)
│       ├── admin.py        # админ-CRUD (Jinja2)
│       └── api.py          # Admin REST API /api/v1
├── tests/                  # pytest, изоляция БД на модуль
├── locales/{ru,en}/        # gettext
├── docs/developer.md       # полная документация
└── user-manual.md          # онбординг пользователя
```

### Архитектура

**Server-rendered монолит** — FastAPI + Jinja2, без SPA и сборки фронтенда. Tailwind, HTMX, Alpine.js, Chart.js подключаются через CDN.

**Данные** — SQLAlchemy 2.0 **Core** (без ORM). Схема в `core/schema.py`, доступ через:

```python
def _table(conn: Connection, name: str):
    return conn.engine._opentracker_metadata.tables[name]

with transaction(engine) as conn:
    conn.execute(...)
```

Деньги хранятся в **minor units** (копейки/центы), делятся на 100 только в UI.

**Конвейер клика:**

```
GET /click/{slug}
  → build_click_context()     # детект geo/device/bot
  → resolve_stream()          # фильтры + caps + расписание + binding
  → record_click()            # clicks + visitors + stats_clicks_daily
  → placeholders.substitute() # макросы в URL
  → 302 redirect
```

`ClickIngestor` — `Protocol`; текущая реализация `SyncIngestor`. Точка роста на очередь/ClickHouse без переделки верхних слоёв.

**Статистика** — `build_chart_payload()` возвращает JSON `{kpis, trend, distribution, rows}` для Chart.js, `/stats`, `/api/stats/*` и `/api/v1/reports/*`. Паттерн: sparse SQL `GROUP BY` → Python zero-fill по дате.

### Рабочий процесс разработки

```bash
# Тесты (200)
python -m pytest -q

# Линтер
ruff check src/opentracker tests

# Переводы после правки locales/*/LC_MESSAGES/messages.po
opentracker compile-translations

# Dev-сервер с hot-reload
opentracker run --reload --port 8080
```

**Тесты:** `tests/conftest.py` создаёт отдельный SQLite-файл на модуль (`data/test_<module>.db`). Запись — через короткие транзакции, чтобы `TestClient` видел зафиксированные данные.

**i18n:** исходные строки в шаблонах — русские; `{{ _('...') }}` в Jinja2. Локаль: cookie `lang` → `Accept-Language` → default.

### CLI

| Команда | Назначение |
|---|---|
| `opentracker init-db` | Создать таблицы и дефолтного админа |
| `opentracker upgrade-db` | Миграция колонок на существующей БД |
| `opentracker seed-demo` | Демо-данные |
| `opentracker run` | Uvicorn dev-сервер |
| `opentracker set-password <email> <pass>` | Смена пароля |
| `opentracker make-token <email>` | Bearer-токен для Admin API |
| `opentracker download-geoip` | Инструкция по GeoLite2 |
| `opentracker compile-translations` | Скомпилировать `.mo` |

### Технологический стек

| Слой | Технология |
|---|---|
| Backend | Python 3.11+, FastAPI |
| Шаблоны | Jinja2 |
| Фронтенд | Tailwind, HTMX, Alpine.js, Chart.js (CDN) |
| БД | SQLAlchemy 2.0 Core; SQLite / PostgreSQL |
| CLI | Typer + Uvicorn |
| i18n | Babel / gettext |
| Лицензия | AGPL-3.0-or-later |

### Ключевые HTTP-эндпоинты

| Маршрут | Назначение |
|---|---|
| `GET /click/{slug}` | Ingest клика → 302 (флаги `?log=1`, `?dry_run=1`) |
| `GET /click_api/v3` | Server-side ingest (JSON, campaign token) |
| `GET\|POST /postback` | Входящий S2S postback |
| `GET /pixel.gif` | Image-pixel fallback |
| `GET /lp/visit`, `POST /lp/register-click` | LP API |
| `GET /stats`, `/api/stats/*` | Отчёты |
| `GET /api/v1/*` | Admin REST API (Bearer) |
| `/admin/*` | Админ-UI (сессия) |

Полный справочник — в [`docs/developer.md`](docs/developer.md).

### Как внести изменение

1. Бизнес-логика — в `core/`, чистые функции с `Connection`.
2. Новый ingest — только через `ClickIngestor`.
3. Новые отчёты — `core/stats.py` + `build_chart_payload()` или отдельный handler.
4. Новые пресеты интеграций — JSON в `integrations/templates/`, без правки кода.
5. UI-строки — через `_('...')`, ru + en.
6. Тест + `ruff check` перед PR.

### Дорожная карта

MVP (этапы 0–13) завершён. Post-MVP фазы A/B/C — в [`open-tracker-plan.md`](open-tracker-plan.md).

---

## Лицензия

AGPL-3.0-or-later. См. [LICENSE](LICENSE).
