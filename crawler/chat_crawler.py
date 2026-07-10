"""
微博群聊消息抓取模块，基于 Playwright 实时监控群聊新消息。
"""
import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Optional
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright, Page, Browser, BrowserContext

from config import WEIBO_GROUP_ID, WEIBO_GROUP_NAME, get_weibo_chat_url
from crawler.weibo_login import get_cookies, is_login_redirect, is_page_authenticated
from database.db_manager import DatabaseManager
from utils.helpers import random_delay, random_user_agent
from utils.logger import setup_logger

logger = setup_logger()

# 微博聊天页面的 DOM 选择器（基于实际页面结构）
SIDEBAR_SESSION = ".sessionlist"
CHAT_MSG_ITEM = ".message-item"           # 每条消息
CHAT_MSG_SENDER = "span.name"             # 发送人名称
CHAT_MSG_TEXT = "p.puretext"              # 纯文本消息内容
CHAT_MSG_CARD_TEXT = "p.W_txt3"           # 分享卡片的消息内容
CHAT_MSG_TIME_MARKER = "p.time.tc.font12" # 时间标记（在消息之间）
CHAT_CONTENT_AREA = "ul.chat-content"     # 聊天内容列表
CHAT_MSG_AVATAR = "img.avator"            # 头像图片
CHAT_SCROLL_AREA = ".__vuescroll"         # 滚动区域

_SELECTED_SESSION_SELECTORS = (
    f"{SIDEBAR_SESSION}.active",
    f"{SIDEBAR_SESSION}.current",
    f"{SIDEBAR_SESSION}.cur",
    f"{SIDEBAR_SESSION}.selected",
    f"{SIDEBAR_SESSION}[aria-selected='true']",
    f"{SIDEBAR_SESSION}[data-active='true']",
)
_CURRENT_CHAT_NAME_SELECTORS = (
    ".chat-title .username",
    ".chat-title",
    ".chat-header .username",
    ".chat-header [class*='title']",
    ".chatbox > .username",
)


@dataclass
class ParsedMessage:
    """解析后的消息数据结构。"""
    msg_id: str
    sender_id: str
    sender_name: str
    content: str
    send_time: str
    avatar_url: str = ""


@dataclass
class CrawlResult:
    """一轮抓取的精确结果，可直接限定自动回复的消息范围。"""

    inserted_ids: list[int] = field(default_factory=list)
    source_msg_ids: list[str] = field(default_factory=list)
    parsed_count: int = 0
    baseline: bool = False

    @property
    def new_count(self) -> int:
        return len(self.inserted_ids)


_MESSAGE_ID_ATTRIBUTES = (
    "data-msg-id",
    "data-msgid",
    "data-message-id",
    "data-messageid",
    "data-mid",
    "msg_id",
    "msgid",
    "message-id",
    "mid",
    "value",
)
_GENERIC_ID_ATTRIBUTES = ("data-id", "id")
_SENDER_ID_ATTRIBUTES = (
    "data-sender-id",
    "data-user-id",
    "data-uid",
    "sender-id",
    "usercard",
    "uid",
    "href",
    "src",
)
_TIME_ATTRIBUTES = (
    "data-time",
    "data-created-at",
    "data-timestamp",
    "timestamp",
    "datetime",
    "title",
)


def _normalise_dom_identifier(value: object, *, prefixes: tuple[str, ...] = ()) -> str:
    """从 DOM 属性、URL 或 ``key=value`` 文本中提取稳定标识。"""
    if value is None:
        return ""
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "undefined", "0"}:
        return ""

    # usercard="id=123"、href="/u/123" 以及带查询参数的链接。
    match = re.search(r"(?:^|[?&#;,\s])(?:uid|id|mid|msgid|message_id)=([\w:-]+)", text, re.I)
    if match:
        return match.group(1)
    try:
        parsed = urlparse(text)
        query = parse_qs(parsed.query)
        for key in ("uid", "id", "mid", "msgid", "message_id"):
            if query.get(key):
                return query[key][0]
        path_match = re.search(r"/(?:u|profile)/(\d+)(?:/|$)", parsed.path, re.I)
        if path_match:
            return path_match.group(1)
    except Exception:
        pass

    for prefix in prefixes:
        match = re.fullmatch(rf"{re.escape(prefix)}[-_:]([\w:-]+)", text, re.I)
        if match:
            return match.group(1)
    if re.fullmatch(r"[\w:-]+", text):
        return text
    # 隐藏元素有时会显示为 “msgid: 123456”。
    match = re.search(r"(?:msg(?:id)?|mid|uid|id)\s*[:：]\s*([\w:-]+)", text, re.I)
    return match.group(1) if match else ""


