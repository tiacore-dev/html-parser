import asyncio
from datetime import datetime, timezone

import requests
from loguru import logger

from app.database.models import ParsingLog
from app.handlers.telegram_handler import send_report_to_telegram
from app.parsers.arsexpress_parser import ArsexpressParser
from app.parsers.avis_logistics_parser import AvisLogisticsParser
from app.parsers.base_parser import BaseParser
from app.parsers.bizon_parser import BizonExpressParser
from app.parsers.plex_post_parser import PlexPostParser
from app.parsers.rasstoyaniya_net_parser import RasstoyaniyaNetParser
from app.parsers.sib_express_parser import SibExpressParser
from app.parsers.sp_service_ekaterinburg_parser import SPServiceEkaterinburgParser
from app.parsers.sp_service_tyumen_parser import SPServiceTyumenParser
from app.parsers.svs import get_orders, set_orders, submit_pod_run
from app.parsers.vip_mail_ufa_parser import VIPMailUfaParser
from app.utils.driver import selenium_driver


async def save_log(
    partner_id, order_id, order_number, parser_name, success, status=None, error_message=None, raw_data=None
):
    # Сбой записи лога не должен менять итог уже обработанного заказа
    try:
        await ParsingLog.create(
            partner_id=partner_id,
            order_id=order_id,
            order_number=order_number,
            parser_name=parser_name,
            success=success,
            status=status,
            error_message=error_message,
            raw_data=raw_data,
        )
    except Exception as e:
        logger.error(f"❌ Не удалось записать parsing_log для заказа {order_number!r} ({partner_id}): {e}")


PARSER_REGISTRY = {
    "vip_mail_ufa": {"partner_id": "90b470a2-a775-11e7-ad08-74d43522d93b", "parser": VIPMailUfaParser()},
    "arsexpress": {"partner_id": "1034e0be-855a-11ea-80dd-74d43522d93b", "parser": ArsexpressParser()},
    "rasstoyaniya_net": {"partner_id": "b3116f3b-9f4a-11e7-a536-00252274a609", "parser": RasstoyaniyaNetParser()},
    "arsexpress_2": {"partner_id": "637276a0-d453-11f1-9929-f403433d1b1b", "parser": ArsexpressParser()},
    "plex_post": {"partner_id": "d56a2a0c-6339-11e8-80b5-74d43522d93b", "parser": PlexPostParser()},
    "plex_post_2": {"partner_id": "6e1759c5-ad4d-11ef-b438-d85ed3a38e2b", "parser": PlexPostParser()},
    "plex_post_3": {"partner_id": "6d033b1a-280e-11ed-8113-74d43522d93b", "parser": PlexPostParser()},
    "plex_post_4": {"partner_id": "b4a37738-bb21-11e7-9bdb-74d43522d93b", "parser": PlexPostParser()},
    "bizon_express": {"partner_id": "6208860c-f583-11ef-9de4-a1ec92d2beb8", "parser": BizonExpressParser()},
    "avis_logistics": {"partner_id": "076db763-9c54-11e7-aa9c-00252274a609", "parser": AvisLogisticsParser()},
    "sp_service_tyumen": {"partner_id": "26d49356-559c-11eb-80ef-74d43522d93b", "parser": SPServiceTyumenParser()},
    "sib_express": {"partner_id": "33c8793d-96c2-11e7-b541-00252274a609", "parser": SibExpressParser()},
    "sp_service_ekaterinburg": {
        "partner_id": "1d4be527-c61e-11e7-9bdb-74d43522d93b",
        "parser": SPServiceEkaterinburgParser(),
    },
}

partners = {item["partner_id"]: item["parser"] for item in PARSER_REGISTRY.values()}


def get_parser_debug_list():
    return [
        {"parser_key": parser_key, "partner_id": parser_info["partner_id"], "parser_name": parser_info["parser"].name}
        for parser_key, parser_info in PARSER_REGISTRY.items()
    ]


def get_parser_for_debug(parser_key: str):
    return PARSER_REGISTRY.get(parser_key)


