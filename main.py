"""微博群聊监控、总结与安全回复助手的命令行入口。"""
from __future__ import annotations

import argparse
import os
import signal
import sys
import tempfile
import time

from ai.auto_reply import auto_reply_pipeline, sanitize_generated_reply
from ai.comeback import generate_comeback
from ai.summarizer import generate_summary, generate_summary_by_range
from config import (
    APP_HOME,
    BACKUP_DIR,
    CONFIG_PATH,
    COOKIE_DIR,
    DATA_RETENTION_DAYS,
    DRAFT_DIR,
    LOG_DIR,
    SELF_DISPLAY_NAME,
    SELF_USER_ID,
    SUMMARY_DIR,
    WEIBO_GROUP_ID,
    WEIBO_GROUP_NAME,
    get_ai_settings,
    get_weibo_chat_url,
    initialize_config,
    require_settings,
    validate_weibo_settings,
)
from crawler.chat_crawler import (
    CrawlResult,
    crawl_single_round,
    normalise_group_name,
    verify_selected_group,
)
from crawler.weibo_login import COOKIE_FILE, get_cookies, is_login_redirect, is_page_authenticated
from database.db_manager import DatabaseManager
from notifier.notifier import send_summary_notification
from scheduler.task_scheduler import TaskScheduler
from utils.helpers import ensure_dir, random_delay
from utils.logger import setup_logger
from utils.secure_storage import protect_bytes, unprotect_bytes

logger = setup_logger()

# 仅在当前进程内重试失败的回复，避免重启后意外处理陈旧消息。
_REPLY_RETRY_IDS: set[int] = set()


def cmd_init(args: argparse.Namespace) -> None:
    initialize_config(force=args.force)
    print("配置模板已准备好。")
    print("请填写必需值；不要把配置文件、Cookie 或数据库提交到 Git。")


def cmd_status() -> None:
    """只报告存在性，不读取或打印任何配置值。"""
    print(f"应用数据目录: {'已创建' if APP_HOME.exists() else '尚未创建'}")
    print(f"外部配置: {'已存在' if CONFIG_PATH.exists() else '未创建'}")
    print(f"加密 Cookie: {'已存在' if os.path.exists(COOKIE_FILE) else '未创建'}")
    print("敏感配置值不会在 status 中显示。")


def cmd_doctor() -> None:
    """离线验证 DPAPI、SQLite 与打包后的 Chromium。"""
    checks: list[tuple[str, bool, str]] = []
    try:
        sample = b"weibo-monitor-doctor"
        checks.append(("Windows DPAPI", unprotect_bytes(protect_bytes(sample)) == sample, ""))
    except Exception as exc:
        checks.append(("Windows DPAPI", False, type(exc).__name__))

    try:
        with tempfile.TemporaryDirectory(prefix="weibo-monitor-doctor-") as directory:
            db = DatabaseManager(os.path.join(directory, "doctor.db"))
            row_id = db.insert_message("doctor", "sender", "sender", "content", "2026-01-01 00:00:00", "doctor-1")
            ok = bool(row_id and db.query_messages("doctor", limit=1))
            checks.append(("SQLite", ok, ""))
    except Exception as exc:
        checks.append(("SQLite", False, type(exc).__name__))

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, channel="chromium")
            try:
                page = browser.new_page()
                page.goto("about:blank")
                ok = page.url == "about:blank"
            finally:
                browser.close()
        checks.append(("Playwright Chromium", ok, ""))
    except Exception as exc:
        checks.append(("Playwright Chromium", False, type(exc).__name__))

    for name, ok, detail in checks:
        suffix = f" ({detail})" if detail else ""
        print(f"{name}: {'通过' if ok else '失败'}{suffix}")
    if not all(ok for _, ok, _ in checks):
        raise SystemExit(1)


def cmd_login() -> None:
    logger.info("开始扫码登录流程")
    try:
        cookies = get_cookies(verify=True)
        logger.info("登录状态已验证，共加载 %d 条 Cookie", len(cookies))
    except TimeoutError:
        logger.error("扫码登录超时")
        raise SystemExit(1)
    except Exception as exc:
        logger.error("登录失败: %s", type(exc).__name__)
        raise SystemExit(1) from None