def _safe_attribute(element: object, name: str) -> str:
    if element is None:
        return ""
    try:
        return element.get_attribute(name) or ""
    except Exception:
        return ""


def _extract_identifier(
    elements: tuple[object, ...],
    attributes: tuple[str, ...],
    *,
    prefixes: tuple[str, ...] = (),
) -> str:
    for attribute in attributes:
        for element in elements:
            identifier = _normalise_dom_identifier(
                _safe_attribute(element, attribute), prefixes=prefixes
            )
            if identifier:
                return identifier
    return ""


def stable_sender_id(sender_name: str) -> str:
    """在 DOM 缺少 uid 时生成跨进程稳定的 SHA-256 标识。"""
    return hashlib.sha256(sender_name.strip().encode("utf-8")).hexdigest()[:20]


def normalise_group_name(value: object) -> str:
    """生成用于群名安全比较的规范形式，不做子串或模糊匹配。"""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = text.translate({ord(char): None for char in "\u200b\u200c\u200d\ufeff"})
    return re.sub(r"\s+", " ", text).strip()


def _safe_locator_text(locator: object) -> str:
    """Read locator text without exposing DOM or exception details."""
    try:
        return normalise_group_name(locator.inner_text())
    except Exception:
        return ""


def verify_selected_group(page: object, selected_session: object, group_name: str) -> bool:
    """Require positive post-click evidence that the intended chat is selected."""
    target_name = normalise_group_name(group_name)
    if not target_name:
        logger.error("当前会话验证失败")
        return False

    selected_names: list[str] = []
    try:
        aria_selected = (selected_session.get_attribute("aria-selected") or "").lower()
        data_active = (selected_session.get_attribute("data-active") or "").lower()
        classes = set((selected_session.get_attribute("class") or "").lower().split())
        if (
            aria_selected == "true"
            or data_active == "true"
            or classes.intersection({"active", "current", "cur", "selected"})
        ):
            name_locator = selected_session.locator(".username")
            if name_locator.count() > 0:
                selected_names.append(_safe_locator_text(name_locator))
    except Exception:
        pass

    for selector in _SELECTED_SESSION_SELECTORS:
        try:
            for active_session in page.locator(selector).all():
                name_locator = active_session.locator(".username")
                if name_locator.count() > 0:
                    selected_names.append(_safe_locator_text(name_locator))
        except Exception:
            continue

    selected_names = [name for name in selected_names if name]
    if selected_names:
        if any(name != target_name for name in selected_names):
            logger.error("当前会话验证失败")
            return False
        logger.info("当前会话已验证")
        return True

    for selector in _CURRENT_CHAT_NAME_SELECTORS:
        title_names: list[str] = []
        try:
            for title in page.locator(selector).all():
                name = _safe_locator_text(title)
                if name:
                    title_names.append(name)
        except Exception:
            continue
        if title_names:
            if any(name != target_name for name in title_names):
                logger.error("当前会话验证失败")
                return False
            logger.info("当前会话已验证")
            return True

    logger.error("页面未提供可验证的当前会话标记；已拒绝继续")
    return False


