import json
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault(
    "WEIBO_MONITOR_HOME", os.path.join(tempfile.gettempdir(), "weibo-monitor-tests")
)

if "playwright" not in sys.modules and importlib.util.find_spec("playwright") is None:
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

import crawler.weibo_login as login


class FakeVisibleElement:
    def __init__(self, visible=True):
        self.visible = visible

    def is_visible(self):
        return self.visible


class FakePage:
    def __init__(self, url, visible_selectors=()):
        self.url = url
        self.visible_selectors = set(visible_selectors)

    def query_selector(self, selector):
        if selector in self.visible_selectors:
            return FakeVisibleElement()
        return None


class FailingLoginPage:
    def goto(self, *_args, **_kwargs):
        raise RuntimeError("simulated navigation failure")


class FakeLoginContext:
    def new_page(self):
        return FailingLoginPage()


class FakeLoginBrowser:
    def __init__(self):
        self.closed = False

    def new_context(self, **_kwargs):
        return FakeLoginContext()

    def close(self):
        self.closed = True


class FakeChromium:
    def __init__(self, browser):
        self.browser = browser

    def launch(self, **_kwargs):
        return self.browser


class FakePlaywrightContextManager:
    def __init__(self, browser):
        self.playwright = types.SimpleNamespace(chromium=FakeChromium(browser))

    def __enter__(self):
        return self.playwright

    def __exit__(self, *_args):
        return False


def valid_cookie(**overrides):
    cookie = {
        "name": "SUB",
        "value": "secret",
        "domain": ".weibo.com",
        "path": "/",
        "expires": 2_000_000_000,
        "httpOnly": True,
        "secure": True,
        "sameSite": "Lax",
    }
    cookie.update(overrides)
    return cookie


def fake_save_protected(path, value):
    payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
    Path(path).write_bytes(b"WCM1-test-" + payload)


def fake_load_protected(path):
    payload = Path(path).read_bytes()
    if not payload.startswith(b"WCM1-test-"):
        raise ValueError("not protected")
    return json.loads(payload[len(b"WCM1-test-"):].decode("utf-8"))


class CookieValidationTests(unittest.TestCase):
    def test_cookie_json_must_be_a_list(self):
        self.assertEqual(login.validate_cookie_data({"name": "SUB"}, now=100), [])

    def test_expired_and_malformed_items_are_removed(self):
        cookies = [
            valid_cookie(expires=99),
            valid_cookie(name="SESSION", expires=-1),
            valid_cookie(name="bad", secure="yes"),
        ]
        result = login.validate_cookie_data(cookies, now=100)
        self.assertEqual([cookie["name"] for cookie in result], ["SESSION"])

    def test_load_cookies_rejects_wrong_top_level_type(self):
        with tempfile.TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "cookies.json"
            cookie_file.write_text(json.dumps({"name": "SUB"}), encoding="utf-8")
            with patch.object(login, "COOKIE_FILE", str(cookie_file)):
                self.assertIsNone(login.load_cookies())

    def test_save_and_load_preserve_list_format(self):
        with tempfile.TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "cookies.bin"
            legacy_file = Path(directory) / "cookies.json"
            with patch.object(login, "COOKIE_FILE", str(cookie_file)), patch.object(
                login, "COOKIE_DIR", directory
            ), patch.object(login, "LEGACY_COOKIE_FILE", str(legacy_file)), patch.object(
                login, "save_protected_json", side_effect=fake_save_protected
            ), patch.object(login, "load_protected_json", side_effect=fake_load_protected):
                login.save_cookies([valid_cookie()])
                self.assertTrue(cookie_file.read_bytes().startswith(b"WCM1-test-"))
                self.assertEqual(login.load_cookies()[0]["name"], "SUB")

    def test_legacy_json_is_encrypted_then_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "weibo_cookies.bin"
            legacy_file = Path(directory) / "weibo_cookies.json"
            legacy_file.write_text(json.dumps([valid_cookie()]), encoding="utf-8")
            with patch.object(login, "COOKIE_FILE", str(cookie_file)), patch.object(
                login, "LEGACY_COOKIE_FILE", str(legacy_file)
            ), patch.object(login, "COOKIE_DIR", directory), patch.object(
                login, "save_protected_json", side_effect=fake_save_protected
            ):
                result = login.load_cookies()
            self.assertEqual(result[0]["name"], "SUB")
            self.assertTrue(cookie_file.exists())
            self.assertFalse(legacy_file.exists())

    def test_dpapi_unavailable_is_reported_instead_of_plaintext_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            cookie_file = Path(directory) / "weibo_cookies.bin"
            cookie_file.write_bytes(b"WCM1-protected")
            with patch.object(login, "COOKIE_FILE", str(cookie_file)), patch.object(
                login, "LEGACY_COOKIE_FILE", str(Path(directory) / "missing.json")
            ), patch.object(
                login, "load_protected_json", side_effect=RuntimeError("DPAPI unavailable")
            ):
                with self.assertRaisesRegex(RuntimeError, "DPAPI unavailable"):
                    login.load_cookies()


class LoginStateTests(unittest.TestCase):
    def test_login_redirect_urls_are_detected(self):
        self.assertTrue(login.is_login_redirect("https://weibo.com/login.php"))
        self.assertTrue(login.is_login_redirect("https://passport.weibo.com/wbsso/login"))
        self.assertTrue(login.is_login_redirect("https://login.sina.com.cn/sso/login.php"))
        self.assertFalse(login.is_login_redirect("https://api.weibo.com/chat/#/chat"))

    def test_page_requires_authenticated_dom_marker(self):
        chat_page = FakePage("https://api.weibo.com/chat/#/chat", {".sessionlist"})
        self.assertTrue(login.is_page_authenticated(chat_page))
        empty_page = FakePage("https://weibo.com/")
        self.assertFalse(login.is_page_authenticated(empty_page))
        login_prompt = FakePage(
            "https://weibo.com/", {".sessionlist", "input[type='password']"}
        )
        self.assertFalse(login.is_page_authenticated(login_prompt))

    def test_invalid_cached_session_triggers_new_login(self):
        cached = [valid_cookie()]
        fresh = [valid_cookie(name="fresh")]
        with patch.object(login, "load_cookies", return_value=cached), patch.object(
            login, "verify_cookies", return_value=False
        ) as verify, patch.object(login, "login_with_qrcode", return_value=fresh) as relogin:
            self.assertEqual(login.get_cookies(), fresh)
            verify.assert_called_once_with(cached)
            relogin.assert_called_once_with()

    def test_success_cleanup_only_removes_login_screenshots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            targets = [root / "qrcode_old.png", root / "login_page_old.png"]
            for target in targets:
                target.write_bytes(b"temporary")
            keep = root / "avatar.png"
            keep.write_bytes(b"keep")
            with patch.object(login, "COOKIE_DIR", directory):
                login._cleanup_login_screenshots()
            self.assertTrue(keep.exists())
            self.assertTrue(all(not target.exists() for target in targets))

    def test_failed_login_always_closes_browser_and_cleans_screenshots(self):
        browser = FakeLoginBrowser()
        context_manager = FakePlaywrightContextManager(browser)
        with patch.object(login, "sync_playwright", return_value=context_manager), patch.object(
            login, "_cleanup_login_screenshots"
        ) as cleanup:
            with self.assertRaisesRegex(RuntimeError, "simulated navigation failure"):
                login.login_with_qrcode()

        self.assertTrue(browser.closed)
        cleanup.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
