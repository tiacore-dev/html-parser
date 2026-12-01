from loguru import logger
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from app.parsers.base_parser import BaseParser
from app.utils.helpers import dump_debug, retry_on_stale

# Язык страницы следует за локалью браузера: в проде Firefox en-US -> «No results found.»
NO_DATA_TEXTS = ("Ничего не найдено", "No results found")
ALERT_SELECTOR = "div.alert.alert-info.text-center"


class SPServiceBaseParser(BaseParser):
    @retry_on_stale(retries=5, delay=1)
    def _parse_row(self, row):
        cols = row.find_elements(By.CSS_SELECTOR, "div.col-8.font-14.pt-0.pb-2, div.col-4.font-14.pt-0.pb-2")
        if len(cols) == 2:
            key = cols[0].text.strip().rstrip(":")
            value = cols[1].text.strip()
            return key, value
        return None, None

    @staticmethod
    def _search_result(driver):
        """Условие ожидания: "no_data", заполненная div.main-table или False, пока ответ не отрисован."""
        alerts = driver.find_elements(By.CSS_SELECTOR, ALERT_SELECTOR)
        if any(a.is_displayed() and any(t in a.text for t in NO_DATA_TEXTS) for a in alerts):
            return "no_data"
        tables = driver.find_elements(By.CSS_SELECTOR, "div.main-table")
        if tables and tables[0].find_elements(By.CSS_SELECTOR, "div.row"):
            return tables[0]
        return False

    def parse(self, orderno, driver):
        try:
            full_url = f"{self.url}?orderno={orderno}&singlebutton=submit"
            driver.get(full_url)
            logger.info(f"{self.name}. Текущий URL: {driver.current_url}")
            logger.info(f"Заголовок страницы: {driver.title}")

            wait = WebDriverWait(driver, 15, ignored_exceptions=(StaleElementReferenceException,))

            # «нет данных» может появиться асинхронно: ждём его или заполненную таблицу
            main_table = wait.until(self._search_result)
            if isinstance(main_table, str):  # "no_data"
                logger.warning(f"{self.name}. По заказу {orderno} ничего не найдено.")
                return {}

            rows = main_table.find_elements(By.CSS_SELECTOR, "div.row")
            data = {}

            for idx, row in enumerate(rows):
                try:
                    key, value = self._parse_row(row)
                    if key:
                        data[key] = value
                except Exception as e:
                    logger.warning(f"{self.name}. Ошибка при обработке строки {idx}: {e}")

            if not data:
                logger.warning(f"{self.name}. Нет данных по заказу {orderno}")
                return None

            logger.info(f"{self.name}. Полученные данные для заказа {orderno}: {data}")
            return data

        except TimeoutException:
            # Диагностика не должна терять лог таймаута: DOM может смениться, драйвер — упасть
            try:
                # Один JS-снимок без ссылок на элементы — StaleElementReferenceException невозможен
                alerts, table = driver.execute_script(
                    "const t = document.querySelector('div.main-table');"
                    "return [[...document.querySelectorAll(arguments[0])]"
                    ".filter(a => a.offsetParent !== null).map(a => a.innerText.trim()),"
                    "t ? t.outerHTML.slice(0, 1000) : null];",
                    ALERT_SELECTOR,
                )
                details = f"title={driver.title!r}, url={driver.current_url}, alerts={alerts}, main-table={table!r}"
            except Exception as e:
                details = f"диагностика недоступна: {type(e).__name__}: {e}"
            logger.error(
                f"{self.name}. Таймаут при заказе {orderno}: нет ни «нет данных», ни заполненной main-table. {details}"
            )
            try:
                dump_debug(driver, f"debug_{orderno}")
            except Exception as e:
                logger.warning(f"{self.name}. Не удалось сохранить debug для заказа {orderno}: {e}")
            return None
        except Exception as e:
            logger.error(f"{self.name}. Ошибка при парсинге заказа {orderno}: {e}")
            dump_debug(driver, f"debug_{orderno}")
            return None

    def process_delivered_info(self, info):
        # Названия полей зависят от локали браузера (значения — нет): en-US в проде, ru-RU — запасной вариант
        def field(en, ru):
            return info.get(en) or info.get(ru) or ""

        date = field("Date parcel received", "Дата вручения")
        if date:
            return {
                "date": f"{date} {field('Time parcel received', 'Время вручения')}".strip(),
                "receipient": field("Delivery info", "Инфо о доставке"),
                "status": field("Status", "Статус"),
            }
        return None