def parse_weibo_time_marker(
    value: object,
    *,
    now: datetime | None = None,
    base_date: date | None = None,
) -> str | None:
    """把微博常见时间标记转换为 ``YYYY-MM-DD HH:MM:SS``。"""
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value).strip())
    if not text:
        return None
    current = now or datetime.now()

    # DOM 属性可能直接提供秒或毫秒 Unix 时间戳。
    if re.fullmatch(r"\d{10,13}", text):
        timestamp = int(text)
        if len(text) == 13:
            timestamp /= 1000
        try:
            return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, OverflowError, ValueError):
            return None

    text = text.replace("/", "-").replace("年", "-").replace("月", "-").replace("日", " ")
    text = re.sub(r"\s+", " ", text).strip()
    time_match = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)", text)
    hour = int(time_match.group(1)) if time_match else 0
    minute = int(time_match.group(2)) if time_match else 0
    second = int(time_match.group(3) or 0) if time_match else 0
    if hour > 23 or minute > 59 or second > 59:
        return None

    marker_date: date | None = None
    if "前天" in text:
        marker_date = (current - timedelta(days=2)).date()
    elif "昨天" in text:
        marker_date = (current - timedelta(days=1)).date()
    elif "今天" in text:
        marker_date = current.date()
    elif weekday_match := re.search(r"(?:星期|周)([一二三四五六日天])", text):
        weekday = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5,
                   "日": 6, "天": 6}[weekday_match.group(1)]
        current_monday = current.date() - timedelta(days=current.weekday())
        if "上周" in text or "上星期" in text:
            marker_date = current_monday - timedelta(days=7) + timedelta(days=weekday)
        elif "本周" in text or "本星期" in text:
            marker_date = current_monday + timedelta(days=weekday)
        else:
            marker_date = (current - timedelta(days=(current.weekday() - weekday) % 7)).date()
    else:
        full_date = re.search(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)", text)
        short_date = re.search(r"(?<![\d-])(\d{1,2})-(\d{1,2})(?!\d)", text)
        try:
            if full_date:
                marker_date = date(
                    int(full_date.group(1)), int(full_date.group(2)), int(full_date.group(3))
                )
            elif short_date:
                marker_date = date(current.year, int(short_date.group(1)), int(short_date.group(2)))
                # 一月查看十二月消息时，短日期属于上一年而非未来。
                if marker_date > current.date() + timedelta(days=1):
                    marker_date = marker_date.replace(year=current.year - 1)
        except ValueError:
            return None

    if marker_date is None:
        if time_match:
            marker_date = base_date or current.date()
        else:
            return None
    return datetime.combine(marker_date, datetime.min.time()).replace(
        hour=hour, minute=minute, second=second
    ).strftime("%Y-%m-%d %H:%M:%S")


