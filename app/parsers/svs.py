import asyncio
import json
import uuid
from datetime import datetime

import requests
from loguru import logger

from app.handlers.telegram_handler import send_set_status_error_to_telegram
from config import Settings


def normalize_delivery_date(date_str: str) -> str:
    if not date_str:
        return date_str

    known_formats = (
        ("%Y-%m-%d %H:%M:%S", "%d.%m.%Y %H:%M:%S"),
        ("%Y-%m-%d %H:%M", "%d.%m.%Y %H:%M:%S"),
        ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S"),
        ("%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S"),
        ("%Y-%m-%d", "%d.%m.%Y 00:00:00"),
        ("%d.%m.%Y", "%d.%m.%Y 00:00:00"),
    )

    for input_format, output_format in known_formats:
        try:
            return datetime.strptime(date_str.strip(), input_format).strftime(output_format)
        except ValueError:
            continue

    logger.warning(f"Не удалось нормализовать дату доставки '{date_str}', отправляем как есть")
    return date_str


class ParcelCloudConfigError(Exception):
    pass


def parcelcloud_post(path: str, data: dict, timeout: float | tuple[float, float] = 300) -> requests.Response:
    """POST в ParcelCloud: общий базовый URL и заголовок X-API-Key для всех эндпоинтов."""
    if not Settings.PARCELCLOUD_URL or not Settings.PARCELCLOUD_SYNC_API_KEY:
        raise ParcelCloudConfigError("Не заданы PARCELCLOUD_URL или PARCELCLOUD_SYNC_API_KEY")

    headers = {"Content-Type": "application/json", "X-API-Key": Settings.PARCELCLOUD_SYNC_API_KEY}
    return requests.post(f"{Settings.PARCELCLOUD_URL}{path}", headers=headers, json=data, timeout=timeout)


def get_orders(customer) -> list | dict:
    """
    Получение заказов для указанного клиента.

    :param customer: ID клиента (партнёра)
    :return: список заказов или {"error": ...}
    """
    try:
        response = parcelcloud_post("/checklist/get", {"customer": customer})
        response.raise_for_status()
        orders = response.json()
    except ParcelCloudConfigError as e:
        logger.error(f"Запрос заказов для клиента {customer} не отправлен: {e}")
        return {"error": str(e)}
    except requests.exceptions.Timeout:
        logger.error(f"Превышено время ожидания при запросе заказов для клиента {customer}.")
        return {"error": "Timeout error"}
    except ValueError as e:  # до RequestException: requests.JSONDecodeError наследует оба
        logger.error(f"Ошибка декодирования JSON для клиента {customer}: {e}")
        return {"error": "Invalid JSON response"}
    except requests.exceptions.RequestException as e:
        logger.error(f"""Ошибка запроса при получении заказов для клиента {customer}: {e}""")
        return {"error": str(e)}

    if not isinstance(orders, list):
        logger.error(f"Неожиданная структура ответа для клиента {customer}: {type(orders).__name__}")
        return {"error": "Unexpected response structure"}

    logger.info(f"Успешно получены заказы для клиента {customer}.")
    return orders


def _short(text, limit=500) -> str:
    """Однострочный усечённый текст ответа/ошибки для логов и отчётов."""
    return " ".join(str(text).split())[:limit]


async def set_orders(info, order_id, order_number, partner_id, name) -> dict | None:
    """
    Выставляет заказу статус «Доставлено» (POST /deliveryparcel/set).

    :return: None при успехе, иначе детали ошибки:
        customer, parcelId, parcelNumber, httpStatus (None при сбое транспорта), message
    """
    data = {
        "parcelId": f"{order_id}",
        "recDate": normalize_delivery_date(info["date"]),
        "recName": info["receipient"],
        "comment": name,
    }

    status = None
    try:
        response = parcelcloud_post("/deliveryparcel/set", data)
        status = response.status_code
        logger.info(f"{name}. Ответ сервера: {status}, {_short(response.text)}")
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.ok and isinstance(body, dict) and body.get("error") is False:
            logger.info(f"Успешно установлен статус 'Доставлено' для заказа {order_id} для сервиса {name}.")
            return None
        message = _short(response.text, 1000) or f"HTTP {status}"
    except Exception as e:
        message = _short(f"{type(e).__name__}: {e}", 1000)

    error = {
        "customer": partner_id,
        "parcelId": order_id,
        "parcelNumber": order_number,
        "httpStatus": status,
        "message": message,
    }
    logger.error(f"❌ Не удалось установить статус 'Доставлено' ({name}): {error}")
    await send_set_status_error_to_telegram(
        partner_id=partner_id,
        parser_name=name,
        order_number=order_number,
        order_id=order_id,
        response_text=f"HTTP {status}: {message}" if status is not None else message,
    )
    return error


