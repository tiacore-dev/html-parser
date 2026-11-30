# Журнал изменений

## [Unreleased]

### Добавлено — синхронизация итогов прогона с ParcelCloud

- После каждого полного прогона клиента (планировщик и `run-all`) итог `summary["run"]` отправляется в `POST /podruns/add` (`submit_pod_run()` в `app/parsers/svs.py`) — также при пустом чек-листе, ошибке чек-листа и критической ошибке прогона. Отладочные эндпоинты ничего не отправляют.
- Проверка отчёта перед отправкой (`validate_pod_run()`): UUID, ISO 8601 с часовым поясом, `finishedAt >= startedAt`, счётчики и инвариант, bool `runFailed`, тело ≤ 8192 символов. Проверка счётчиков перенесена сюда из `build_run_report()`.
- Повтор только при сети/таймауте/HTTP 500: 3 попытки (0, 2, 5 с), тело неизменно, таймаут 10/30 с. Проверка ответа: HTTP 200, `error: false`, совпадение `responceData.customer`, целый `runNumber`.
- Результат синхронизации — `summary["sync"]` (в т. ч. в ответе `run-all`); сбой не меняет отчёт и `runFailed` и не прерывает обработку.
- `set_orders()` возвращает `None` при успехе или детали ошибки (`customer`, `parcelId`, `parcelNumber`, `httpStatus`, `message`) вместо `bool`. Текст ответа ParcelCloud сохраняется в `parsing_log.error_message`, Telegram-уведомлении (с HTTP-статусом) и `summary["statusErrors"]`.
- `parcelcloud_post()` принимает `timeout` (по умолчанию прежние 300 с).

### Изменено — единые итоги заказов и статистика прогона по клиенту

- Единый контракт парсеров описан в `BaseParser`: `None` — техническая ошибка, пустой результат — перевозчик явно ответил «нет данных», непустой — данные есть.
- Исправлены парсеры:
  - `RasstoyaniyaNetParser`: «не найдено» теперь пустой результат (`notFound`), а не ошибка; отсутствие заголовка накладной проверяется первым; ни одной разобранной строки — ошибка.
  - `VIPMailUfaParser`: нет заголовка результата — ошибка (раньше «не найден»); трек есть, но таблица пустая — ошибка.
  - `ArsexpressParser`: строки истории есть, но ни одна не разобрана — ошибка (раньше «не найден»).
  - `PlexPostParser`: блок результатов без распознаваемых событий — ошибка (раньше «не найден»).
- Каждый заказ получает один итог: `delivered`, `otherStatuses`, `notFound`, `errors`. Счётчики выводятся из итогов, двойной подсчёт исключён.
- Неудачное выставление статуса в SVS теперь пишется в `parsing_log` с `success = false` (раньше `true`) и считается ошибкой.
- Заказ без ID теперь тоже ошибка (раньше проверялся только номер).
- Сбой записи `parsing_log` только логируется и не прерывает обработку.
- Драйвер Selenium закрывается до выставления статуса в SVS.
- Пауза 15 секунд теперь делается между всеми заказами (раньше пропускалась после части исходов), после последнего — нет.
- Сводка партнёра содержит итог прогона `run` (`customer`, `startedAt`, `finishedAt`, `requested`, счётчики, `runFailed`) — пока только в логах и ответе `run-all`, в ParcelCloud не отправляется.
- `parsed` в отчёте теперь `delivered + otherStatuses` (раньше включал заказы с неудачным выставлением статуса).
- `run-all` возвращает 502 и при критической ошибке посреди прогона (раньше только при ошибке получения чек-листа).
- `process_orders_for_partner()` больше не принимает `orders`: чек-лист всегда запрашивается внутри, для планировщика и `run-all` одинаково.

### Изменено — ParcelCloud (SVS): единый адрес и авторизация

