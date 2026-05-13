"""
微博群聊消息抓取模块，基于 Playwright 实时监控群聊新消息。
"""
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from playwright.sync_api import sync_playwright, Page, Browser, BrowserContext

from config import WEIBO_GROUP_ID, WEIBO_GROUP_NAME, WEIBO_CHAT_URL
from crawler.weibo_login import get_cookies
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


@dataclass
class ParsedMessage:
    """解析后的消息数据结构。"""
    msg_id: str
    sender_id: str
    sender_name: str
    content: str
    send_time: str
    avatar_url: str = ""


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

    # ------------------------------------------------------------------
    # 浏览器生命周期
    # ------------------------------------------------------------------

    def _launch_browser(self) -> None:
        """启动浏览器并创建已登录的上下文。"""
        logger.info("启动浏览器...")
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        cookies = get_cookies()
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
        url = WEIBO_CHAT_URL.format(group_id=self.group_id)
        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=30000)
            random_delay(2, 3)
            logger.info("已进入聊天页面: %s", self._page.url)
            return True
        except Exception as e:
            logger.error("进入聊天页面失败: %s", e)
            return False

    def _click_group_in_sidebar(self) -> bool:
        """
        在侧边栏中找到目标群聊并点击进入。

        Returns:
            是否成功点击进入群聊
        """
        try:
            # 等待侧边栏加载
            self._page.wait_for_selector(SIDEBAR_SESSION, timeout=10000)
            random_delay(1, 2)

            sessions = self._page.locator(SIDEBAR_SESSION).all()
            for s in sessions:
                try:
                    name_el = s.locator(".username")
                    if name_el.count() == 0:
                        continue
                    name = name_el.inner_text().strip()
                    if self.group_name in name:
                        logger.info("找到目标群聊: %s，点击进入...", name)
                        s.click()
                        random_delay(2, 3)
                        return True
                except Exception:
                    continue

            logger.error("未在侧边栏找到群聊: %s", self.group_name)
            return False
        except Exception as e:
            logger.error("点击群聊失败: %s", e)
            return False

    def _wait_for_chat_content(self) -> bool:
        """等待聊天内容区域加载。"""
        try:
            self._page.wait_for_selector(CHAT_CONTENT_AREA, timeout=15000)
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
        except Exception as e:
            logger.warning("滚动加载历史消息时出错: %s", e)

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

        try:
            # 使用 query_selector_all 获取 ElementHandle（有 query_selector 方法）
            li_elements = self._page.query_selector_all(f"{CHAT_CONTENT_AREA} > li")
            for li in li_elements:
                try:
                    # 检查是否是时间标记
                    time_el = li.query_selector("p.time")
                    if time_el:
                        time_text = time_el.inner_text().strip()
                        if re.match(r"\d{1,2}:\d{2}", time_text):
                            current_time = time_text
                        continue

                    # 获取消息 ID
                    hidden_div = li.query_selector(".hidden")
                    msg_id = ""
                    if hidden_div:
                        msg_id = hidden_div.inner_text().strip()

                    # 获取消息项
                    msg_item = li.query_selector(CHAT_MSG_ITEM)
                    if not msg_item:
                        continue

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
                    if not current_time:
                        current_time = datetime.now().strftime("%H:%M")

                    # 将 HH:MM 转换为完整日期时间格式
                    if re.match(r"^\d{1,2}:\d{2}$", current_time):
                        today = datetime.now().strftime("%Y-%m-%d")
                        current_time = f"{today} {current_time}:00"

                    # 生成 sender_id（基于名称的稳定哈希）
                    sender_id = str(abs(hash(sender_name)) % 10 ** 10)

                    messages.append(ParsedMessage(
                        msg_id=msg_id,
                        sender_id=sender_id,
                        sender_name=sender_name,
                        content=content,
                        send_time=current_time,
                        avatar_url=avatar_url,
                    ))
                except Exception as e:
                    logger.debug("解析单条消息时出错: %s", e)
                    continue

        except Exception as e:
            logger.error("批量解析消息时出错: %s", e)

        return messages

    # ------------------------------------------------------------------
    # 消息抓取
    # ------------------------------------------------------------------

    def crawl_once(self) -> int:
        """
        执行一次消息抓取，将新消息写入数据库。

        去重策略：按 msg_id 去重（微博每条消息有唯一 ID）。

        Returns:
            本次抓取到的新消息数量
        """
        if not self._page:
            logger.error("浏览器未启动，无法抓取")
            return 0

        new_count = 0
        try:
            messages = self._parse_messages()
            for msg in messages:
                # 按消息 ID 去重
                if msg.msg_id and msg.msg_id in self._known_ids:
                    continue

                # 备选去重：内容 + 发送人 + 时间
                result = self.db.insert_message(
                    group_id=self.group_id,
                    sender_id=msg.sender_id,
                    sender_name=msg.sender_name,
                    content=msg.content,
                    send_time=msg.send_time,
                )

                if result is not None:
                    if msg.msg_id:
                        self._known_ids.add(msg.msg_id)
                    new_count += 1
                    logger.debug("新消息 [%s] %s: %s",
                                 msg.send_time, msg.sender_name, msg.content[:60])

        except Exception as e:
            logger.error("抓取消息时出错: %s", e)

        if new_count > 0:
            logger.info("本轮抓取到 %d 条新消息", new_count)

        return new_count

    def _ensure_page_ready(self) -> bool:
        """确保页面可用，必要时重新进入群聊。"""
        if not self._page:
            return False
        try:
            self._page.title()
            return True
        except Exception:
            logger.warning("页面已断开，尝试重新进入...")
            try:
                return self._navigate_to_chat() and self._click_group_in_sidebar()
            except Exception:
                return False

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动持续监控循环（阻塞调用）。"""
        self._running = True
        logger.info("群聊监控已启动，目标群聊: %s", self.group_name)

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
            self._wait_for_chat_content()

            # 加载历史消息
            self._scroll_to_load_history()

            # 抓取已有消息作为基线
            self.crawl_once()
            logger.info("基线消息已记录，开始监控新消息...")

            while self._running:
                if not self._ensure_page_ready():
                    logger.error("页面不可恢复，退出监控")
                    break

                self.crawl_once()
                time.sleep(5)

        except KeyboardInterrupt:
            logger.info("收到中断信号，停止监控")
        except Exception as e:
            logger.error("监控循环异常: %s", exc_info=e)
        finally:
            self._close_browser()

    def stop(self) -> None:
        """停止监控循环。"""
        self._running = False
        logger.info("正在停止监控...")
        self._close_browser()

    def is_running(self) -> bool:
        return self._running


def crawl_single_round(db: Optional[DatabaseManager] = None) -> int:
    """
    独立执行一轮消息抓取（供定时调度器调用）。

    启动浏览器 -> 进入群聊 -> 抓取消息 -> 关闭浏览器。

    Returns:
        抓取到的新消息数
    """
    import asyncio
    asyncio.set_event_loop(asyncio.new_event_loop())
    crawler = WeiboChatCrawler(db=db)
    new_count = 0
    try:
        crawler._launch_browser()
        if crawler._navigate_to_chat() and crawler._click_group_in_sidebar():
            crawler._wait_for_chat_content()
            crawler._scroll_to_load_history()
            new_count = crawler.crawl_once()
    except Exception as e:
        logger.error("单轮抓取出错: %s", e)
    finally:
        crawler._close_browser()
    return new_count
