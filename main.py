"""
微博群聊自动抓取与 AI 总结回怼系统 — 主入口

用法：
    python main.py run                    持续监控模式
    python main.py login                  扫码登录并保存 Cookie
    python main.py summary --range today  手动生成总结
    python main.py comeback --msg-id 1 --style humorous  生成回怼
    python main.py query --sender 张三    查询历史消息
    python main.py backup                 手动备份数据库
"""
import argparse
import asyncio
import os
import signal
import sys
import threading

from config import (
    WEIBO_GROUP_ID, WEIBO_GROUP_NAME,
    COOKIE_DIR, BACKUP_DIR, SUMMARY_DIR, LOG_DIR,
)
from database.db_manager import DatabaseManager
from crawler.chat_crawler import WeiboChatCrawler, crawl_single_round
from crawler.weibo_login import login_with_qrcode, get_cookies
from ai.summarizer import generate_summary_by_range, generate_summary
from ai.comeback import generate_comeback
from scheduler.task_scheduler import TaskScheduler
from notifier.notifier import send_summary_notification
from utils.logger import setup_logger
from utils.helpers import ensure_dir, now_str

logger = setup_logger()


# ------------------------------------------------------------------
# 子命令处理
# ------------------------------------------------------------------

def cmd_login() -> None:
    """执行登录命令。"""
    logger.info("=" * 40)
    logger.info("开始扫码登录流程...")
    logger.info("=" * 40)
    try:
        cookies = login_with_qrcode()
        logger.info("登录成功！Cookie 已保存，共 %d 条", len(cookies))
    except TimeoutError as e:
        logger.error("登录超时: %s", e)
        sys.exit(1)
    except Exception as e:
        logger.error("登录失败: %s", e)
        sys.exit(1)


def cmd_run(args: argparse.Namespace) -> None:
    """执行持续监控命令。"""
    # 确保数据目录存在
    for d in [COOKIE_DIR, BACKUP_DIR, SUMMARY_DIR, LOG_DIR]:
        ensure_dir(d)

    logger.info("=" * 40)
    logger.info("微博群聊监控系统启动")
    logger.info("群聊: %s (%s)", WEIBO_GROUP_NAME, WEIBO_GROUP_ID)
    logger.info("自动回怼: %s", "开启" if args.auto_reply else "关闭")
    logger.info("=" * 40)

    # 确保已登录
    try:
        get_cookies()
    except Exception:
        logger.error("请先执行 login 命令完成登录: python main.py login")
        sys.exit(1)

    db = DatabaseManager()
    scheduler = TaskScheduler()

    if args.auto_reply:
        scheduler.register_crawl_job(lambda: _crawl_and_auto_reply(db))
    else:
        scheduler.register_crawl_job(lambda: crawl_single_round(db))

    scheduler.register_summary_job(lambda: _scheduled_summary(db))
    scheduler.register_backup_job(lambda: db.backup_database())

    # 启动调度器
    scheduler.start()

    # 处理退出信号
    def shutdown(signum, frame):
        logger.info("收到退出信号，正在停止...")
        scheduler.stop()
        logger.info("系统已退出")
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # 主循环：保持运行
    try:
        logger.info("系统运行中，按 Ctrl+C 停止...")
        signal.pause()
    except AttributeError:
        # Windows 不支持 signal.pause()，使用简单循环
        import time
        while scheduler.is_running():
            time.sleep(1)


def _scheduled_summary(db: DatabaseManager) -> None:
    """定时总结任务回调。"""
    try:
        summary = generate_summary(db=db)
        send_summary_notification(summary)
    except Exception as e:
        logger.error("定时总结任务失败: %s", e)


