# Базовый класс для всех парсеров


class BaseParser:
    """
    Контракт parse(orderno, driver):
    - None — техническая ошибка (таймаут, ошибка Selenium, сломанная вёрстка,
      не удалось извлечь ни одной строки при наличии строк);
    - пустой list/dict — перевозчик явно ответил, что данных нет;
    - непустой list/dict — данные отслеживания есть.
    Исключение из parse() тоже считается технической ошибкой.

    Контракт process_delivered_info(info) (вызывается только для непустого info):
    - dict с ключами date, receipient, status — доставка подтверждена;
    - None — доставка не подтверждена.
    """

    name = "BaseParser"
    url = "url"

    def parse(self, orderno, driver):
        raise NotImplementedError("Этот метод должен быть переопределён в подклассах.")

    def process_delivered_info(self, info):
        raise NotImplementedError("Этот метод должен быть переопределён в подклассах.")