def cmd_run(args: argparse.Namespace) -> None:
    validate_weibo_settings()
    summary_enabled = bool(args.summary and not args.no_summary)
    if args.notify and not summary_enabled:
        raise ValueError("--notify 必须与 --summary 一起使用")
    if summary_enabled or args.auto_reply:
        get_ai_settings()
    if args.auto_send and not args.auto_reply:
        raise ValueError("--auto-send 必须与 --auto-reply 一起使用")
    if args.auto_send:
        require_settings("SELF_USER_ID")

    for directory in [COOKIE_DIR, BACKUP_DIR, SUMMARY_DIR, DRAFT_DIR, LOG_DIR]:
        ensure_dir(directory)

    logger.info("微博群聊监控系统启动")
    logger.info("群聊配置已加载；自动草稿=%s，自动发送=%s", args.auto_reply, args.auto_send)

    # 启动时做一次真实页面验证；调度周期内不重复启动验证浏览器。
    get_cookies(verify=True)

    db = DatabaseManager()
    scheduler = TaskScheduler()
    if args.auto_reply:
        scheduler.register_crawl_job(
            lambda: _crawl_and_auto_reply(db, auto_send=args.auto_send)
        )
    else:
        scheduler.register_crawl_job(lambda: crawl_single_round(db))

    if summary_enabled:
        scheduler.register_summary_job(
            lambda: _scheduled_summary(db, notify=args.notify)
        )
    scheduler.register_backup_job(lambda: _scheduled_maintenance(db))
    scheduler.start()

    def shutdown(signum, frame):
        logger.info("收到退出信号，正在停止")
        scheduler.stop()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    try:
        logger.info("系统运行中，按 Ctrl+C 停止")
        if hasattr(signal, "pause"):
            signal.pause()
        else:
            while scheduler.is_running():
                time.sleep(1)
    except KeyboardInterrupt:
        scheduler.stop()


def _scheduled_summary(db: DatabaseManager, *, notify: bool = False) -> None:
    try:
        summary = generate_summary(db=db, save_to_file=False)
        if notify and summary != "该时间范围内没有可总结的群聊消息。":
            send_summary_notification(summary)
    except Exception as exc:
        logger.error("定时总结失败: %s", type(exc).__name__)


def _scheduled_maintenance(db: DatabaseManager) -> None:
    try:
        db.backup_database()
        deleted = db.purge_older_than(DATA_RETENTION_DAYS)
        logger.info(
            "数据保留策略已执行：删除 %d 条消息、%d 条总结",
            deleted["messages"],
            deleted["summaries"],
        )
    except Exception as exc:
        logger.error("备份或保留策略失败: %s", type(exc).__name__)


def _is_own_message(message: dict) -> bool:
    if SELF_USER_ID and str(message.get("sender_id", "")) == SELF_USER_ID:
        return True
    return bool(
        SELF_DISPLAY_NAME
        and str(message.get("sender_name", "")).strip() == SELF_DISPLAY_NAME
    )


def _crawl_and_auto_reply(db: DatabaseManager, *, auto_send: bool = False) -> None:
    """仅处理本轮新增或本进程内发送失败的消息。"""
    had_existing_messages = bool(db.query_messages(WEIBO_GROUP_ID, limit=1))
    result = crawl_single_round(db, return_result=True)
    if not isinstance(result, CrawlResult):
        logger.error("抓取器返回了意外结果")
        return

    # 空库第一次抓取会加载可见历史；全部标为基线，绝不自动回复。
    if not had_existing_messages:
        db.mark_reply_processed(result.inserted_ids)
        _REPLY_RETRY_IDS.difference_update(result.inserted_ids)
        if result.inserted_ids:
            logger.info("首次抓取已建立 %d 条消息基线，未生成或发送回复", len(result.inserted_ids))
        return

    candidate_ids = list(dict.fromkeys([*_REPLY_RETRY_IDS, *result.inserted_ids]))
    if not candidate_ids:
        return

    messages = db.get_messages_by_ids(candidate_ids)
    all_context = db.query_messages(WEIBO_GROUP_ID, limit=50, order="asc")
    context = [
        f"[{item['send_time']}] {item['sender_name']}: {item['content']}"
        for item in all_context
    ]

    # 每轮最多处理 10 条；剩余项目留在内存队列，下轮继续。
    for message in messages[:10]:
        message_id = int(message["id"])
        if _is_own_message(message) or len(str(message.get("content", "")).strip()) < 5:
            db.mark_reply_processed([message_id])
            _REPLY_RETRY_IDS.discard(message_id)
            continue

        try:
            suggestion = auto_reply_pipeline(
                str(message["content"]),
                str(message.get("sender_name", "")),
                context,
            )
            if not suggestion["should_reply"] or not suggestion["comeback"]:
                db.mark_reply_processed([message_id])
                _REPLY_RETRY_IDS.discard(message_id)
                continue

            draft = suggestion["comeback"]
            if not auto_send:
                print(f"[回复草稿 message_id={message_id}] {draft}")
                db.mark_reply_processed([message_id])
                _REPLY_RETRY_IDS.discard(message_id)
                continue

            if _send_to_chat(draft):
                db.mark_reply_processed([message_id])
                _REPLY_RETRY_IDS.discard(message_id)
            else:
                _REPLY_RETRY_IDS.add(message_id)
                logger.warning("回复未通过发送验证，将在本进程下一轮重试")
        except Exception as exc:
            _REPLY_RETRY_IDS.add(message_id)
            logger.error("回复处理失败: %s", type(exc).__name__)

    processed_now = {int(message["id"]) for message in messages[:10]}
    _REPLY_RETRY_IDS.update(set(candidate_ids) - processed_now)


