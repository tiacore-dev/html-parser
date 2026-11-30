"""Ожидание итогового состояния и «нет данных»: Plex Post, Arsexpress, SP Service. Запуск: python -m unittest tests.test_no_data_parsers"""

import unittest

from app.parsers.arsexpress_parser import ArsexpressParser
from app.parsers.plex_post_parser import PlexPostParser
from app.parsers.sp_service_tyumen_parser import SPServiceTyumenParser


class El:
    def __init__(self, text="", displayed=True, children=None):
        self.text, self.displayed, self.children = text, displayed, children or {}

    def is_displayed(self):
        return self.displayed

    def find_elements(self, _by, selector):
        return self.children.get(selector, [])


class Driver(El):
    current_url = title = ""

    def __init__(self, children=None, snapshots=()):
        super().__init__(children=children)
        self.snapshots = list(snapshots)

    def get(self, _url):
        pass

    def execute_script(self, _js, *_args):
        return self.snapshots.pop(0) if len(self.snapshots) > 1 else self.snapshots[0]


class PlexPostTest(unittest.TestCase):
    def test_empty_container_is_not_final(self):
        driver = Driver({"#tracking-results .alert.alert-warning": [], "tracking-results": [El("")]})
        self.assertFalse(PlexPostParser()._search_result(driver))

    def test_no_data_warning(self):
        warning = El("По введенным накладным данных нет!")
        driver = Driver({"#tracking-results .alert.alert-warning": [warning], "tracking-results": [El(warning.text)]})
        self.assertEqual(PlexPostParser()._search_result(driver), "no_data")

    def test_hidden_warning_ignored(self):
        warning = El("По введенным накладным данных нет!", displayed=False)
        driver = Driver({"#tracking-results .alert.alert-warning": [warning], "tracking-results": [El("")]})
        self.assertFalse(PlexPostParser()._search_result(driver))

    def test_events(self):
        driver = Driver({"tracking-results": [El("8150-801539\n01.11.2026 10:00 - Доставлено Иванов")]})
        self.assertEqual(
            PlexPostParser()._search_result(driver), [{"Дата": "01.11.2026 10:00", "Статус": "Доставлено Иванов"}]
        )


class ArsexpressTest(unittest.TestCase):
    def setUp(self):
        self.parser = ArsexpressParser()
        self.parser.POLL_SECONDS = 0.01
        self.parser.DEFAULT_WAIT_TIME = 1

    def test_settled_empty_tbody_is_not_found(self):
        self.assertEqual(self.parser.parse("1905-801317", Driver(snapshots=[None, None, []])), [])

    def test_temporary_rows_then_empty(self):
        driver = Driver(snapshots=[[["Загрузка..."]], [["Загрузка..."]], [], []])
        self.assertEqual(self.parser.parse("1905-801317", driver), [])

    def test_rows_after_empty_loading_state(self):
        row = ["01.11.2026", "Доставлено", "Иванов"]
        driver = Driver(snapshots=[[], [row]])
        self.assertEqual(
            self.parser.parse("1", driver), [{"Дата": "01.11.2026", "Статус": "Доставлено", "Примечание": "Иванов"}]
        )

    def test_unparseable_rows_is_error(self):
        self.assertIsNone(self.parser.parse("1", Driver(snapshots=[[["", ""]]])))

    def test_result_never_rendered_is_error(self):
        self.assertIsNone(self.parser.parse("1", Driver(snapshots=[None])))


class SPServiceTest(unittest.TestCase):
    ALERT = "div.alert.alert-info.text-center"

    def test_no_data_alert(self):
        driver = Driver({self.ALERT: [El("\n    Ничего не найдено.\n")]})
        self.assertEqual(SPServiceTyumenParser().parse("1", driver), {})

    def test_empty_table_is_not_final(self):
        driver = Driver({self.ALERT: [], "div.main-table": [El()]})
        self.assertFalse(SPServiceTyumenParser._search_result(driver))

    def test_populated_table(self):
        table = El(children={"div.row": [El()]})
        self.assertIs(SPServiceTyumenParser._search_result(Driver({"div.main-table": [table]})), table)


if __name__ == "__main__":
    unittest.main()
