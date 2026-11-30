from loguru import logger
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from app.parsers.base_parser import BaseParser
from app.utils.helpers import safe_click

# Загрузка переменных окружения
from config import Settings

NO_DATA_TEXT = "По введенным накладным данных нет"


class PlexPostParser(BaseParser):
    url = Settings.URL_PLEX_POST
    name = "Плекс Пост"
    DEFAULT_WAIT_TIME = 30

    @staticmethod
    def _extract_events(text):
        results = []
        for line in text.splitlines():
            parts = line.split(" - ", 1)
            if len(parts) == 2:
                results.append({"Дата": parts[0].strip(), "Статус": parts[1].strip()})
        return results

    def _search_result(self, driver):
        """Условие ожидания: "no_data", список событий или False, пока ответ не отрисован."""
        warnings = driver.find_elements(By.CSS_SELECTOR, "#tracking-results .alert.alert-warning")
        if any(w.is_displayed() and NO_DATA_TEXT in w.text for w in warnings):
            return "no_data"
        blocks = driver.find_elements(By.ID, "tracking-results")
        return (blocks and self._extract_events(blocks[0].text)) or False

    def parse(self, orderno, driver):
        try:
            driver.get(self.url)
            wait = WebDriverWait(driver, self.DEFAULT_WAIT_TIME, ignored_exceptions=(StaleElementReferenceException,))

            # Ждём поле и вводим номер
            code_field = wait.until(EC.presence_of_element_located((By.NAME, "codes")))
            code_field.clear()
            code_field.send_keys(orderno)

            # Жмем на кнопку (через safe_click)
            safe_click(driver, '//*[@id="btn-tracking"]', "кнопка Трекинга")

            # Контейнер есть сразу, ответ рисуется асинхронно: ждём «нет данных» или события
            result = wait.until(self._search_result)
            if result == "no_data":
                logger.warning(f"{self.name}. Для заказа {orderno} нет данных на сайте.")
                return {}

            logger.info(f"{self.name}. Данные отслеживания: {result}")
            return result

        except TimeoutException as e:
            logger.error(f"{self.name}. Таймаут или нераспознанный результат для заказа {orderno}: {e}")
            return None
        except Exception as e:
            logger.error(f"{self.name}. Ошибка при обработке заказа {orderno}: {e}")
            return None

    def process_delivered_info(self, info):
        for event in info:
            if "доставлено" in event["Статус"].lower():
                return {
                    "date": event["Дата"],
                    "receipient": event["Статус"].split()[-1],
                    "status": "Доставлено",
                }
        return None
