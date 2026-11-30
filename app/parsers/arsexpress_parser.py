from loguru import logger

# Загрузка переменных окружения
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.support.ui import WebDriverWait

from app.parsers.base_parser import BaseParser
from config import Settings

# Снимок таблицы одним JS-вызовом: без ссылок на строки, которые таблица перерисовывает (Stale).
# null — результат по этому номеру ещё не отрисован.
TABLE_SNAPSHOT_JS = """
const table = document.querySelector('#wpr-data-table');
if (!table || !table.querySelector('thead') || !document.body.innerText.includes(arguments[0])) return null;
return Array.from(table.querySelectorAll('tbody tr')).map(row =>
    Array.from(row.querySelectorAll('td')).map(td => (td.querySelector('span.wpr-table-text') || td).innerText.trim())
);
"""


class ArsexpressParser(BaseParser):
    url = Settings.URL_ARSEXPRESS
    name = "Арсэкспресс"
    DEFAULT_WAIT_TIME: int = 30
    POLL_SECONDS: float = 1
    STABLE_READS = 3  # одинаковых снимков подряд: таблица перестала перерисовываться

    def _settled_snapshot(self, orderno):
        """Условие ожидания: снимок строк таблицы, когда он не меняется STABLE_READS опросов подряд."""
        history = []

        def condition(driver):
            snapshot = driver.execute_script(TABLE_SNAPSHOT_JS, orderno)
            if snapshot is None:
                history.clear()
                return False
            history.append(snapshot)
            recent = history[-self.STABLE_READS :]
            if len(recent) == self.STABLE_READS and all(s == snapshot for s in recent):
                return {"rows": snapshot}
            return False

        return condition

    def parse(self, orderno, driver):
        try:
            driver.get(f"{self.url}{orderno}")
        except Exception as e:
            logger.error(f"Ошибка при driver.get(): {e}")
            return None

        try:
            logger.info(f"Текущий URL: {driver.current_url}")
            logger.info(f"Заголовок страницы: {driver.title}")

            rows = WebDriverWait(driver, self.DEFAULT_WAIT_TIME, poll_frequency=self.POLL_SECONDS).until(
                self._settled_snapshot(orderno)
            )["rows"]
            if not rows:
                logger.info(f"{self.name}. По заказу {orderno} история отслеживания отсутствует.")
                return []

            parsed_data = [
                {"Дата": cells[0], "Статус": cells[1], "Примечание": cells[2] if len(cells) > 2 else ""}
                for cells in rows
                if len(cells) >= 2 and (cells[0] or cells[1])
            ]

            if not parsed_data:
                logger.error(f"{self.name}. Строки истории есть, но ни одну не удалось разобрать: {orderno}: {rows}")
                return None

            logger.info(f"{self.name}. Данные отслеживания: {parsed_data}")
            return parsed_data

        except TimeoutException as e:
            logger.error(
                f"{self.name}. Таймаут: результат по заказу {orderno} не отрисован или не стабилизировался: {e}"
            )
            return None
        except Exception as e:
            logger.error(f"{self.name}. Ошибка при обработке заказа {orderno}: {e}")
            return None

    def process_delivered_info(self, info):
        for event in info:
            if "доставлено" in event["Статус"].lower():
                return {
                    "date": event["Дата"],
                    "receipient": event["Примечание"],
                    "status": "Доставлено",
                }
        return None
