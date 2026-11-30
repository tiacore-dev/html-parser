import json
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


def parcelcloud_post(path: str, data: dict) -> requests.Response:
    """POST в ParcelCloud: общий базовый URL и заголовок X-API-Key для всех эндпоинтов."""
    if not Settings.PARCELCLOUD_URL or not Settings.PARCELCLOUD_SYNC_API_KEY:
        raise ParcelCloudConfigError("Не заданы PARCELCLOUD_URL или PARCELCLOUD_SYNC_API_KEY")

    headers = {"Content-Type": "application/json", "X-API-Key": Settings.PARCELCLOUD_SYNC_API_KEY}
    return requests.post(f"{Settings.PARCELCLOUD_URL}{path}", headers=headers, json=data, timeout=300)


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


async def set_orders(info, order_id, order_number, partner_id, name) -> bool:
    """
    Установка статуса заказа.

    :param info: Информация о заказе (дата, получатель)
    :param order_id: Идентификатор заказа
    :return: None
    """
    data = {
        "parcelId": f"{order_id}",
        "recDate": normalize_delivery_date(info["date"]),
        "recName": info["receipient"],
        "comment": name,
    }

    try:
        response = parcelcloud_post("/deliveryparcel/set", data)
        response.raise_for_status()
        logger.info(f"""{name}.Ответ сервера: {response.status_code}, {response.text}""")
        response_text = json.loads(response.text)
        if response_text.get("error") is False:
            logger.info(
                f"""Успешно установлен статус 'Доставлено' 
                для заказа {order_id} для сервиса {name}."""
            )
            return True
        else:
            logger.info(
                f"""Не удалось установить статус 'Доставлено' для 
                заказа {order_id} для сервиса {name}."""
            )
            await send_set_status_error_to_telegram(
                partner_id=partner_id,
                parser_name=name,
                order_number=order_number,
                order_id=order_id,
                response_text=response.text,
            )
            return False
    except Exception as e:
        logger.error(f"❌ Ошибка установки статуса для заказа {order_id} ({name}): {e}")
        response_text = getattr(getattr(e, "response", None), "text", str(e))
        await send_set_status_error_to_telegram(
            partner_id=partner_id,
            parser_name=name,
            order_number=order_number,
            order_id=order_id,
            response_text=response_text,
        )
        return False
