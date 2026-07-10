"""微博登录、Cookie 校验与持久化。"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Browser, Page, sync_playwright

from config import COOKIE_DIR
from utils.helpers import ensure_dir, random_delay, random_user_agent, timestamp_str
from utils.logger import setup_logger
from utils.secure_storage import load_protected_json, save_protected_json

logger = setup_logger()

COOKIE_FILE = os.path.join(COOKIE_DIR, "weibo_cookies.bin")
LEGACY_COOKIE_FILE = os.path.join(COOKIE_DIR, "weibo_cookies.json")
LOGIN_URL = "https://weibo.com/login.php"
VERIFY_URL = "https://weibo.com/"
LOGIN_TIMEOUT = 180  # 扫码等待超时（秒）

_LOGIN_SCREENSHOT_PREFIXES = ("qrcode_", "login_page_")
_LOGIN_HOSTS = {"passport.weibo.com", "login.sina.com.cn"}
_LOGIN_SELECTORS = (
    "input[type='password']",
    "input[name='username']",
    "[class*='LoginCard']",
    "[class*='login_box']",
)
_AUTHENTICATED_SELECTORS = (
    ".sessionlist",                 # 微博聊天页
    "ul.chat-content",              # 已打开的聊天
    "#webchat-textarea",            # 聊天输入框
    "[node-type='account']",        # 旧版微博顶部账号区
    ".gn_name",                     # 旧版微博顶部昵称
    "[class*='woo-avatar-main']",   # 新版微博头像
    "[class*='UserAvatar']",
    "a[href*='/u/']",
)


def is_login_redirect(page_or_url: Page | str) -> bool:
    """判断页面是否被导向微博/新浪的登录或认证页面。"""
    try:
        raw_url = page_or_url if isinstance(page_or_url, str) else page_or_url.url
    except Exception:
        return True

    try:
        parsed = urlparse(str(raw_url))
    except Exception:
        return True

    host = (parsed.hostname or "").lower()
    path = parsed.path.lower()
    query = parsed.query.lower()
    if host in _LOGIN_HOSTS or host.startswith("passport."):
        return True
    if host.endswith("weibo.com") and (
        path.startswith("/login")
        or path.startswith("/signin")
        or "login.php" in path
        or "login=" in query
    ):
        return True
    return False


def _is_visible(page: Page, selector: str) -> bool:
    """安全检查选择器是否有可见元素。"""
    try:
        element = page.query_selector(selector)
        return bool(element and element.is_visible())
    except Exception:
        return False


def is_page_authenticated(page: Page) -> bool:
    """结合 URL 与页面元素判断当前页面是否处于已登录状态。"""
    try:
        url = page.url
    except Exception:
        return False

    if is_login_redirect(url):
        return False
    host = (urlparse(url).hostname or "").lower()
    if not (host == "weibo.com" or host.endswith(".weibo.com")):
        return False
    if any(_is_visible(page, selector) for selector in _LOGIN_SELECTORS):
        return False
    return any(_is_visible(page, selector) for selector in _AUTHENTICATED_SELECTORS)


def _is_logged_in(page: Page) -> bool:
    """向后兼容的登录态检查别名。"""
    return is_page_authenticated(page)


def _click_qrcode_tab(page: Page) -> bool:
    """尝试切换到微博二维码登录标签。"""
    qrcode_selectors = [
        "a[href*='qrcode']",
        "[node-type='qrcode']",
        "[class*='qrcode']",
        "[class*='QR']",
        "a:has-text('二维码')",
        "span:has-text('二维码')",
        "a:has-text('扫码')",
        "a.WB_tab_a:last-child",
    ]
    for selector in qrcode_selectors:
        try:
            element = page.query_selector(selector)
            if element and element.is_visible():
                element.click()
                logger.info("已切换到二维码登录")
                random_delay(1, 2)
                return True
        except Exception:
            continue
    logger.info("未找到二维码切换按钮，可能已默认显示二维码")
    return False


def _cleanup_login_screenshots() -> None:
    """删除二维码和登录页临时截图，避免长期留存登录信息。"""
    directory = Path(COOKIE_DIR)
    if not directory.exists():
        return
    for path in directory.iterdir():
        if not path.is_file() or path.suffix.lower() != ".png":
            continue
        if not path.name.startswith(_LOGIN_SCREENSHOT_PREFIXES):
            continue
        try:
            path.unlink()
        except OSError as exc:
            logger.warning("无法清理登录临时截图（%s）", type(exc).__name__)


def _wait_for_qrcode(page: Page) -> bool:
    """等待二维码并保存一张临时截图供用户扫描。"""
    qrcode_img_selectors = [
        "img[node-type='qrcode']",
        "img[class*='qrcode']",
        "img[class*='QR']",
        ".qrcode img",
        "canvas[node-type='qrcode']",
        "img[src*='qrcode']",
        "img[src*='QR']",
    ]

    ensure_dir(COOKIE_DIR)
    _cleanup_login_screenshots()
    for selector in qrcode_img_selectors:
        try:
            element = page.wait_for_selector(selector, timeout=5000)
            if element and element.is_visible():
                screenshot_path = os.path.join(COOKIE_DIR, f"qrcode_{timestamp_str()}.png")
                element.screenshot(path=screenshot_path)
                logger.info("二维码截图已临时保存")
                return True
        except Exception:
            continue

    logger.warning("未找到二维码元素，保存页面截图作为备选")
    try:
        screenshot_path = os.path.join(COOKIE_DIR, f"login_page_{timestamp_str()}.png")
        page.screenshot(path=screenshot_path)
        logger.info("登录页截图已临时保存")
    except Exception:
        pass
    return False


def _normalise_cookie(cookie: Any, now: float) -> dict[str, Any] | None:
    """校验并规范化一条 Playwright Cookie；失效项返回 ``None``。"""
    if not isinstance(cookie, dict):
        return None
    name = cookie.get("name")
    value = cookie.get("value")
    if not isinstance(name, str) or not name or not isinstance(value, str):
        return None

    result: dict[str, Any] = {"name": name, "value": value}
    url = cookie.get("url")
    domain = cookie.get("domain")
    path = cookie.get("path", "/")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        result["url"] = url
    elif isinstance(domain, str) and domain and isinstance(path, str) and path.startswith("/"):
        result["domain"] = domain
        result["path"] = path
    else:
        return None

    expires = cookie.get("expires")
    if expires is not None:
        if isinstance(expires, bool) or not isinstance(expires, (int, float)):
            return None
        # Playwright 用 -1 表示会话 Cookie；正数是 Unix 时间戳。
        if expires > 0 and expires <= now:
            return None
        result["expires"] = float(expires)

    for key in ("httpOnly", "secure"):
        value = cookie.get(key)
        if value is not None:
            if not isinstance(value, bool):
                return None
            result[key] = value

    same_site = cookie.get("sameSite")
    if same_site is not None:
        if same_site not in {"Strict", "Lax", "None"}:
            return None
        result["sameSite"] = same_site
    return result


def validate_cookie_data(cookies: Any, *, now: float | None = None) -> list[dict]:
    """返回格式正确且尚未过期的 Cookie；错误的顶层类型直接判无效。"""
    if not isinstance(cookies, list):
        return []
    current_time = time.time() if now is None else now
    valid = []
    for cookie in cookies:
        normalised = _normalise_cookie(cookie, current_time)
        if normalised is not None:
            valid.append(normalised)
    return valid


def load_cookies() -> list[dict] | None:
    """加载 DPAPI Cookie；首次读取时自动迁移并删除旧明文 JSON。"""
    raw_cookies: Any
    loaded_from_legacy = False
    if os.path.exists(COOKIE_FILE):
        try:
            raw_cookies = load_protected_json(COOKIE_FILE)
        except (json.JSONDecodeError, OSError, ValueError) as exc:
            logger.warning("加密 Cookie 文件损坏、无法解密或读取失败（%s）", type(exc).__name__)
            if not os.path.exists(LEGACY_COOKIE_FILE):
                return None
            try:
                with open(LEGACY_COOKIE_FILE, "r", encoding="utf-8") as file:
                    raw_cookies = json.load(file)
                loaded_from_legacy = True
            except (json.JSONDecodeError, OSError) as legacy_exc:
                logger.warning("旧 Cookie 文件也无法读取（%s）", type(legacy_exc).__name__)
                return None
    elif os.path.exists(LEGACY_COOKIE_FILE):
        try:
            with open(LEGACY_COOKIE_FILE, "r", encoding="utf-8") as file:
                raw_cookies = json.load(file)
            loaded_from_legacy = True
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("旧 Cookie 文件损坏或读取失败（%s）", type(exc).__name__)
            return None
    else:
        return None

    cookies = validate_cookie_data(raw_cookies)
    if not cookies and not loaded_from_legacy and os.path.exists(LEGACY_COOKIE_FILE):
        try:
            with open(LEGACY_COOKIE_FILE, "r", encoding="utf-8") as file:
                raw_cookies = json.load(file)
            cookies = validate_cookie_data(raw_cookies)
            loaded_from_legacy = bool(cookies)
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("旧 Cookie 文件也无法读取（%s）", type(exc).__name__)
    if not cookies:
        logger.warning("Cookie 文件格式错误或所有 Cookie 均已过期")
        return None

    if loaded_from_legacy:
        # save_cookies 的保护失败必须向上传递，绝不保留或回退到新明文文件。
        save_cookies(cookies)
    if os.path.exists(LEGACY_COOKIE_FILE):
        try:
            os.remove(LEGACY_COOKIE_FILE)
        except OSError as exc:
            logger.warning("Cookie 已加密，但无法删除旧明文文件（%s）", type(exc).__name__)
        else:
            logger.info("旧明文 Cookie 已迁移到 DPAPI 加密存储并删除")

    if isinstance(raw_cookies, list) and len(cookies) != len(raw_cookies):
        logger.warning("已忽略 %d 条损坏或过期的 Cookie", len(raw_cookies) - len(cookies))
    logger.info("已加载 %d 条本地 Cookie", len(cookies))
    return cookies


def save_cookies(cookies: list[dict]) -> None:
    """使用 Windows DPAPI 保存 Cookie，不允许明文回退。"""
    normalised = validate_cookie_data(cookies)
    if not normalised:
        raise ValueError("没有可保存的有效 Cookie")
    ensure_dir(COOKIE_DIR)
    save_protected_json(COOKIE_FILE, normalised)
    logger.info("Cookie 已使用 Windows DPAPI 加密保存")


def verify_cookies(cookies: list[dict]) -> bool:
    """在独立无头页面中验证 Cookie 是否仍能进入已登录页面。"""
    valid_cookies = validate_cookie_data(cookies)
    if not valid_cookies:
        return False
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, channel="chromium")
            try:
                context = browser.new_context(
                    user_agent=random_user_agent(),
                    viewport={"width": 1280, "height": 800},
                )
                context.add_cookies(valid_cookies)
                page = context.new_page()
                page.goto(VERIFY_URL, wait_until="domcontentloaded", timeout=30000)
                try:
                    page.wait_for_timeout(1500)
                except Exception:
                    pass
                return is_page_authenticated(page)
            finally:
                browser.close()
    except Exception as exc:
        logger.warning("验证本地 Cookie 失败（%s）", type(exc).__name__)
        return False


def login_with_qrcode() -> list[dict]:
    """打开微博登录页，等待用户扫码，并持久化新 Cookie。"""
    logger.info("准备扫码登录微博...")
    with sync_playwright() as playwright:
        browser: Browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(
            user_agent=random_user_agent(),
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        try:
            logger.info("正在打开微博登录页")
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
            random_delay(2, 3)
            _click_qrcode_tab(page)
            random_delay(1, 2)
            _wait_for_qrcode(page)
            logger.info(">>> 请打开微博手机 App 扫描浏览器中的二维码 <<<")

            start = time.time()
            while time.time() - start < LOGIN_TIMEOUT:
                if is_page_authenticated(page):
                    logger.info(">>> 登录成功！<<<")
                    break
                time.sleep(2)
            else:
                raise TimeoutError(
                    f"扫码登录超时（{LOGIN_TIMEOUT}秒），请确认已用微博 App 扫码，然后重试"
                )

            random_delay(2, 3)
            cookies = validate_cookie_data(context.cookies())
            if not cookies:
                raise RuntimeError("登录页面未返回有效 Cookie")
            save_cookies(cookies)
            logger.info("共保存 %d 条 Cookie", len(cookies))
            return cookies
        finally:
            try:
                browser.close()
            finally:
                _cleanup_login_screenshots()


def get_cookies(*, verify: bool = True) -> list[dict]:
    """获取有效 Cookie；缓存失效或页面验证失败时重新扫码登录。"""
    cookies = load_cookies()
    if cookies and (not verify or verify_cookies(cookies)):
        logger.info("使用已通过验证的本地 Cookie")
        return cookies
    if cookies:
        logger.warning("本地 Cookie 已无法通过页面登录态验证")
    logger.info("未找到有效 Cookie，开始扫码登录")
    return login_with_qrcode()
