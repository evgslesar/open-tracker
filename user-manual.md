# Open Tracker — руководство пользователя

Самохостинговый трекер для арбитража трафика и CPA-маркетинга. Это руководство
описывает типичные сценарии: создание кампании, настройка фильтров, подключение
партнёрской сети, чтение отчётов, интеграция лендинга, импорт расходов.

## Содержание
- [Установка и запуск](#установка-и-запуск)
- [Кампании и потоки](#кампании-и-потоки)
- [Движок фильтров](#движок-фильтров)
- [Партнёрские сети и postback](#партнёрские-сети-и-postback)
- [Источники трафика и импорт расходов](#источники-трафика-и-импорт-расходов)
- [Лендинги и LP API](#лендинги-и-lp-api)
- [Отчёты и метрики](#отчёты-и-метрики)
- [Admin API](#admin-api)
- [GeoIP](#geoip)

---

## Установка и запуск

```bash
python -m venv .venv
source .venv/Scripts/activate       # Windows (Git Bash)
pip install -e ".[dev]"

opentracker init-db                  # создаёт таблицы + админа
opentracker seed-demo                # демо-данные (2 кампании, ~3.5k кликов)
opentracker run --port 8080          # http://127.0.0.1:8080
```

Логин по умолчанию: `admin@example.local` / `admin`. Смените пароль:
`opentracker set-password admin@example.local новыйпароль`.

---

## Кампании и потоки

**Кампания** — входная точка трафика. Её URL: `http://ваш-трекер/click/{slug}`.

1. **Кампании → Создать кампанию**. Укажите имя, slug (станет частью URL),
   источник трафика, действие по умолчанию (`404`/`blank`/`text`/`redirect`),
   режим уникальности (`cookie`/`ip`/`ip_ua`/`fingerprint`).
2. Внутри кампании создаются **потоки** (streams). Поток = правило маршрутизации:
   куда отправить клик (оффер / лендинг / группа / действие).
3. Режим потока:
   - `without_rotation` — первый поток, чьи фильтры прошли, ловит клик;
     последний поток — catch-all.
   - `weight` / `ab` — клики распределяются по весам между подходящими потоками.
4. **Лимиты (caps)** на поток: ограничение кликов/визитов за период
   (`total`/`hour`/`day`). При достижении поток пропускается.
5. **Расписание**: окно по дню недели и часам, когда поток активен.

---

## Движок фильтров

Каждый поток содержит условия фильтрации (AND-логика). Клик попадает в поток,
только если **все** условия выполнены. Доступные поля:

| Категория | Поля |
|---|---|
| Гео | country, region, city, isp, asn, connection_type |
| Устройство | device_type, brand, model, os, os_version, browser, browser_version, language |
| Защита | is_anonymous_proxy, is_anonymous (VPN/Tor), ua (User-Agent), ip |
| Атрибуция | keyword, source, creative, sub_id_1..3 |
| Время | hour (0..23), dow (пн=0 .. вс=6) |

Операторы: `eq`, `ne`, `in`, `not_in`, `contains`, `regex`, `gt`, `lt`,
`range`, `version_min`/`version_max` (для версий ОС/браузера), `ip_in`
(IP/CIDR, напр. `192.168.1.0/24`).

**Примеры значений:**
- Страна: поле `country`, оператор `in`, значение `["RU", "US", "DE"]`
- Android ≥ 13: `os` `eq` `Android` + `os_version` `version_min` `13`
- Блок прокси: `is_anonymous_proxy` `eq` `true`, NOT
- Подсеть: `ip` `ip_in` `203.0.113.0/24`

---

## Партнёрские сети и postback

Партнёрская сеть (affiliate network) — куда уходит клик и откуда приходит
конверсия.

1. **Партнёрские сети → выберите пресет** (ExoClick, PropellerAds, RollerAds,
   RichAds, MGID, CrakRevenue или Generic). Пресет подставляет макрос оффера
   (`{subid}`) и postback-шаблон.
2. Создайте **оффер** с URL сети. Макрос `{subid}` подставится автоматически:
   `https://merchant.com/?aff=me&sub_id_1={subid}`.
3. Поток направляет клик на оффер → трекер отдаёт 302 на
   `...?sub_id_1=<click_id>`.
4. На конверсии сеть шлёт **postback** на трекер:
   ```
   GET http://ваш-трекер/postback?click_id=<click_id>&payout=15.50&status=sale&tid=<transaction_id>
   ```
5. **Дедупликация**: пара `(click_id, transaction_id)` записывается один раз.
   Повторный постбэк с тем же `tid` вернёт `{"status":"duplicate"}`.
6. Статусы маппятся: `sale/approved/paid` → `sale`, `lead/pending/trial` →
   `lead`, `reject/declined/refunded` → `reject`, `rebill/recurring` →
   `rebill`. `reject` исключается из revenue.

Псевдонимы параметров принимаются: `click_id`/`subid`/`sub_id_1`/`tid`,
`payout`/`cost`/`sum`/`revenue`, `tid`/`transaction_id`/`order_id`.

---

## Источники трафика и импорт расходов

**Источник трафика** (traffic source) — входящая рекламная сеть (откуда клики и
расходы). 

1. **Источники → пресет** (ExoClick, PropellerAds, Facebook, Google Ads, ...).
2. Для источников с cost auto-import (помечены `$`) укажите **API-ключ**.
3. Импорт расходов:
   ```
   POST /api/integrations/cost-import/{source_id}
        date_from=2026-07-01&date_to=2026-07-02
   ```
   Трекер тянет дневной spend из API и распределяет на `stats_clicks_daily` —
   ROI становится живым.

---

## Лендинги и LP API

Если между кликом и оффером стоит ваш лендинг, используйте **LP API**
(server-side, без редиректов):

1. Поток направляет клик на лендинг с `?click_id=<subid>`.
2. Лендинг регистрирует визит и получает offer URL:
   ```
   GET /lp/visit?click_id=<click_id>
   → {"offer_url": "https://offer.com/?sub_id_1=<click_id>", ...}
   ```
3. Или лендинг сам создаёт клик (если он — точка входа):
   ```
   POST /lp/register-click?campaign_slug=my-camp&source=push
   → {"click_id": "..."}
   ```
4. На конверсию — обычный `/postback` с этим `click_id`.

Image-pixel fallback для клиентского трекинга: `GET /pixel.gif?click_id=...&payout=...`.

---

## Отчёты и метрики

**Статистика** (`/stats`) — фильтр по периоду + группировка по 10 измерениям
(дата/кампания/поток/оффер/страна/источник/ключевик/ОС/браузер/устройство).
KPI-карточки: клики, уники, конверсии, CR, EPC, ROI. Графики динамики и
распределения (Chart.js).

| Метрика | Формула |
|---|---|
| **CR** | conversions / clicks × 100 |
| **EPC** | earnings / clicks |
| **CPC** | spend / clicks |
| **RPC** | revenue / clicks |
| **ROI** | (revenue − spend) / spend × 100 |
| **CPA** | spend / conversions |

Правило прибыли: кампания доходна, когда **EPC > CPC** (или RPC > CPC).

JSON-эндпоинт: `GET /api/stats/activity-data?group_by=...&date_from=...&date_to=...`.

---

## Admin API

REST JSON, аутентификация Bearer-токеном. Сгенерируйте токен:
```bash
opentracker make-token admin@example.local   # печатает токен
```

Эндпоинты (префикс `/api/v1`):
- `GET/POST/PATCH/DELETE /campaigns`, `GET /campaigns/{id}/streams`,
  `POST /campaigns/{id}/streams`
- `GET/POST /offers`
- `GET /clicks`, `GET /clicks/{click_id}` (данные посетителя: geo/device),
  `GET /conversions`
- `GET /reports/stats?group_by=`, `GET /reports/summary`
- `GET /whoami`

Пример:
```bash
curl -H "Authorization: Bearer <token>" http://localhost:8080/api/v1/campaigns
```

---

## GeoIP

Для гео-фильтрации нужны базы MaxMind GeoLite2 (бесплатно, нужен аккаунт):
```bash
opentracker download-geoip --license-key ВАШ_КЛЮЧ
# положите GeoLite2-City.mmdb и GeoLite2-ASN.mmdb в geoip/
```

Без баз трекер работает, но гео-фильтры (country/isp/...) и proxy-детект
неактивны — соответствующие поля приходят пустыми.