def get_parser_orders_for_debug(parser_key: str):
    parser_info = get_parser_for_debug(parser_key)
    if parser_info is None:
        return None

    orders = get_orders(parser_info["partner_id"])
    return {
        "parser_key": parser_key,
        "partner_id": parser_info["partner_id"],
        "parser_name": parser_info["parser"].name,
        "orders": orders,
    }


OUTCOMES = ("delivered", "otherStatuses", "notFound", "errors")


def _utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_run_report(customer, started_at, requested, outcomes, run_failed):
    """Итоговый отчёт прогона по одному клиенту; счётчики выводятся только из итогов заказов.

    Контракт отчёта проверяет validate_pod_run() перед отправкой в ParcelCloud.
    """
    finished_at = max(_utc_now(), started_at)
    report = {
        "customer": customer,
        "startedAt": _iso(started_at),
        "finishedAt": _iso(finished_at),
        "requested": requested,
        **{name: outcomes.count(name) for name in OUTCOMES},
        "runFailed": run_failed,
    }
    return report


async def _finish_run(partner_id, parser, report, status_errors, error=None):
    """Логирует итог прогона, отправляет его в ParcelCloud и собирает сводку партнёра."""
    logger.info(f"📊 Итог прогона: {report}")
    summary = _summary(partner_id, parser, report, error)
    summary["statusErrors"] = status_errors
    summary["sync"] = await submit_pod_run(report)
    return summary


def _summary(partner_id, parser, report, error=None):
    # Старые поля отчёта выводятся из канонических итогов
    summary = {
        "partner_id": partner_id,
        "name": parser.name,
        "total": report["requested"],
        "parsed": report["delivered"] + report["otherStatuses"],
        "delivered": report["delivered"],
        "undelivered": report["otherStatuses"] + report["notFound"],
        "failed": report["errors"],
        "run": report,
    }
    if error:
        summary["error"] = error
    return summary


async def process_order(partner_id, parser: BaseParser, order, status_errors: list) -> str:
    """Обрабатывает один заказ и пишет лог. Возвращает ровно один итог из OUTCOMES.

    Детали неудачного выставления статуса в SVS добавляются в status_errors.
    """
    order_id = order.get("id") if isinstance(order, dict) else None
    order_number = order.get("number") if isinstance(order, dict) else None
    if not order_id or not order_number:
        logger.warning(f"⚠️ Некорректный заказ партнёра {partner_id}: {order!r}")
        await save_log(
            partner_id,
            order_id,
            order_number or "",
            parser.name,
            success=False,
            error_message="Некорректный заказ: нет ID или номера",
        )
        return "errors"

    async def log(success, status=None, error_message=None, raw_data=None):
        await save_log(partner_id, order_id, order_number, parser.name, success, status, error_message, raw_data)

    try:
        with selenium_driver() as driver:
            info = parser.parse(order_number, driver)
    except Exception as e:
        handle_error(order_number, e)
        await log(False, "Ошибка парсинга", str(e))
        return "errors"

    if info is None:
        logger.warning(f"❌ Ошибка парсинга для заказа {order_number}")
        await log(False, "Ошибка парсинга", raw_data={})
        return "errors"

    if not isinstance(info, (list, dict)):
        logger.warning(f"❌ Некорректный тип данных отслеживания для заказа {order_number}: {type(info).__name__}")
        await log(False, "Ошибка парсинга", "Некорректные данные отслеживания")
        return "errors"

    if not info:
        logger.info(f"🔍 Заказ {order_number} не найден")
        await log(True, "Не найден", raw_data={})
        return "notFound"

    try:
        result = parser.process_delivered_info(info)
    except Exception as e:
        handle_error(order_number, e)
        await log(False, "Ошибка обработки", str(e), info)
        return "errors"

    if result is None:
        logger.info(f"⏳ Заказ {order_number} не доставлен")
        await log(True, "Не доставлено", raw_data=info)
        return "otherStatuses"

    if not isinstance(result, dict) or not result.get("date"):
        logger.warning(f"⚠️ Некорректные данные о доставке для заказа {order_number}: {result!r}")
        await log(False, "Ошибка обработки", "Некорректные данные о доставке", info)
        return "errors"

    status = result.get("status") or "Нет статуса"
    try:
        set_error = await set_orders(result, order_id, order_number, partner_id, parser.name)
    except Exception as e:
        logger.exception(f"❌ Ошибка выставления статуса для заказа {order_number}: {e}")
        set_error = {
            "customer": partner_id,
            "parcelId": order_id,
            "parcelNumber": order_number,
            "httpStatus": None,
            "message": f"{type(e).__name__}: {e}",
        }

    if set_error:
        status_errors.append(set_error)
        http = f"HTTP {set_error['httpStatus']}: " if set_error["httpStatus"] is not None else ""
        await log(False, status, f"Не удалось выставить статус в SVS: {http}{set_error['message']}", info)
        return "errors"

    await log(True, status, raw_data=info)
    return "delivered"