def _crawl_and_auto_reply(db: DatabaseManager) -> None:
    """
    抓取消息 + 自动回怼（供调度器调用）。

    流程：抓取新消息 -> 逐条检测是否需要回怼 -> 生成回怼 -> 自动发送
    """
    from ai.auto_reply import auto_reply_pipeline

    # 在调度器线程中需要重置事件循环
    asyncio.set_event_loop(asyncio.new_event_loop())

    try:
        new_count = crawl_single_round(db)
        if new_count == 0:
            return

        # 获取最近未处理的新消息
        msgs = db.get_unprocessed_messages(WEIBO_GROUP_ID)
        if not msgs:
            return

        # 取最近消息作为上下文
        all_msgs = db.query_messages(WEIBO_GROUP_ID, limit=50)
        context = [f"[{m['send_time']}] {m['sender_name']}: {m['content']}" for m in reversed(all_msgs)]

        for m in msgs[-10:]:  # 只检查最新10条，避免大量API调用
            # 跳过自己的消息（不知起啥名啊啊啊）
            if m["sender_name"] in ("不知起啥名啊啊啊", WEIBO_GROUP_NAME):
                continue
            # 跳过过短或系统消息
            if len(m["content"]) < 5:
                continue

            result = auto_reply_pipeline(m["content"], m["sender_name"], context)
            if result["should_reply"] and result["comeback"]:
                logger.info("自动回怼 [%s]: %s", m["sender_name"], result["comeback"][:50])
                # 在新线程中发送，避免 Playwright Sync API 与调度器事件循环冲突
                t = threading.Thread(target=_send_to_chat, args=(result["comeback"],))
                t.start()
                t.join(timeout=30)

            # 标记为已处理
            db.mark_processed([m["id"]])

    except Exception as e:
        logger.error("自动回怼任务失败: %s", e)


def cmd_summary(args: argparse.Namespace) -> None:
    """执行手动总结命令。"""
    db = DatabaseManager()
    logger.info("生成 %s 范围的群聊总结...", args.range)
    try:
        summary = generate_summary_by_range(db=db, range_type=args.range)
        print("\n" + "=" * 60)
        print(summary)
        print("=" * 60)
        if args.notify:
            send_summary_notification(summary)
    except Exception as e:
        logger.error("生成总结失败: %s", e)
        sys.exit(1)


def cmd_comeback(args: argparse.Namespace) -> None:
    """执行回怼生成命令。"""
    db = DatabaseManager()
    try:
        comeback = generate_comeback(
            target_msg_id=args.msg_id,
            style=args.style,
            db=db,
        )
        print("\n" + "=" * 60)
        print(f"回怼风格: {args.style}")
        print("-" * 60)
        print(comeback)
        print("=" * 60)

        if args.send:
            _send_to_chat(comeback)
    except Exception as e:
        logger.error("生成回怼失败: %s", e)
        sys.exit(1)


def _send_to_chat(text: str) -> None:
    """
    将文本自动发送到微博群聊。

    使用已登录的 Cookie 打开群聊页面，在输入框填入文本后按 Enter 发送。

    Args:
        text: 要发送的文本内容
    """
    import json
    from playwright.sync_api import sync_playwright
    from utils.helpers import random_user_agent, random_delay

    # 在调度器线程中需要重置事件循环，否则 Playwright Sync API 会报错
    asyncio.set_event_loop(asyncio.new_event_loop())

    cookie_file = os.path.join(COOKIE_DIR, "weibo_cookies.json")
    if not os.path.exists(cookie_file):
        logger.error("未找到登录 Cookie，请先执行: python main.py login")
        return

    with open(cookie_file, "r", encoding="utf-8") as f:
        cookies = json.load(f)

    logger.info("正在将回怼发送到群聊: %s ...", WEIBO_GROUP_NAME)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(
            user_agent=random_user_agent(),
            viewport={"width": 1280, "height": 800},
        )
        ctx.add_cookies(cookies)
        page = ctx.new_page()

        try:
            url = f"https://api.weibo.com/chat/#/chat?to_uid={WEIBO_GROUP_ID}"
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(4000)

            # 点击目标群聊
            sessions = page.locator(".sessionlist").all()
            for s in sessions:
                try:
                    name_el = s.locator(".username")
                    if name_el.count() > 0 and WEIBO_GROUP_NAME in name_el.inner_text():
                        s.click()
                        break
                except Exception:
                    continue
            page.wait_for_timeout(3000)

            # 输入文本并回车发送
            textarea = page.wait_for_selector("#webchat-textarea", timeout=10000)
            textarea.click()
            random_delay(0.3, 0.6)
            textarea.fill(text)
            random_delay(0.3, 0.6)
            textarea.press("Enter")

            logger.info("回怼已发送到群聊！")
            page.wait_for_timeout(1000)
        except Exception as e:
            logger.error("发送回怼失败: %s", e)
        finally:
            browser.close()


