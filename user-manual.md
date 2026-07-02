# Open Tracker — онбординг

Руководство для арбитражника и медиабайера: от первого входа до работающей кампании
с postback и отчётами. Установка сервера — в [README.md](README.md).

---

## С чего начать

1. Откройте админку: `http://ваш-трекер:8080`
2. Войдите: `admin@example.local` / `admin` (смените пароль сразу)
3. Переключите язык 🌐 в шапке при необходимости (ru / en)

**Рекомендуемый путь онбординга** — пройти шаги 1–7 по порядку. На демо-данных
(`opentracker seed-demo`) можно сначала посмотреть готовые кампании и отчёты.

---

## Шаг 1. Партнёрская сеть

Партнёрская сеть — куда уходит трафик и откуда приходят конверсии.

1. Меню **Партнёрские сети → Создать**
2. Выберите **пресет** (ExoClick, PropellerAds, Generic, ...) — подставятся
   шаблоны URL и postback
3. Сохраните

> Пресет Generic подойдёт для любой сети — URL и postback настроите вручную.

---

## Шаг 2. Оффер

Оффер — конкретная ссылка на продукт в сети.

1. **Офферы → Создать**
2. Укажите имя, выберите сеть
3. URL оффера с макросом трекера:
   ```
   https://merchant.com/?aff=me&sub_id_1={subid}
   ```
   `{subid}` заменится на ID клика при редиректе
4. (Опционально) Payout, страны, **дневной cap** и alternative offer

---

## Шаг 3. Источник трафика

Источник — откуда приходят клики (Facebook, push-сеть, native и т.д.).

1. **Источники → Создать → пресет**
2. Для источников с `$` в списке — укажите API-ключ (импорт расходов)
3. Настройте **Outgoing S2S** (postback обратно в рекламную сеть при конверсии):
   - URL шаблон: `https://source.com/postback?click_id={external_id}&payout={revenue}`
   - `external_id param` — имя параметра в URL кампании (обычно `external_id`)
   - Статусы: `["sale","lead"]` или пусто = sale + lead + rebill

---

## Шаг 4. Кампания

Кампания — входная точка трафика.

1. **Кампании → Создать**
2. Имя и **slug** (часть URL: `/click/{slug}`)
3. Источник трафика
4. Режим уникальности: `cookie` (рекомендуется), `ip`, `ip_ua`, `fingerprint`
5. Действие по умолчанию — что показать, если ни один поток не подошёл (`404`, `blank`, `redirect`)

**URL кампании для рекламной сети:**
```
https://ваш-трекер/click/my-campaign?source=fb&external_id={click_id}&sub_id_1={adset}
```
Подставьте макросы вашей рекламной сети вместо `{click_id}`, `{adset}`.

---

## Шаг 5. Поток

Поток — правило «кому отдать этот клик».

1. Откройте кампанию → **Добавить поток**
2. Настройте:
   - **Тип:** `regular` (обычный), `forced` (перехватывает всё), `default` (catch-all)
   - **Куда:** оффер / лендинг / действие
   - **Режим:** `without_rotation` или `weight` / `ab` для сплита
3. Добавьте **фильтры** (все условия AND, или OR при `filter_logic=or`):
   - Пример: страна `RU` → оффер A; страна `US` → оффер B
   - Пример: блок VPN — `is_anonymous_proxy` = true, NOT
4. При необходимости: **caps** (лимит кликов/час/день), **расписание**

**Совет:** используйте **Симуляцию** на странице кампании — dry-run без записи клика,
с пошаговым traffic log (почему клик попал или не попал в поток).

---

## Шаг 6. Postback (конверсии)

Когда лид конвертируется, сеть шлёт postback на трекер:

```
GET https://ваш-трекер/postback?click_id=<click_id>&payout=15.50&status=sale&tid=<transaction_id>
```

| Параметр | Описание |
|---|---|
| `click_id` | ID клика из трекера (тот же, что `{subid}` в URL оффера) |
| `payout` | Сумма выплаты |
| `status` | sale / lead / reject / rebill (и синонимы) |
| `tid` | ID транзакции сети (для дедупликации) |

Повторный postback с тем же `tid` → `duplicate` (конверсия не дублируется).

**Проверка:** после тестового клика откройте **Конверсии** или **Статистика**.

Image-pixel (если сеть не поддерживает S2S):
```
GET /pixel.gif?click_id=...&payout=...&status=sale&tid=...
```

---

## Шаг 7. Отчёты

**Статистика** (`/stats`):

- Период, фильтр по кампании
- Группировка: дата, кампания, поток, оффер, страна, источник, ...
- Режим даты: по дате клика или по дате конверсии
- KPI: клики, уники, конверсии, CR, EPC, CPC, ROI
- Drill-down: раскрываемые строки campaign → stream → offer
- Экспорт XLSX

| Метрика | Что значит |
|---|---|
| **CR** | Доля кликов, ставших конверсией |
| **EPC** | Заработок на клик |
| **CPC** | Расход на клик |
| **ROI** | (доход − расход) / расход × 100 |