async def process_orders_for_partner(partner_id, parser: BaseParser):
    """Один полный прогон по одному клиенту: общий путь для планировщика и ручного run-all."""
    logger.info(f"🔍 Обработка заказов для партнёра: {parser.name} ({partner_id})")
    attempt_started_at = _utc_now()
    try:
        orders = get_orders(partner_id)
    except Exception as e:
        orders = {"error": f"{type(e).__name__}: {e}"}

    if not isinstance(orders, list):
        error = orders.get("error") if isinstance(orders, dict) else None
        error = error or "Unexpected response structure"
        logger.warning(f"Не удалось получить заказы для партнёра {parser.name} ({partner_id}): {error}")
        await save_log(partner_id, None, "", parser.name, success=False, error_message=error)
        report = build_run_report(partner_id, attempt_started_at, 0, [], run_failed=True)
        return await _finish_run(partner_id, parser, report, [], error)

    started_at = _utc_now()
    requested = len(orders)
    if not orders:
        logger.warning(f"Нет заказов для партнёра {parser.name}")
        await save_log(partner_id, None, "", parser.name, success=False, error_message="Нет заказов")

    outcomes = []
    status_errors = []
    run_error = None
    try:
        for order in orders:
            outcomes.append(await process_order(partner_id, parser, order, status_errors))
            if len(outcomes) < requested:
                await asyncio.sleep(15)
    except Exception as e:
        logger.exception(f"❌ Критическая ошибка прогона партнёра {partner_id}: {e}")
        run_error = f"{type(e).__name__}: {e}"

    # Необработанные из-за критической ошибки заказы считаются ошибками
    outcomes += ["errors"] * (requested - len(outcomes))
    report = build_run_report(partner_id, started_at, requested, outcomes, run_failed=run_error is not None)
    return await _finish_run(partner_id, parser, report, status_errors, run_error)


def handle_error(order_number, error):
    if isinstance(error, requests.exceptions.ConnectionError):
        logger.error(f"Connection error for order {order_number}: {error}")
    else:
        logger.error(f"Error processing order {order_number}: {error}")


async def run_parser_for_debug(parser_key: str):
    parser_info = get_parser_for_debug(parser_key)
    if parser_info is None:
        return None

    return {
        "parser_key": parser_key,
        "partner_id": parser_info["partner_id"],
        "parser_name": parser_info["parser"].name,
        "summary": await process_orders_for_partner(parser_info["partner_id"], parser_info["parser"]),
    }


async def parser_main():
    logger.info("🚀 Последовательная обработка всех партнёров")
    summary = []

    for partner_id, parser in partners.items():
        try:
            result = await process_orders_for_partner(partner_id, parser)
            summary.append(result)
        except Exception as e:
            logger.exception(f"❌ Ошибка при обработке партнёра {partner_id}: {e}")
            summary.append(
                {
                    "partner_id": partner_id,
                    "name": parser.name,
                    "total": 0,
                    "success": 0,
                    "failed": 0,
                    "error": str(e),
                }
            )

    await send_report_to_telegram(summary)
