import hashlib
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from datetime import date, datetime
from unittest.mock import patch

os.environ.setdefault(
    "WEIBO_MONITOR_HOME", os.path.join(tempfile.gettempdir(), "weibo-monitor-tests")
)

if importlib.util.find_spec("playwright") is None:
    playwright_module = types.ModuleType("playwright")
    sync_api_module = types.ModuleType("playwright.sync_api")

    class _PlaywrightType:
        pass

    def _missing_playwright():
        raise RuntimeError("Playwright is not installed in this test interpreter")

    sync_api_module.Page = _PlaywrightType
    sync_api_module.Browser = _PlaywrightType
    sync_api_module.BrowserContext = _PlaywrightType
    sync_api_module.sync_playwright = _missing_playwright
    playwright_module.sync_api = sync_api_module
    sys.modules["playwright"] = playwright_module
    sys.modules["playwright.sync_api"] = sync_api_module

if "dotenv" not in sys.modules and importlib.util.find_spec("dotenv") is None:
    dotenv_module = types.ModuleType("dotenv")
    dotenv_module.load_dotenv = lambda *args, **kwargs: False
    sys.modules["dotenv"] = dotenv_module

from crawler.chat_crawler import (
    CHAT_MSG_AVATAR,
    CHAT_MSG_CARD_TEXT,
    CHAT_MSG_ITEM,
    CHAT_MSG_SENDER,
    CHAT_MSG_TEXT,
    SIDEBAR_SESSION,
    CrawlResult,
    ParsedMessage,
    WeiboChatCrawler,
    normalise_group_name,
    parse_weibo_time_marker,
    stable_sender_id,
)
import crawler.chat_crawler as crawler_module


class FakeElement:
    def __init__(self, *, text="", attrs=None, children=None):
        self._text = text
        self._attrs = attrs or {}
        self._children = children or {}

    def query_selector(self, selector):
        return self._children.get(selector)

    def inner_text(self):
        return self._text

    def get_attribute(self, name):
        return self._attrs.get(name)


class FakePage:
    def __init__(self, elements):
        self._elements = elements

    def query_selector_all(self, _selector):
        return self._elements


class FakeTextLocator:
    def __init__(self, text):
        self.text = text

    def count(self):
        return 1

    def inner_text(self):
        return self.text


class FakeSession:
    def __init__(self, name, *, attrs=None):
        self.name = name
        self.attrs = attrs or {}
        self.clicked = False

    def locator(self, selector):
        assert selector == ".username"
        return FakeTextLocator(self.name)

    def get_attribute(self, name):
        return self.attrs.get(name)

    def click(self):
        self.clicked = True


class FakeLocatorCollection:
    def __init__(self, items):
        self.items = items

    def all(self):
        return self.items


class FakeSidebarPage:
    def __init__(self, sessions, *, locators=None):
        self.sessions = sessions
        self.locators = locators or {}

    def wait_for_selector(self, selector, timeout):
        assert selector == SIDEBAR_SESSION
        assert timeout == 10000

    def locator(self, selector):
        if selector == SIDEBAR_SESSION:
            return FakeLocatorCollection(self.sessions)
        return FakeLocatorCollection(self.locators.get(selector, []))


class FakeDatabase:
    def __init__(self):
        self.calls = []
        self._seen = set()

    def insert_message(self, **kwargs):
        self.calls.append(kwargs)
        source_id = kwargs["source_msg_id"]
        if source_id and source_id in self._seen:
            return None
        if source_id:
            self._seen.add(source_id)
        return 100 + len(self.calls)


class FailingDatabase:
    def insert_message(self, **_kwargs):
        raise RuntimeError("private.example/secret-message")


class FakeNavigationPage:
    def __init__(self):
        self.destinations = []
        self.url = "https://private.example/should-not-be-logged"

    def goto(self, url, **_kwargs):
        self.destinations.append(url)


class TimeParsingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 2, 15, 30, 0)

    def test_common_weibo_markers(self):
        self.assertEqual(
            parse_weibo_time_marker("09:05", now=self.now),
            "2026-01-02 09:05:00",
        )
        self.assertEqual(
            parse_weibo_time_marker("昨天 23:59", now=self.now),
            "2026-01-01 23:59:00",
        )
        self.assertEqual(
            parse_weibo_time_marker("12-31 08:07", now=self.now),
            "2025-12-31 08:07:00",
        )
        self.assertEqual(
            parse_weibo_time_marker("2024-03-04 5:06", now=self.now),
            "2024-03-04 05:06:00",
        )
        self.assertEqual(
            parse_weibo_time_marker("周三 07:08", now=self.now),
            "2025-12-31 07:08:00",
        )
        self.assertEqual(
            parse_weibo_time_marker("上周三 07:08", now=self.now),
            "2025-12-24 07:08:00",
        )

    def test_time_only_marker_keeps_explicit_history_date(self):
        self.assertEqual(
            parse_weibo_time_marker("10:11", now=self.now, base_date=date(2024, 6, 7)),
            "2024-06-07 10:11:00",
        )

    def test_invalid_marker_is_not_forced_to_today(self):
        self.assertIsNone(parse_weibo_time_marker("上个月", now=self.now))
        self.assertIsNone(parse_weibo_time_marker("25:99", now=self.now))


class GroupSelectionTests(unittest.TestCase):
    def test_name_normalisation_is_unicode_and_whitespace_aware(self):
        self.assertEqual(normalise_group_name(" 研发\u3000  群\u200b "), "研发 群")

    @patch("crawler.chat_crawler.random_delay")
    def test_only_unique_normalised_exact_match_is_clicked(self, _delay):
        exact = FakeSession("研发 群", attrs={"aria-selected": "true"})
        substring = FakeSession("研发 群（旧）")
        crawler = WeiboChatCrawler(
            group_name="  研发\u3000群  ", group_id="123", db=FakeDatabase()
        )
        crawler._page = FakeSidebarPage([substring, exact])

        self.assertTrue(crawler._click_group_in_sidebar())
        self.assertTrue(exact.clicked)
        self.assertFalse(substring.clicked)

    @patch("crawler.chat_crawler.random_delay")
    def test_substring_only_match_is_rejected(self, _delay):
        substring = FakeSession("研发群（旧）")
        crawler = WeiboChatCrawler(group_name="研发群", group_id="123", db=FakeDatabase())
        crawler._page = FakeSidebarPage([substring])

        self.assertFalse(crawler._click_group_in_sidebar())
        self.assertFalse(substring.clicked)

    @patch("crawler.chat_crawler.random_delay")
    def test_duplicate_exact_names_are_rejected(self, _delay):
        first = FakeSession("研发群")
        second = FakeSession(" 研发群 ")
        crawler = WeiboChatCrawler(group_name="研发群", group_id="123", db=FakeDatabase())
        crawler._page = FakeSidebarPage([first, second])

        self.assertFalse(crawler._click_group_in_sidebar())
        self.assertFalse(first.clicked)
        self.assertFalse(second.clicked)

    @patch("crawler.chat_crawler.random_delay")
    def test_mismatched_current_chat_title_rejects_clicked_session(self, _delay):
        candidate = FakeSession("研发群")
        crawler = WeiboChatCrawler(group_name="研发群", group_id="123", db=FakeDatabase())
        crawler._page = FakeSidebarPage(
            [candidate], locators={".chat-title": [FakeTextLocator("其他群")]}
        )

        self.assertFalse(crawler._click_group_in_sidebar())
        self.assertTrue(candidate.clicked)

    @patch("crawler.chat_crawler.random_delay")
    def test_missing_post_click_evidence_is_rejected(self, _delay):
        candidate = FakeSession("研发群")
        crawler = WeiboChatCrawler(group_name="研发群", group_id="123", db=FakeDatabase())
        crawler._page = FakeSidebarPage([candidate])

        self.assertFalse(crawler._click_group_in_sidebar())
        self.assertTrue(candidate.clicked)

    @patch("crawler.chat_crawler.is_page_authenticated", return_value=True)
    @patch("crawler.chat_crawler.is_login_redirect", return_value=False)
    @patch("crawler.chat_crawler.random_delay")
    @patch("crawler.chat_crawler.get_weibo_chat_url", return_value="https://api.weibo.com/chat/#safe")
    def test_navigation_uses_validated_url_builder(
        self, url_builder, _delay, _redirect, _authenticated
    ):
        crawler = WeiboChatCrawler(group_name="研发群", group_id="123", db=FakeDatabase())
        crawler._page = FakeNavigationPage()

        self.assertTrue(crawler._navigate_to_chat())
        url_builder.assert_called_once_with("123")
        self.assertEqual(crawler._page.destinations, ["https://api.weibo.com/chat/#safe"])


