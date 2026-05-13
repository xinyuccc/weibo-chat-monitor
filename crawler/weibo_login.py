"""
微博登录模块，使用 Playwright 实现扫码登录和 Cookie 持久化。
"""
import json
import os
import time
from playwright.sync_api import sync_playwright, Page, Browser

from config import COOKIE_DIR
from utils.helpers import ensure_dir, random_delay, random_user_agent, timestamp_str
from utils.logger import setup_logger

logger = setup_logger()

COOKIE_FILE = os.path.join(COOKIE_DIR, "weibo_cookies.json")
LOGIN_URL = "https://weibo.com/login.php"
LOGIN_TIMEOUT = 180  # 扫码等待超时（秒）


def _is_logged_in(page: Page) -> bool:
    """检查当前页面是否已登录（URL 不再包含 login）。"""
    try:
        return "/login" not in page.url and "weibo.com" in page.url
    except Exception:
        return False


def _click_qrcode_tab(page: Page) -> bool:
    """
    尝试点击微博登录页的「二维码登录」标签。
    微博登录页默认可能是密码登录，需要切换到二维码。
    """
    qrcode_selectors = [
        "a[href*='qrcode']",
        "[node-type='qrcode']",
        "[class*='qrcode']",
        "[class*='QR']",
        "a:has-text('二维码')",
        "span:has-text('二维码')",
        "a:has-text('扫码')",
        "a.WB_tab_a:last-child",  # 微博登录页第二个 tab 通常是扫码
    ]
    for selector in qrcode_selectors:
        try:
            el = page.query_selector(selector)
            if el and el.is_visible():
                el.click()
                logger.info("已切换到二维码登录")
                random_delay(1, 2)
                return True
        except Exception:
            continue
    # 可能已经在二维码页面，不算失败
    logger.info("未找到二维码切换按钮，可能已默认显示二维码")
    return False


def _wait_for_qrcode(page: Page) -> bool:
    """
    等待二维码图片加载出来，截图保存供用户扫描。

    Returns:
        是否成功加载二维码
    """
    qrcode_img_selectors = [
        "img[node-type='qrcode']",
        "img[class*='qrcode']",
        "img[class*='QR']",
        ".qrcode img",
        "canvas[node-type='qrcode']",
        "img[src*='qrcode']",
        "img[src*='QR']",
    ]

    for selector in qrcode_img_selectors:
        try:
            el = page.wait_for_selector(selector, timeout=5000)
            if el and el.is_visible():
                logger.info("二维码已加载")
                # 保存二维码截图供用户在终端环境下查看
                ensure_dir(COOKIE_DIR)
                screenshot_path = os.path.join(COOKIE_DIR, f"qrcode_{timestamp_str()}.png")
                el.screenshot(path=screenshot_path)
                logger.info("二维码截图已保存到: %s", screenshot_path)
                return True
        except Exception:
            continue

    # 如果找不到二维码元素，尝试对整个页面截图
    logger.warning("未找到二维码元素，保存页面截图作为备选")
    try:
        ensure_dir(COOKIE_DIR)
        screenshot_path = os.path.join(COOKIE_DIR, f"login_page_{timestamp_str()}.png")
        page.screenshot(path=screenshot_path)
        logger.info("登录页截图已保存到: %s", screenshot_path)
    except Exception:
        pass

    return False


def load_cookies() -> dict | None:
    """从本地文件加载已保存的 Cookie，文件不存在返回 None。"""
    if not os.path.exists(COOKIE_FILE):
        return None
    try:
        with open(COOKIE_FILE, "r", encoding="utf-8") as f:
            cookies = json.load(f)
        logger.info("已加载本地 Cookie 文件")
        return cookies
    except (json.JSONDecodeError, IOError) as e:
        logger.warning("Cookie 文件损坏或读取失败: %s", e)
        return None


def save_cookies(cookies: list[dict]) -> None:
    """保存 Cookie 到本地文件。"""
    ensure_dir(COOKIE_DIR)
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        json.dump(cookies, f, ensure_ascii=False, indent=2)
    logger.info("Cookie 已保存到: %s", COOKIE_FILE)


def login_with_qrcode() -> list[dict]:
    """
    打开微博登录页，等待用户扫码登录，返回 Cookie 列表。

    流程：
    1. 打开微博登录页（https://weibo.com/login.php）
    2. 自动点击切换到二维码登录（如果需要）
    3. 保存二维码截图供用户扫描
    4. 轮询检测登录状态，超时抛出异常
    5. 登录成功后保存 Cookie

    Returns:
        登录成功后的 Cookie 列表

    Raises:
        TimeoutError: 扫码等待超时
    """
    logger.info("=" * 50)
    logger.info("准备扫码登录微博...")
    logger.info("=" * 50)

    with sync_playwright() as p:
        browser: Browser = p.chromium.launch(headless=False)
        context = browser.new_context(
            user_agent=random_user_agent(),
            viewport={"width": 1280, "height": 800},
        )
        page = context.new_page()

        try:
            # 1. 打开登录页
            logger.info("正在打开微博登录页: %s", LOGIN_URL)
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
            random_delay(2, 3)  # 等待页面 JS 完全加载

            # 2. 尝试切换到二维码登录
            _click_qrcode_tab(page)
            random_delay(1, 2)

            # 3. 保存二维码截图
            _wait_for_qrcode(page)
            logger.info(">>> 请打开微博手机 App 扫描浏览器中的二维码 <<<")

            # 4. 等待登录成功
            logger.info("等待扫码...（超时时间: %d 秒）", LOGIN_TIMEOUT)
            start = time.time()
            while time.time() - start < LOGIN_TIMEOUT:
                if _is_logged_in(page):
                    logger.info(">>> 登录成功！<<<")
                    break
                time.sleep(2)
            else:
                raise TimeoutError(
                    f"扫码登录超时（{LOGIN_TIMEOUT}秒），请确认已用微博 App 扫码，然后重试"
                )

            # 5. 等待 Cookie 完全写入后保存
            random_delay(2, 3)
            cookies = context.cookies()
            save_cookies(cookies)
            logger.info("共保存 %d 条 Cookie", len(cookies))
            return cookies

        finally:
            browser.close()


def get_cookies() -> list[dict]:
    """
    获取登录 Cookie，优先使用本地缓存，失效则重新登录。

    Returns:
        有效的 Cookie 列表
    """
    cookies = load_cookies()
    if cookies:
        logger.info("使用本地缓存的 Cookie")
        return cookies

    logger.info("未找到有效 Cookie，开始扫码登录")
    return login_with_qrcode()