- **Ломающее изменение конфигурации.** Все запросы к ParcelCloud идут через `parcelcloud_post()` (`app/parsers/svs.py`) на `{PARCELCLOUD_URL}{path}` с заголовками `Content-Type: application/json` и `X-API-Key: <PARCELCLOUD_SYNC_API_KEY>`.
- `get_orders(customer)` → `POST /checklist/get`, тело `{"customer": customer}`. Успех — только HTTP 200 с JSON-массивом (пустой допустим); ответ не-массив теперь ошибка `{"error": "Unexpected response structure"}`.
- `set_orders()` → `POST /deliveryparcel/set` (путь прежний). Из тела убран `authToken`; `parcelId`, `recDate`, `recName`, `comment`, нормализация даты, обработка ответа и уведомления об ошибках без изменений.
- Пустые `PARCELCLOUD_URL` или `PARCELCLOUD_SYNC_API_KEY` — запрос не отправляется: `get_orders` возвращает `{"error": ...}`, `set_orders` возвращает `False` и шлёт уведомление об ошибке.
- `API_KEY` и авторизация Notification Service не изменены.
- Добавлены тесты `tests/test_svs.py` (`python -m unittest tests.test_svs`, HTTP замокан).

**Миграция `.env` (до деплоя):**

| Было | Стало |
|---|---|
| `URL_SVS_GET=https://<host>/parcelcloud/hs/parcelcloud/checklist/get` | `PARCELCLOUD_URL=https://<host>/parcelcloud/hs/parcelcloud` |
| `URL_SVS_SET=https://<host>/parcelcloud/hs/parcelcloud/deliveryparcel/set` | (выводится из `PARCELCLOUD_URL`) |
| `USER_KEY`, `TOKEN` | `PARCELCLOUD_SYNC_API_KEY=<ключ>` |

Удалены переменные `URL_SVS_GET`, `URL_SVS_SET`, `USER_KEY`, `TOKEN` — их можно убрать из `.env`. Старая авторизация через `authToken` не поддерживается.

### Добавлено

- Новые партнёры в `PARSER_REGISTRY` (`app/parsers/parse_main.py`), использующие существующие парсеры без изменений:
  - `arsexpress_2` — партнёр `637276a0-d453-11f1-9929-f403433d1b1b`, парсер `ArsexpressParser` («Арсэкспресс»).
  - `plex_post_2` — партнёр `6e1759c5-ad4d-11ef-b438-d85ed3a38e2b`, парсер `PlexPostParser` («Плекс Пост»).
  - `plex_post_3` — партнёр `6d033b1a-280e-11ed-8113-74d43522d93b`, парсер `PlexPostParser` («Плекс Пост»).
  - `plex_post_4` — партнёр `b4a37738-bb21-11e7-9bdb-74d43522d93b`, парсер `PlexPostParser` («Плекс Пост»).
- Новые партнёры автоматически участвуют в плановом парсинге и доступны через отладочные эндпоинты `/api/dev/parsers/...`.
- `README.md` с описанием проекта.
- Переменные окружения `NOTIFICATION_SERVICE_URL`, `NOTIFICATION_SERVICE_API_KEY`, `NOTIFICATION_SERVICE_ENABLED` (по умолчанию `false`).

Существующие регистрации `arsexpress` и `plex_post` не изменены.

### Изменено

- Telegram-уведомления приложения (отчёт по парсингу и ошибки выставления статуса в SVS) отправляются через Notification Service (`POST /notifications/telegram/send`) вместо прямых запросов к Telegram API. Используются существующие `BOT_TOKEN` и `CHAT_ID`.
- **Важно для деплоя:** уведомления по умолчанию выключены. Чтобы они продолжили приходить, на сервере нужно задать `NOTIFICATION_SERVICE_ENABLED=true`, `NOTIFICATION_SERVICE_URL` и `NOTIFICATION_SERVICE_API_KEY`.
- `example.env` приведён в соответствие с кодом: добавлены все используемые переменные с заглушками, удалены неиспользуемые (`DATABASE_URL`, `JWT_SECRET_KEY`, `LOGIN`, `PASSWORD`, `FLASK_PORT`).
- Уведомления отправляются простым текстом: Markdown-разметка (`*`, `` ` ``) из отчёта убрана.
- В строках отчёта с ошибкой партнёра теперь указывается ID партнёра.
- Ошибки доставки уведомлений только логируются и не прерывают парсинг.

### Удалено

- Зависимость `aiogram` из `requirements.scheduler.txt` — больше не используется.