class MessageParsingTests(unittest.TestCase):
    def test_stable_sender_id_uses_sha256(self):
        expected = hashlib.sha256("张三".encode("utf-8")).hexdigest()[:20]
        self.assertEqual(stable_sender_id("张三"), expected)
        self.assertEqual(stable_sender_id(" 张三 "), expected)

    def test_parser_prefers_real_dom_ids_and_parses_yesterday(self):
        time_li = FakeElement(children={"p.time": FakeElement(text="昨天 09:30")})
        name = FakeElement(text="张三", attrs={"usercard": "id=9988"})
        message_item = FakeElement(
            attrs={"data-mid": "wb-7788"},
            children={
                CHAT_MSG_SENDER: name,
                CHAT_MSG_TEXT: FakeElement(text="测试消息"),
                CHAT_MSG_CARD_TEXT: None,
                CHAT_MSG_AVATAR: FakeElement(attrs={"src": "https://img.example/avatar.jpg"}),
            },
        )
        message_li = FakeElement(
            attrs={"data-msg-id": "7788"},
            children={
                "p.time": None,
                CHAT_MSG_ITEM: message_item,
                ".hidden": FakeElement(text="msgid: should-not-win"),
            },
        )
        crawler = WeiboChatCrawler(group_id="group", db=FakeDatabase())
        crawler._page = FakePage([time_li, message_li])

        messages = crawler._parse_messages()

        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].msg_id, "7788")
        self.assertEqual(messages[0].sender_id, "9988")
        expected_date = (datetime.now().date()).toordinal() - 1
        parsed_date = datetime.strptime(messages[0].send_time, "%Y-%m-%d %H:%M:%S").date()
        self.assertEqual(parsed_date.toordinal(), expected_date)
        self.assertTrue(messages[0].send_time.endswith("09:30:00"))

    def test_crawl_result_contains_only_this_round_inserted_ids(self):
        database = FakeDatabase()
        crawler = WeiboChatCrawler(group_id="group", db=database)
        crawler._page = object()
        messages = [
            ParsedMessage("m-1", "u-1", "甲", "一", "2026-01-02 10:00:00"),
            ParsedMessage("m-2", "u-2", "乙", "二", "2026-01-02 10:01:00"),
        ]
        crawler._parse_messages = lambda: messages

        result = crawler.crawl_once(baseline=True, return_result=True)

        self.assertIsInstance(result, CrawlResult)
        self.assertEqual(result.inserted_ids, [101, 102])
        self.assertEqual(result.source_msg_ids, ["m-1", "m-2"])
        self.assertEqual(result.new_count, 2)
        self.assertEqual(result.parsed_count, 2)
        self.assertTrue(result.baseline)
        self.assertEqual(database.calls[0]["source_msg_id"], "m-1")

        second = crawler.crawl_once(return_result=True)
        self.assertEqual(second.inserted_ids, [])
        self.assertEqual(len(database.calls), 2)

    def test_exception_logs_do_not_include_private_exception_message(self):
        crawler = WeiboChatCrawler(
            group_name="secret-group", group_id="123456", db=FailingDatabase()
        )
        crawler._page = object()
        crawler._parse_messages = lambda: [
            ParsedMessage(
                "m-secret",
                "u-secret",
                "secret-sender",
                "secret-message",
                "2026-01-02 10:00:00",
            )
        ]

        with self.assertLogs(crawler_module.logger, level="ERROR") as captured:
            crawler.crawl_once()

        output = "\n".join(captured.output)
        self.assertIn("RuntimeError", output)
        for private_value in (
            "private.example",
            "secret-group",
            "123456",
            "secret-sender",
            "secret-message",
        ):
            self.assertNotIn(private_value, output)


if __name__ == "__main__":
    unittest.main()
