from loguru import logger
from selenium.common.exceptions import NoSuchElementException, StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from app.parsers.base_parser import BaseParser
from app.utils.helpers import dump_debug, retry_on_stale
from config import Settings

NOT_FOUND_SELECTOR = "#traceTabs #responseError2"
NOT_FOUND_TEXT = "Курьерская накладная не найдена"
CONTENT_SELECTOR = "#traceTabs div.window__trace_content"
# .bold — ячейки заголовка таблицы («Дата/Время», «Событие», «Местонахождение»)
CELL_SELECTOR = "div.trace__row_title.text:not(.bold)"


class AvisLogisticsParser(BaseParser):
    url = Settings.URL_AVIS_LOGISTICS
    name = "Авис-Логистик"
    DEFAULT_WAIT_TIME = 30

    @retry_on_stale(retries=5, delay=1)
    def _parse_status_block(self, block):
        rows = block.find_elements(By.CSS_SELECTOR, "div.window__trace_row")
        data = []
        for row in rows:
            cols = row.find_elements(By.CSS_SELECTOR, CELL_SELECTOR)
            if len(cols) == 3:
                data.append(
                    {
                        "date": cols[0].text.strip(),
                        "status": cols[1].text.strip(),
                        "city": cols[2].text.strip(),
                    }
                )
        return data

    @retry_on_stale(retries=5, delay=1)
    def _parse_receiver_info(self, block):
        receiver_rows = block.find_elements(By.CSS_SELECTOR, "div.window__trace_row")
        if receiver_rows:
            last = receiver_rows[-1].find_elements(By.CSS_SELECTOR, CELL_SELECTOR)
            if len(last) == 3:
                return {"date": last[0].text.strip(), "receiver_name": last[1].text.strip(), "receiver_role": last[2].text.strip(), "status": "receiver"}
        return None

    @staticmethod
    def _search_result(driver):
        """Условие ожидания: "no_data", блоки с событиями или False, пока ответ не отрисован."""
        errors = driver.find_elements(By.CSS_SELECTOR, NOT_FOUND_SELECTOR)
        if any(e.is_displayed() and NOT_FOUND_TEXT in e.text for e in errors):
            return "no_data"
        blocks = driver.find_elements(By.CSS_SELECTOR, CONTENT_SELECTOR)
        rows = blocks[-1].find_elements(By.CSS_SELECTOR, "div.window__trace_row") if blocks else []
        if any(len(r.find_elements(By.CSS_SELECTOR, CELL_SELECTOR)) == 3 for r in rows):
            return blocks
        return False

    def parse(self, orderno, driver):
        orderno = str(orderno).strip()  # из SVS приходят номера с пробелами; ведущие нули сохраняются
        try:
            trace_url = f"{self.url}?trace={orderno}"
            driver.get(trace_url)

            logger.info(f"{self.name}. Текущий URL: {driver.current_url}")
            logger.info(f"Заголовок страницы: {driver.title}")

            wait = WebDriverWait(driver, 15, ignored_exceptions=(StaleElementReferenceException,))
            # Ждём итоговый ответ AJAX: «накладная не найдена» или таблицу с событиями
            blocks = wait.until(self._search_result)
            if isinstance(blocks, str):  # "no_data"
                logger.warning(f"{self.name}. Курьерская накладная {orderno} не найдена.")
                return []

            data = []

            # Последний блок — события
            last_block = blocks[-1]
            data.extend(self._parse_status_block(last_block))

            # Предпоследний блок — данные получателя
            if len(blocks) >= 2:
                receiver_info = self._parse_receiver_info(blocks[-2])
                if receiver_info:
                    data.append(receiver_info)

            if not data:
                logger.warning(f"{self.name}. Нет данных по заказу {orderno}")
                return None

            logger.info(f"{self.name}. Данные по заказу {orderno}: {data}")
            return data

        except TimeoutException:
            # Один JS-снимок без ссылок на элементы — StaleElementReferenceException невозможен
            try:
                errors, tabs = driver.execute_script(
                    "const t = document.querySelector('#traceTabs');"
                    "return [[...document.querySelectorAll('#responseError, #responseError2')]"
                    ".map(e => e.innerText.trim()).filter(Boolean),"
                    "t ? t.outerHTML.slice(0, 1000) : null];"
                )
                details = f"title={driver.title!r}, url={driver.current_url}, errors={errors}, traceTabs={tabs!r}"
            except Exception as e:
                details = f"диагностика недоступна: {type(e).__name__}: {e}"
            logger.error(f"{self.name}. Таймаут при заказе {orderno}: нет ни «не найдена», ни событий. {details}")
            try:
                dump_debug(driver, f"debug_avis_{orderno}")
            except Exception as e:
                logger.warning(f"{self.name}. Не удалось сохранить debug для заказа {orderno}: {e}")
            return None
        except NoSuchElementException as e:
            logger.error(f"{self.name}. Элемент не найден при заказе {orderno}: {e}")
            return None
        except Exception as e:
            logger.error(f"{self.name}. Ошибка при парсинге заказа {orderno}: {e}")
            return None

    def process_delivered_info(self, info):
        result = None
        for event in info:
            if event.get("status") == "Доставлено":
                receiver_info = info[-1]
                if receiver_info.get("receiver_name"):
                    result = {
                        "date": event["date"],
                        "receipient": receiver_info["receiver_name"],
                        "status": "Доставлено",
                    }
        return result