**Правило:** кампания прибыльна, когда **EPC > CPC**.

**Логи:**
- **Клики** — поиск по campaign, стране, sub_id, экспорт CSV/XLSX
- **Конверсии** — фильтр по статусу, дате, campaign

---

## Справочник: макросы (placeholders)

В URL оффера, лендинга, outgoing postback и trafficback:

| Макрос | Значение |
|---|---|
| `{subid}`, `{click_id}` | ID клика трекера |
| `{external_id}` | ID клика источника |
| `{campaign_id}`, `{campaign_name}` | Кампания |
| `{source}`, `{keyword}`, `{creative}` | Атрибуция |
| `{sub_id_1}` … `{sub_id_30}` | Sub-параметры из URL кампании |
| `{country}`, `{region}`, `{city}` | Гео |
| `{browser}`, `{os}`, `{device_type}` | Устройство |
| `{stream_id}`, `{offer_id}`, `{landing_id}` | Маршрутизация |
| `{revenue}`, `{status}`, `{transaction_id}` | Конверсия (outgoing postback) |
| `{random:1,100}` | Случайное число |
| `{date:Y-m-d}` | Текущая дата |
| `{_name}` | Без URL-кодирования |

Пример сквозной передачи: источник `?sub_id_5=fb123` → оффер
`https://net.com/?cid={sub_id_5}` → `https://net.com/?cid=fb123`.

---

## Справочник: фильтры

| Категория | Поля |
|---|---|
| Гео | country, region, city, isp, asn |
| Устройство | device_type, os, os_version, browser, language |
| Защита | is_anonymous_proxy, is_anonymous, ua, ip |
| Атрибуция | keyword, source, creative, sub_id_1..30 |
| Время | hour (0..23), dow (пн=0) |
| Уникальность | unique / non-unique |

Операторы: равно, в списке, содержит, regex, больше/меньше, диапазон, IP/CIDR, пустое значение.

**Примеры:**
- Android 13+: `os` = Android + `os_version` version_min 13
- Только мобильные: `device_type` in `["mobile","tablet"]`
- Подсеть офиса: `ip` ip_in `203.0.113.0/24`

---

## Справочник: лендинги

Если между кликом и оффером — ваш лендинг:

**Вариант A — редирект через лендинг:**
Поток → лендинг с `?click_id={subid}` → лендинг редиректит на оффер.

**Вариант B — LP API (server-side):**
```
GET /lp/visit?click_id=<click_id>
→ {"offer_url": "https://offer.com/?sub_id_1=<click_id>"}
```
Лендинг получает готовый URL оффера без редиректа через трекер.

**Вариант C — лендинг как точка входа:**
```
POST /lp/register-click?campaign_slug=my-camp&source=push
→ {"click_id": "..."}
```

---

## Справочник: Click API v3

Для PHP/WordPress без 302 через трекер:

```
GET /click_api/v3?token=<campaign_token>&info=1
```

Токен кампании — на странице кампании в админке (не путать с Admin API token).
Ответ: JSON с `subid`, `offer_url`, geo, traffic log.

---

## Справочник: импорт расходов

Для live ROI подключите источник с cost sync и запустите импорт
(или настройте cron через Admin API):

```
POST /api/integrations/cost-import/{source_id}?date_from=2026-07-01&date_to=2026-07-02
```

Расход распределится по кликам → CPC и ROI в отчётах станут актуальными.

---

## Справочник: Admin API

Для автоматизации (скрипты, внешние панели):

```bash
opentracker make-token admin@example.local
```

```bash
curl -H "Authorization: Bearer <token>" https://ваш-трекер/api/v1/campaigns
curl -H "Authorization: Bearer <token>" "https://ваш-трекер/api/v1/reports/stats?group_by=stream"
```

Полный список эндпоинтов — в [docs/developer.md](docs/developer.md).

---

## Справочник: GeoIP

Для работы гео-фильтров скачайте бесплатные базы MaxMind GeoLite2:

```bash
opentracker download-geoip --license-key ВАШ_КЛЮЧ
```

Положите `GeoLite2-City.mmdb` и `GeoLite2-ASN.mmdb` в папку `geoip/`.
Без баз трекер работает, но country/isp-фильтры не сработают.

---

## Частые вопросы

**Клик не попадает в нужный поток**
→ Симуляция на странице кампании + traffic log. Проверьте порядок потоков, фильтры, caps.

**Конверсия не появляется**
→ Проверьте `click_id` в postback, статус, что `tid` уникален. Смотрите лог в **Конверсии**.

**ROI не сходится**
→ Сравните режим даты (клик vs конверсия). Импортируйте расходы из источника.

**Outgoing postback не уходит**
→ Проверьте URL шаблон в источнике, `external_id` в URL кампании, фильтр статусов.

---

## Дальше

- Техническая документация: [docs/developer.md](docs/developer.md)
- Установка и разработка: [README.md](README.md)
- План развития: [open-tracker-plan.md](open-tracker-plan.md)