def cmd_summary(args: argparse.Namespace) -> None:
    validate_weibo_settings()
    get_ai_settings()
    db = DatabaseManager()
    try:
        summary = generate_summary_by_range(
            db=db,
            range_type=args.range,
            save_to_file=args.save_file,
        )
        print("\n" + "=" * 60)
        print(summary)
        print("=" * 60)
        if args.notify:
            send_summary_notification(summary)
    except Exception as exc:
        logger.error("生成总结失败: %s", type(exc).__name__)
        raise SystemExit(1) from None


def cmd_comeback(args: argparse.Namespace) -> None:
    validate_weibo_settings()
    get_ai_settings()
    db = DatabaseManager()
    try:
        comeback = generate_comeback(args.msg_id, args.style, db)
        print("\n" + "=" * 60)
        print(f"回复风格: {args.style}")
        print("-" * 60)
        print(comeback)
        print("=" * 60)
        if args.send and not _send_to_chat(comeback):
            raise RuntimeError("发送未通过验证")
    except Exception as exc:
        logger.error("生成或发送回复失败: %s", type(exc).__name__)
        raise SystemExit(1) from None


def _normalise_group_name(value: str) -> str:
    return normalise_group_name(value).casefold()


def _select_exact_group(page, group_name: str) -> bool:
    """只在侧栏存在唯一精确群名时点击，避免发到当前错误会话。"""
    target = _normalise_group_name(group_name)
    matches = []
    for session in page.locator(".sessionlist").all():
        try:
            name = session.locator(".username")
            if name.count() and _normalise_group_name(name.inner_text()) == target:
                matches.append(session)
        except Exception:
            continue
    if len(matches) != 1:
        logger.error("目标群聊未找到或名称不唯一，已取消发送")
        return False
    selected_session = matches[0]
    selected_session.click()
    page.wait_for_timeout(1200)
    if not verify_selected_group(page, selected_session, group_name):
        logger.error("点击后无法确认目标群聊，已取消发送")
        return False
    return True


def _send_to_chat(text: str) -> bool:
    """精确验证目标群并提交回复；无法确认时安全失败。"""
    from playwright.sync_api import sync_playwright

    validate_weibo_settings()
    text = sanitize_generated_reply(text)
    cookies = get_cookies(verify=True)
    url = get_weibo_chat_url()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, channel="chromium")
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            context.add_cookies(cookies)
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(2500)
            if is_login_redirect(page) or not is_page_authenticated(page):
                logger.error("发送前登录状态验证失败")
                return False
            if not _select_exact_group(page, WEIBO_GROUP_NAME):
                return False

            textarea = page.wait_for_selector("#webchat-textarea", timeout=10000)
            textarea.click()
            random_delay(0.2, 0.4)
            textarea.fill(text)
            random_delay(0.2, 0.4)
            textarea.press("Enter")
            page.wait_for_timeout(1500)
            try:
                remaining = textarea.input_value().strip()
            except Exception:
                logger.error("无法读取发送后的输入框状态；已按失败处理")
                return False
            if remaining:
                logger.error("输入框未清空，无法确认发送动作；已按失败处理")
                return False
            logger.info("回复已提交到唯一精确匹配的目标群聊")
            return True
        except Exception as exc:
            logger.error("发送回复失败: %s", type(exc).__name__)
            return False
        finally:
            browser.close()