POD_RUN_COUNTERS = ("requested", "delivered", "otherStatuses", "notFound", "errors")
POD_RUN_MAX_COUNTER = 9_999_999_999
POD_RUN_MAX_BODY = 8192
POD_RUN_RETRY_DELAYS = (0, 2, 5)  # секунды перед 1-й, 2-й и 3-й попыткой
POD_RUN_TIMEOUT = (10, 30)  # connect, read


def _aware_timestamp(report, key) -> datetime:
    value = report.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} должен быть строкой ISO 8601: {value!r}")
    ts = datetime.fromisoformat(value)
    if ts.tzinfo is None:
        raise ValueError(f"{key} без часового пояса: {value!r}")
    return ts


def validate_pod_run(report: dict) -> None:
    """Проверяет итоговый отчёт прогона перед POST /podruns/add; ValueError при нарушении контракта."""
    customer = report.get("customer")
    try:
        valid_uuid = isinstance(customer, str) and str(uuid.UUID(customer)) == customer.lower()
    except ValueError:
        valid_uuid = False
    if not valid_uuid:
        raise ValueError(f"Некорректный UUID клиента: {customer!r}")

    if _aware_timestamp(report, "finishedAt") < _aware_timestamp(report, "startedAt"):
        raise ValueError("finishedAt раньше startedAt")

    for key in POD_RUN_COUNTERS:
        value = report.get(key)
        if type(value) is not int or not 0 <= value <= POD_RUN_MAX_COUNTER:
            raise ValueError(f"Некорректный счётчик {key}={value!r}")
    if report["requested"] != sum(report[key] for key in POD_RUN_COUNTERS[1:]):
        raise ValueError("Нарушен инвариант: requested != delivered + otherStatuses + notFound + errors")

    if type(report.get("runFailed")) is not bool:
        raise ValueError(f"runFailed должен быть bool: {report.get('runFailed')!r}")

    # requests сериализует json= тем же json.dumps с настройками по умолчанию
    size = len(json.dumps(report))
    if size > POD_RUN_MAX_BODY:
        raise ValueError(f"Тело запроса {size} символов > {POD_RUN_MAX_BODY}")


def _pod_run_number(response: requests.Response, customer: str) -> int:
    if response.status_code != 200:
        raise ValueError(f"HTTP {response.status_code}: {_short(response.text)}")
    body = response.json()
    if not isinstance(body, dict) or body.get("error") is not False:
        raise ValueError(f"API вернул ошибку: {_short(response.text)}")
    data = body.get("responceData")  # именно так в контракте API
    if not isinstance(data, dict) or data.get("customer") != customer:
        raise ValueError(f"В ответе другой клиент: {_short(response.text)}")
    run_number = data.get("runNumber")
    if type(run_number) is not int:
        raise ValueError(f"Некорректный runNumber: {run_number!r}")
    return run_number


async def submit_pod_run(report: dict) -> dict:
    """
    Отправляет итог прогона клиента в ParcelCloud (POST /podruns/add).

    Повтор только при сетевой ошибке, таймауте и HTTP 500: до 3 попыток (сразу, через 2 с, через 5 с),
    тело одно и то же. report не изменяется. Сбой синхронизации не влияет на runFailed.
    :return: {"ok", "runNumber", "attempts", "httpStatus", "error"}
    """
    customer = report.get("customer")
    result = {"ok": False, "runNumber": None, "attempts": 0, "httpStatus": None, "error": None}
    try:
        validate_pod_run(report)
    except ValueError as e:
        result["error"] = f"Некорректный отчёт прогона: {e}"
        logger.error(f"❌ Отчёт прогона клиента {customer} не отправлен: {result['error']}; отчёт: {report}")
        return result

    for attempt, delay in enumerate(POD_RUN_RETRY_DELAYS, 1):
        await asyncio.sleep(delay)
        result["attempts"] = attempt
        result["httpStatus"] = None
        retryable = False
        try:
            response = await asyncio.to_thread(parcelcloud_post, "/podruns/add", report, POD_RUN_TIMEOUT)
            result["httpStatus"] = response.status_code
            retryable = response.status_code == 500
            result["runNumber"] = _pod_run_number(response, report["customer"])  # проверен validate_pod_run
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            retryable = True
            result["error"] = _short(f"{type(e).__name__}: {e}")
        except Exception as e:
            result["error"] = _short(f"{type(e).__name__}: {e}" if not isinstance(e, ValueError) else e)
        else:
            result["ok"], result["error"] = True, None
            logger.info(f"✅ Отчёт прогона принят: runNumber={result['runNumber']}, отчёт: {report}")
            return result

        logger.warning(
            f"Попытка {attempt}/{len(POD_RUN_RETRY_DELAYS)} отправки отчёта прогона клиента {customer} "
            f"не удалась (HTTP {result['httpStatus']}): {result['error']}"
        )
        if not retryable:
            break

    logger.error(
        f"❌ Отчёт прогона клиента {customer} не синхронизирован после {result['attempts']} попыток "
        f"(HTTP {result['httpStatus']}): {result['error']}; отчёт: {report}"
    )
    return result