class WeiboChatCrawler:
    """
    微博群聊消息抓取器。

    流程：
    1. 加载 Cookie，启动无头浏览器
    2. 导航到微博聊天页面
    3. 在侧边栏找到目标群聊名称并点击进入
    4. 滚动加载历史消息
    5. 持续解析 .message-item 元素并写入数据库
    """

    def __init__(self, group_name: str = WEIBO_GROUP_NAME,
                 group_id: str = WEIBO_GROUP_ID,
                 db: Optional[DatabaseManager] = None):
        self.group_name = group_name
        self.group_id = group_id
        self.db = db or DatabaseManager()
        self._playwright = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._known_ids: set[str] = set()
        self._running = False
        self._last_msg_count = 0
        self.last_crawl_result = CrawlResult()

    # ------------------------------------------------------------------
    # 浏览器生命周期
    # ------------------------------------------------------------------

    def _launch_browser(self) -> None:
        """启动浏览器并创建已登录的上下文。"""
        logger.info("启动浏览器...")
        # 先独立验证 Cookie，避免在已启动的 Sync Playwright 中再次嵌套启动。
        # cmd_run 在启动时已做一次完整验证；本轮页面导航还会再次检查登录态。
        # 这里仅加载已校验且未过期的本地 Cookie，避免每个调度周期额外启动浏览器。
        cookies = get_cookies(verify=False)
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=True,
            channel="chromium",
            args=["--disable-blink-features=AutomationControlled"],
        )
        self._context = self._browser.new_context(
            user_agent=random_user_agent(),
            viewport={"width": 1280, "height": 800},
        )
        self._context.add_cookies(cookies)
        self._page = self._context.new_page()
        # 隐藏自动化特征
        self._page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
        """)
        logger.info("浏览器启动完成")

    def _close_browser(self) -> None:
        """关闭浏览器并清理资源。"""
        if self._browser:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None
            self._context = None
            self._page = None
        if self._playwright:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
            logger.info("浏览器已关闭")

    # ------------------------------------------------------------------
    # 页面导航
    # ------------------------------------------------------------------

    def _navigate_to_chat(self) -> bool:
        """导航到微博聊天列表页。"""
        try:
            url = get_weibo_chat_url(self.group_id)
            self._page.goto(url, wait_until="domcontentloaded", timeout=30000)
            random_delay(2, 3)
            if is_login_redirect(self._page) or not is_page_authenticated(self._page):
                logger.error("微博登录态已失效，聊天页被导向登录页面或未出现账号元素")
                return False
            logger.info("已进入聊天页面")
            return True
        except Exception as exc:
            logger.error("进入聊天页面失败（%s）", type(exc).__name__)
            return False

    def _verify_selected_group(self, selected_session: object, target_name: str) -> bool:
        """Require positive evidence that clicking selected the intended chat."""
        return verify_selected_group(self._page, selected_session, target_name)

    def _click_group_in_sidebar(self) -> bool:
        """
        在侧边栏中找到目标群聊并点击进入。

        Returns:
            是否成功点击进入群聊
        """
        try:
            target_name = normalise_group_name(self.group_name)
            if not target_name:
                logger.error("目标群聊名称为空，拒绝选择会话")
                return False

            # 等待侧边栏加载
            self._page.wait_for_selector(SIDEBAR_SESSION, timeout=10000)
            random_delay(1, 2)

            sessions = self._page.locator(SIDEBAR_SESSION).all()
            matches: list[object] = []
            for s in sessions:
                try:
                    name_el = s.locator(".username")
                    if name_el.count() == 0:
                        continue
                    name = normalise_group_name(name_el.inner_text())
                    if name == target_name:
                        matches.append(s)
                except Exception:
                    continue

            if not matches:
                logger.error("未找到与目标名称唯一精确匹配的群聊")
                return False
            if len(matches) != 1:
                logger.error("存在多个同名群聊，拒绝自动选择")
                return False

            selected_session = matches[0]
            selected_session.click()
            random_delay(2, 3)
            return self._verify_selected_group(selected_session, target_name)
        except Exception as exc:
            logger.error("点击群聊失败（%s）", type(exc).__name__)
            return False

    def _wait_for_chat_content(self) -> bool:
        """等待聊天内容区域加载。"""
        try:
            if is_login_redirect(self._page):
                logger.warning("登录态失效，无法等待聊天内容")
                return False
            self._page.wait_for_selector(CHAT_CONTENT_AREA, timeout=15000)
            if not is_page_authenticated(self._page):
                logger.warning("聊天页面未通过登录态检查")
                return False
            logger.info("聊天内容区域已加载")
            return True
        except Exception:
            logger.warning("等待聊天内容区域超时")
            return False

    def _scroll_to_load_history(self, max_scrolls: int = 20) -> None:
        """
        向上滚动加载更多历史消息。

        Args:
            max_scrolls: 最大滚动次数，避免无限加载
        """
        try:
            scroll_el = self._page.query_selector(CHAT_SCROLL_AREA)
            if not scroll_el:
                return

            prev_msg_count = 0
            for i in range(max_scrolls):
                scroll_el.evaluate("""
                    el => {
                        const panel = el.querySelector('.__panel');
                        if (panel) panel.scrollTop = 0;
                    }
                """)
                random_delay(1.0, 2.0)

                # 检查是否有新消息加载
                current = len(self._page.locator(CHAT_MSG_ITEM).all())
                if current == prev_msg_count and i > 2:
                    logger.info("历史消息加载完成（共 %d 条可见）", current)
                    break
                prev_msg_count = current

            logger.info("历史消息加载完毕，共可见 %d 条", prev_msg_count)
        except Exception as exc:
            logger.warning("滚动加载历史消息时出错（%s）", type(exc).__name__)

    # ------------------------------------------------------------------
    # 消息解析
    # ------------------------------------------------------------------

    def _parse_messages(self) -> list[ParsedMessage]:
        """
        解析当前页面中的所有可见消息。

        Weibo 聊天页面结构:
          ul.chat-content > li
            ├── .hidden (消息 ID)
            ├── p.time (时间标记，多条消息共享)
            └── .message-item (other | me)
                 ├── img.avator (头像)
                 ├── span.name (发送人)
                 └── .message-container > .bubble_cont
                      ├── p.puretext (普通文本)
                      └── .card2 p.W_txt3 (分享卡片文本)

        Returns:
            解析后的消息列表（按 DOM 顺序）
        """
        messages = []
        current_time = ""
        current_date: date | None = None
        parse_now = datetime.now()

        try:
            # 使用 query_selector_all 获取 ElementHandle（有 query_selector 方法）
            li_elements = self._page.query_selector_all(f"{CHAT_CONTENT_AREA} > li")
            for li in li_elements:
                try:
                    # 检查时间标记；同一个 li 偶尔也可能包含消息，不能直接跳过。
                    time_el = li.query_selector("p.time")
                    if time_el:
                        time_text = time_el.inner_text().strip()
                        parsed_time = parse_weibo_time_marker(
                            time_text, now=parse_now, base_date=current_date
                        )
                        if parsed_time:
                            current_time = parsed_time
                            current_date = datetime.strptime(parsed_time, "%Y-%m-%d %H:%M:%S").date()

                    # 获取消息项
                    msg_item = li.query_selector(CHAT_MSG_ITEM)
                    if not msg_item:
                        continue

                    # 优先读取结构化 DOM 属性，再兼容隐藏文本中的微博消息 ID。
                    hidden_div = li.query_selector(".hidden")
                    msg_id = _extract_identifier(
                        (li, msg_item, hidden_div),
                        _MESSAGE_ID_ATTRIBUTES,
                        prefixes=("msg", "message", "mid"),
                    )
                    if not msg_id and hidden_div:
                        try:
                            msg_id = _normalise_dom_identifier(
                                hidden_div.inner_text(), prefixes=("msg", "message", "mid")
                            )
                        except Exception:
                            pass
                    if not msg_id:
                        msg_id = _extract_identifier(
                            (li, msg_item, hidden_div),
                            _GENERIC_ID_ATTRIBUTES,
                            prefixes=("msg", "message", "mid"),
                        )

                    # 发送人名称
                    sender_name = ""
                    name_el = msg_item.query_selector(CHAT_MSG_SENDER)
                    if name_el:
                        sender_name = name_el.inner_text().strip()

                    # 消息内容 — 优先纯文本，其次卡片文本
                    content = ""
                    text_el = msg_item.query_selector(CHAT_MSG_TEXT)
                    if text_el:
                        content = text_el.inner_text().strip()
                    if not content:
                        card_el = msg_item.query_selector(CHAT_MSG_CARD_TEXT)
                        if card_el:
                            content = card_el.inner_text().strip()
                    if not content:
                        # 尝试其他文本元素（分享卡片、气泡等）
                        for sub_sel in ["p.one-title", "[class*='card'] p", "[class*='bubble_cont']"]:
                            alt_el = msg_item.query_selector(sub_sel)
                            if alt_el:
                                content = alt_el.inner_text().strip()
                                if content:
                                    break

                    if not content:
                        continue

                    # 头像
                    avatar_url = ""
                    img_el = msg_item.query_selector(CHAT_MSG_AVATAR)
                    if img_el:
                        avatar_url = img_el.get_attribute("src") or ""

                    if not sender_name:
                        sender_name = "未知用户"

                    # 消息自身的时间属性比共享时间标记更精确。
                    message_time = ""
                    for element in (li, msg_item):
                        for attribute in _TIME_ATTRIBUTES:
                            candidate = parse_weibo_time_marker(
                                _safe_attribute(element, attribute),
                                now=parse_now,
                                base_date=current_date,
                            )
                            if candidate:
                                message_time = candidate
                                break
                        if message_time:
                            break
                    if not message_time:
                        message_time = current_time
                    if not message_time:
                        # 页面完全不提供时间时只能记录抓取时刻，并明确到秒。
                        message_time = parse_now.strftime("%Y-%m-%d %H:%M:%S")

                    sender_id = _extract_identifier(
                        (name_el, msg_item, li, img_el), _SENDER_ID_ATTRIBUTES
                    ) or stable_sender_id(sender_name)

                    messages.append(ParsedMessage(
                        msg_id=msg_id,
                        sender_id=sender_id,
                        sender_name=sender_name,
                        content=content,
                        send_time=message_time,
                        avatar_url=avatar_url,
                    ))
                except Exception as exc:
                    logger.debug("解析单条消息时出错（%s）", type(exc).__name__)
                    continue

        except Exception as exc:
            logger.error("批量解析消息时出错（%s）", type(exc).__name__)

        return messages

    # ------------------------------------------------------------------
    # 消息抓取
    # ------------------------------------------------------------------

    def crawl_once(
        self, *, baseline: bool = False, return_result: bool = False
    ) -> int | CrawlResult:
        """
        执行一次消息抓取，将新消息写入数据库。

        去重策略：按 msg_id 去重（微博每条消息有唯一 ID）。

        Returns:
            默认返回新消息数量；``return_result=True`` 时返回仅包含本轮新增
            数据库 ID 和微博消息 ID 的 :class:`CrawlResult`。
        """
        crawl_result = CrawlResult(baseline=baseline)
        if not self._page:
            logger.error("浏览器未启动，无法抓取")
            self.last_crawl_result = crawl_result
            return crawl_result if return_result else 0

        try:
            messages = self._parse_messages()
            crawl_result.parsed_count = len(messages)
            for msg in messages:
                # 按消息 ID 去重
                if msg.msg_id and msg.msg_id in self._known_ids:
                    continue

                # 数据库按真实微博消息 ID 原子去重；缺失时回退原有内容去重。
                result = self.db.insert_message(
                    group_id=self.group_id,
                    sender_id=msg.sender_id,
                    sender_name=msg.sender_name,
                    content=msg.content,
                    send_time=msg.send_time,
                    source_msg_id=msg.msg_id or None,
                )

                if msg.msg_id:
                    # 即使数据库已存在，也避免本进程下一轮重复提交。
                    self._known_ids.add(msg.msg_id)
                if result is not None:
                    crawl_result.inserted_ids.append(int(result))
                    if msg.msg_id:
                        crawl_result.source_msg_ids.append(msg.msg_id)

        except Exception as exc:
            logger.error("抓取消息时出错（%s）", type(exc).__name__)

        self.last_crawl_result = crawl_result
        if crawl_result.new_count > 0:
            logger.info("本轮抓取到 %d 条新消息", crawl_result.new_count)

        return crawl_result if return_result else crawl_result.new_count

    def _ensure_page_ready(self) -> bool:
        """确保页面可用，必要时重新进入群聊。"""
        if not self._page:
            return False
        try:
            self._page.title()
            if is_login_redirect(self._page):
                logger.error("微博会话已跳转至登录页，请重新登录")
                return False
            if is_page_authenticated(self._page):
                return True
            logger.warning("页面没有已登录账号元素，尝试重新进入聊天页...")
            return (
                self._navigate_to_chat()
                and self._click_group_in_sidebar()
                and self._wait_for_chat_content()
            )
        except Exception:
            logger.warning("页面已断开，尝试重新进入...")
            try:
                return (
                    self._navigate_to_chat()
                    and self._click_group_in_sidebar()
                    and self._wait_for_chat_content()
                )
            except Exception:
                return False

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动持续监控循环（阻塞调用）。"""
        self._running = True
        logger.info("群聊监控已启动")

        try:
            self._launch_browser()

            # 进入聊天页面
            if not self._navigate_to_chat():
                logger.error("无法进入聊天页面，退出")
                return

            # 点击目标群聊
            if not self._click_group_in_sidebar():
                logger.error("无法进入目标群聊，退出")
                return

            # 等待内容加载
            if not self._wait_for_chat_content():
                logger.error("聊天内容未就绪，退出")
                return

            # 加载历史消息
            self._scroll_to_load_history()

            # 抓取已有消息作为基线
            self.crawl_once(baseline=True, return_result=True)
            logger.info("基线消息已记录，开始监控新消息...")

            while self._running:
                if not self._ensure_page_ready():
                    logger.error("页面不可恢复，退出监控")
                    break

                self.crawl_once()
                time.sleep(5)

        except KeyboardInterrupt:
            logger.info("收到中断信号，停止监控")
        except Exception as exc:
            logger.error("监控循环异常（%s）", type(exc).__name__)
        finally:
            self._close_browser()

    def stop(self) -> None:
        """停止监控循环。"""
        self._running = False
        logger.info("正在停止监控...")
        self._close_browser()

    def is_running(self) -> bool:
        return self._running


def crawl_single_round(
    db: Optional[DatabaseManager] = None, *, return_result: bool = False
) -> int | CrawlResult:
    """
    独立执行一轮消息抓取（供定时调度器调用）。

    启动浏览器 -> 进入群聊 -> 抓取消息 -> 关闭浏览器。

    Returns:
        默认返回新消息数；``return_result=True`` 时返回本轮精确新增 ID。
    """
    import asyncio
    asyncio.set_event_loop(asyncio.new_event_loop())
    crawler = WeiboChatCrawler(db=db)
    result = CrawlResult()
    try:
        crawler._launch_browser()
        if (
            crawler._navigate_to_chat()
            and crawler._click_group_in_sidebar()
            and crawler._wait_for_chat_content()
        ):
            crawler._scroll_to_load_history()
            result = crawler.crawl_once(return_result=True)
    except Exception as exc:
        logger.error("单轮抓取出错（%s）", type(exc).__name__)
    finally:
        crawler._close_browser()
    return result if return_result else result.new_count
