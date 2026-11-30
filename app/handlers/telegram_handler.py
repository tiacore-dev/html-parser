import httpx
from loguru import logger

from config import Settings

NOTIFICATION_PATH = "/notifications/telegram/send"
NOTIFICATION_TIMEOUT = 10.0


async def send_telegram_message(text):
    """
    Отправляет сообщение в Telegram через Notification Service.
    Best-effort: ошибки только логируются и не пробрасываются.
    """
    if not Settings.NOTIFICATION_SERVICE_ENABLED:
        logger.info("Notification Service отключён, уведомление не отправлено")
        return

    if not all(
        (Settings.NOTIFICATION_SERVICE_URL, Settings.NOTIFICATION_SERVICE_API_KEY, Settings.BOT_TOKEN, Settings.CHAT_ID)
    ):
        logger.warning(
            "Notification Service: не заданы NOTIFICATION_SERVICE_URL, NOTIFICATION_SERVICE_API_KEY, "
            "BOT_TOKEN или CHAT_ID, уведомление не отправлено"
        )
        return

    try:
        chat_id = int(Settings.CHAT_ID)
    except ValueError:
        logger.warning("Notification Service: CHAT_ID должен быть целым числом, уведомление не отправлено")
        return

    url = Settings.NOTIFICATION_SERVICE_URL.rstrip("/") + NOTIFICATION_PATH
    payload = {"bot_token": Settings.BOT_TOKEN, "chat_id": chat_id, "message_text": text}

    try:
        async with httpx.AsyncClient(timeout=NOTIFICATION_TIMEOUT) as client:
            response = await client.post(url, headers={"api-key": Settings.NOTIFICATION_SERVICE_API_KEY}, json=payload)
            response.raise_for_status()
        logger.info(f"Уведомление отправлено через Notification Service (HTTP {response.status_code})")
    except httpx.HTTPStatusError as e:
        logger.error(f"Notification Service вернул ошибку HTTP {e.response.status_code}")
    except Exception as e:  # best-effort: никакая ошибка доставки не должна ломать парсинг
        logger.error(f"Ошибка отправки уведомления через Notification Service: {type(e).__name__}: {e}")


TELEGRAM_MESSAGE_LIMIT = 4000  # лимит Telegram — 4096 символов на сообщение
REPORT_ERROR_LIMIT = 300


def _short(text) -> str:
    return " ".join(str(text).split())[:REPORT_ERROR_LIMIT]


def _partner_block(item: dict) -> str:
    """Блок сводки по одному клиенту из канонического итога прогона summary["run"]."""
    head = f"{item.get('name')} ({item.get('partner_id')})"
    error = _short(item.get("error") or "причина не указана")
    run = item.get("run")
    if not run:  # исключение до построения отчёта прогона
        return f"❌ {head}\nСбой обработки: {error}\nОтчёт в ParcelCloud не отправлен"

    counts = (
        f"Запрошено: {run['requested']} | ✅ Доставлено: {run['delivered']} | "
        f"⏳ Другие статусы: {run['otherStatuses']} | 🔍 Не найдено: {run['notFound']} | ❌ Ошибок: {run['errors']}"
    )
    # runFailed при requested == 0 бывает только при ошибке получения чек-листа
    if run["runFailed"] and run["requested"] == 0:
        lines = [f"❌ {head}", f"Не удалось получить чек-лист: {error}"]
    elif run["runFailed"]:
        lines = [f"⚠️ {head}", f"Прогон прерван: {error}", counts, "Необработанные заказы учтены как ошибки"]
    elif run["requested"] == 0:
        lines = [f"✅ {head}", "Чек-лист пуст, заказов нет"]
    else:
        lines = [f"{'⚠️' if run['errors'] else '✅'} {head}", counts]

    status_errors = item.get("statusErrors") or []
    if status_errors:
        # детали каждой ошибки уже отправлены отдельным сообщением из set_orders()
        lines.append(f"Из них не принят статус доставки: {len(status_errors)}")

    sync = item.get("sync") or {}
    if sync.get("ok"):
        lines.append(f"ParcelCloud: синхронизировано, runNumber 1С: {sync.get('runNumber')}")
    else:
        lines.append(
            f"❌ ParcelCloud: не синхронизировано (попыток: {sync.get('attempts', 0)}, "
            f"HTTP {sync.get('httpStatus')}): {_short(sync.get('error'))}"
        )
    return "\n".join(lines)


async def send_report_to_telegram(summary: list):
    """Сводка прогона: блок на клиента, длинная сводка делится на несколько сообщений."""
    blocks = []
    for item in summary:
        try:
            blocks.append(_partner_block(item))
        except Exception as e:  # кривой элемент сводки не должен терять остальные
            logger.error(f"Не удалось сформировать строку отчёта для {item!r}: {type(e).__name__}: {e}")

    messages = ["📦 Отчёт по парсингу заказов:"]
    for block in blocks:
        if len(messages[-1]) + len(block) + 2 > TELEGRAM_MESSAGE_LIMIT:
            messages.append(block)
        else:
            messages[-1] += "\n\n" + block

    for text in messages:
        await send_telegram_message(text)


async def send_set_status_error_to_telegram(
    partner_id: str,
    parser_name: str,
    order_number: str,
    order_id: str,
    response_text: str,
):
    text = (
        "Ошибка при выставлении статуса в SVS\n"
        f"Клиент: {parser_name} ({partner_id})\n"
        f"Номер заказа: {order_number}\n"
        f"ID заказа: {order_id}\n"
        f"Ответ: {response_text}"
    )
    await send_telegram_message(text)