def cmd_query(args: argparse.Namespace) -> None:
    """执行历史查询命令。"""
    db = DatabaseManager()
    messages = db.query_messages(
        group_id=WEIBO_GROUP_ID,
        start_time=args.from_time,
        end_time=args.to_time,
        sender_name=args.sender,
        limit=args.limit,
    )

    if not messages:
        print("未找到匹配的消息。")
        return

    print(f"\n找到 {len(messages)} 条消息:\n")
    for m in reversed(messages):
        print(f"[{m['send_time']}] {m['sender_name']}: {m['content']}")


def cmd_backup(args: argparse.Namespace) -> None:
    """执行手动备份命令。"""
    db = DatabaseManager()
    path = db.backup_database()
    print(f"数据库已备份到: {path}")


# ------------------------------------------------------------------
# 命令行参数解析
# ------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="微博群聊自动抓取与 AI 总结回怼系统",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py login                          # 扫码登录
  python main.py run                            # 启动持续监控
  python main.py summary --range today          # 生成今日总结
  python main.py comeback --msg-id 1 --style sarcastic  # 阴阳怪气回怼
  python main.py comeback --msg-id 1 --style sharp --send   # 生成并发送到群聊
  python main.py query --sender 张三 --limit 50 # 查询历史消息
  python main.py backup                         # 手动备份数据库
        """,
    )

    subparsers = parser.add_subparsers(dest="command", help="可用命令")

    # login
    subparsers.add_parser("login", help="扫码登录并保存 Cookie")

    # run
    p_run = subparsers.add_parser("run", help="启动持续监控模式")
    p_run.add_argument(
        "--auto-reply", "-A",
        action="store_true",
        help="开启自动回怼模式（检测攻击理想或阴阳怪气消息，自动按你的风格回怼）",
    )

    # summary
    p_sum = subparsers.add_parser("summary", help="手动生成群聊总结")
    p_sum.add_argument(
        "--range", "-r",
        choices=["today", "yesterday", "3h"],
        default="today",
        help="总结时间范围 (default: today)",
    )
    p_sum.add_argument("--notify", action="store_true", help="同时推送通知")

    # comeback
    p_cb = subparsers.add_parser("comeback", help="生成回怼言论")
    p_cb.add_argument("--msg-id", "-m", type=int, required=True, help="目标消息 ID")
    p_cb.add_argument(
        "--style", "-s",
        choices=["sharp", "sarcastic", "humorous", "rational"],
        default="sharp",
        help="回怼风格 (default: sharp)",
    )
    p_cb.add_argument(
        "--send", "-S",
        action="store_true",
        help="自动发送回怼到群聊",
    )

    # query
    p_q = subparsers.add_parser("query", help="查询历史消息")
    p_q.add_argument("--from", dest="from_time", help="开始时间 (YYYY-MM-DD HH:MM:SS)")
    p_q.add_argument("--to", dest="to_time", help="结束时间 (YYYY-MM-DD HH:MM:SS)")
    p_q.add_argument("--sender", "-s", help="发送人名称（模糊匹配）")
    p_q.add_argument("--limit", "-l", type=int, default=50, help="返回条数 (default: 50)")

    # backup
    subparsers.add_parser("backup", help="手动备份数据库")

    return parser


# ------------------------------------------------------------------
# 入口
# ------------------------------------------------------------------

def main() -> None:
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "login":
        cmd_login()
    elif args.command == "run":
        cmd_run(args)
    elif args.command == "summary":
        cmd_summary(args)
    elif args.command == "comeback":
        cmd_comeback(args)
    elif args.command == "query":
        cmd_query(args)
    elif args.command == "backup":
        cmd_backup(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