def cmd_query(args: argparse.Namespace) -> None:
    require_settings("WEIBO_GROUP_ID")
    messages = DatabaseManager().query_messages(
        group_id=WEIBO_GROUP_ID,
        start_time=args.from_time,
        end_time=args.to_time,
        sender_name=args.sender,
        limit=args.limit,
        order="desc",
    )
    if not messages:
        print("未找到匹配的消息。")
        return
    print(f"\n找到 {len(messages)} 条消息:\n")
    for message in reversed(messages):
        print(f"[{message['send_time']}] {message['sender_name']}: {message['content']}")


def cmd_backup() -> None:
    DatabaseManager().backup_database()
    print("数据库一致性备份已创建。")


def cmd_purge(args: argparse.Namespace) -> None:
    if args.confirm != "DELETE":
        raise ValueError("清理数据必须显式提供 --confirm DELETE")
    deleted = DatabaseManager().purge_older_than(args.days)
    print(f"已删除 {deleted['messages']} 条消息和 {deleted['summaries']} 条总结。")


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("必须是正整数")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="微博群聊监控与安全 AI 助手")
    subparsers = parser.add_subparsers(dest="command", help="可用命令")

    init_parser = subparsers.add_parser("init", help="在用户目录创建配置模板")
    init_parser.add_argument("--force", action="store_true", help="覆盖现有模板")
    subparsers.add_parser("status", help="仅检查运行环境是否准备好")
    subparsers.add_parser("doctor", help="离线验证 DPAPI、SQLite 与内置 Chromium")
    subparsers.add_parser("login", help="扫码登录并加密保存 Cookie")

    run_parser = subparsers.add_parser("run", help="启动持续监控")
    run_parser.add_argument(
        "--auto-reply",
        action="store_true",
        help="为本轮新消息生成草稿；默认不会发送",
    )
    run_parser.add_argument(
        "--auto-send",
        action="store_true",
        help="与 --auto-reply 同用，自动发送通过安全校验的草稿",
    )
    summary_mode = run_parser.add_mutually_exclusive_group()
    summary_mode.add_argument(
        "--summary",
        action="store_true",
        help="显式启用定时 AI 总结；默认只在本地抓取，不调用 AI",
    )
    summary_mode.add_argument(
        "--no-summary",
        action="store_true",
        help="兼容旧版参数；定时 AI 总结现在默认关闭",
    )
    run_parser.add_argument(
        "--notify",
        action="store_true",
        help="将定时总结推送到 Webhook；必须与 --summary 一起使用",
    )

    summary_parser = subparsers.add_parser("summary", help="生成群聊总结")
    summary_parser.add_argument(
        "--range",
        "-r",
        choices=["today", "yesterday", "3h"],
        default="today",
    )
    summary_parser.add_argument(
        "--save-file",
        action="store_true",
        help="显式写入本地 Markdown 文件；默认只保存到数据库",
    )
    summary_parser.add_argument("--notify", action="store_true", help="同时推送通知")

    comeback_parser = subparsers.add_parser("comeback", help="生成安全回复草稿")
    comeback_parser.add_argument("--msg-id", "-m", type=int, required=True)
    comeback_parser.add_argument(
        "--style",
        "-s",
        choices=["sharp", "sarcastic", "humorous", "rational"],
        default="rational",
    )
    comeback_parser.add_argument("--send", action="store_true", help="立即发送到精确目标群")

    query_parser = subparsers.add_parser("query", help="查询本地历史消息")
    query_parser.add_argument("--from", dest="from_time")
    query_parser.add_argument("--to", dest="to_time")
    query_parser.add_argument("--sender", "-s")
    query_parser.add_argument("--limit", "-l", type=_positive_int, default=50)

    subparsers.add_parser("backup", help="创建一致性数据库备份")
    purge_parser = subparsers.add_parser("purge", help="清理超过保留期的本地记录")
    purge_parser.add_argument("--days", type=_positive_int, required=True)
    purge_parser.add_argument("--confirm", required=True, help="必须为 DELETE")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "init":
            cmd_init(args)
        elif args.command == "status":
            cmd_status()
        elif args.command == "doctor":
            cmd_doctor()
        elif args.command == "login":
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
            cmd_backup()
        elif args.command == "purge":
            cmd_purge(args)
        else:
            parser.print_help()
    except (EnvironmentError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
