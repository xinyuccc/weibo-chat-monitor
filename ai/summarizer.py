"""
AI 群聊总结生成模块，使用 DeepSeek API 分析聊天记录并生成总结。
"""
import os
import time
from datetime import datetime, timedelta
from typing import Optional

from openai import OpenAI

from config import (
    DEEPSEEK_API_KEY,
    DEEPSEEK_BASE_URL,
    WEIBO_GROUP_ID,
    SUMMARY_DIR,
)
from database.db_manager import DatabaseManager
from utils.helpers import ensure_dir, timestamp_str
from utils.logger import setup_logger

logger = setup_logger()

MAX_RETRIES = 3
RETRY_BASE_DELAY = 2  # 秒

SUMMARY_SYSTEM_PROMPT = """你是一个专业的群聊内容分析师。请根据提供的群聊记录，生成一份结构化的群聊总结。

要求：
1. **主要话题**：总结本时段内群聊讨论的主要话题，按热度排序
2. **主要参与人员**：列出参与讨论的主要人员及其发言次数
3. **关键观点与争议点**：提炼群聊中的重要观点、分歧和争议
4. **重要信息与通知**：提取需要关注的重要信息、链接、通知等

格式要求：
- 使用 Markdown 格式
- 简洁明了，重点突出
- 每个部分用二级标题分隔
- 如果没有足够的信息，如实说明

只输出总结内容，不要添加额外的说明文字。"""


def _create_client() -> OpenAI:
    """创建 DeepSeek API 客户端。"""
    return OpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_BASE_URL)


def _call_api_with_retry(client: OpenAI, messages: list[dict],
                         max_retries: int = MAX_RETRIES) -> str:
    """
    调用 DeepSeek API，带自动重试机制。

    Args:
        client: OpenAI 客户端
        messages: 对话消息列表
        max_retries: 最大重试次数

    Returns:
        API 返回的文本内容

    Raises:
        RuntimeError: 所有重试均失败
    """
    last_error = None
    for attempt in range(max_retries):
        try:
            response = client.chat.completions.create(
                model="deepseek-chat",
                messages=messages,
                temperature=0.7,
                max_tokens=2048,
            )
            return response.choices[0].message.content
        except Exception as e:
            last_error = e
            delay = RETRY_BASE_DELAY ** (attempt + 1)
            logger.warning("API 调用失败 (尝试 %d/%d): %s，%d秒后重试",
                           attempt + 1, max_retries, e, delay)
            time.sleep(delay)

    raise RuntimeError(f"API 调用失败，已重试 {max_retries} 次: {last_error}")


def build_chat_context(messages: list[dict], max_messages: int = 200) -> str:
    """
    将消息列表构建为 AI 可读的上下文字符串。

    Args:
        messages: 消息字典列表（含 sender_name, content, send_time）
        max_messages: 最大包含消息数（避免超出 token 限制）

    Returns:
        格式化后的聊天记录文本
    """
    if not messages:
        return "（本时段暂无聊天记录）"

    recent = messages[-max_messages:]
    lines = []
    for m in recent:
        lines.append(f"[{m['send_time']}] {m['sender_name']}: {m['content']}")
    return "\n".join(lines)


def generate_summary(
    db: Optional[DatabaseManager] = None,
    start_time: Optional[str] = None,
    end_time: Optional[str] = None,
    save_to_file: bool = True,
) -> str:
    """
    为指定时间范围的群聊消息生成 AI 总结。

    Args:
        db: 数据库管理器实例
        start_time: 开始时间字符串，默认为 1 小时前
        end_time: 结束时间字符串，默认为当前时间
        save_to_file: 是否保存为 Markdown 文件

    Returns:
        生成的总结文本
    """
    db = db or DatabaseManager()

    if end_time is None:
        end_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if start_time is None:
        start_dt = datetime.now() - timedelta(hours=1)
        start_time = start_dt.strftime("%Y-%m-%d %H:%M:%S")

    logger.info("正在生成群聊总结: %s ~ %s", start_time, end_time)

    # 获取消息
    messages = db.get_unprocessed_messages(WEIBO_GROUP_ID, start_time, end_time)

    # 同时也查已处理的消息以获取更完整的上下文
    all_messages = db.query_messages(
        WEIBO_GROUP_ID, start_time=start_time, end_time=end_time, limit=300
    )
    # 去重：按 id 去重
    seen_ids = set()
    context_messages = []
    for m in reversed(all_messages):
        if m["id"] not in seen_ids:
            seen_ids.add(m["id"])
            context_messages.append(m)
    context_messages.reverse()

    chat_context = build_chat_context(context_messages)

    # 构建 AI 提示
    user_prompt = f"""以下是从 {start_time} 到 {end_time} 的微博群聊记录：

{chat_context}

请根据以上聊天记录生成群聊总结。"""

    client = _create_client()
    ai_messages = [
        {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]

    summary_text = _call_api_with_retry(client, ai_messages)

    # 保存到数据库
    db.save_summary(WEIBO_GROUP_ID, start_time, end_time, summary_text)

    # 标记这些消息为已处理
    if messages:
        msg_ids = [m["id"] for m in messages]
        db.mark_processed(msg_ids)

    # 保存为 Markdown 文件
    if save_to_file:
        ensure_dir(SUMMARY_DIR)
        filename = f"summary_{timestamp_str()}.md"
        filepath = os.path.join(SUMMARY_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"# 群聊总结\n\n")
            f.write(f"**时间范围**: {start_time} ~ {end_time}\n\n")
            f.write(f"**群聊ID**: {WEIBO_GROUP_ID}\n\n")
            f.write(f"**消息数量**: {len(context_messages)}\n\n")
            f.write("---\n\n")
            f.write(summary_text)
        logger.info("总结已保存到文件: %s", filepath)

    logger.info("群聊总结生成完成")
    return summary_text


def generate_summary_by_range(
    db: Optional[DatabaseManager] = None,
    range_type: str = "today",
) -> str:
    """
    按预设时间范围生成总结。

    Args:
        db: 数据库管理器
        range_type: 时间范围 — "today", "yesterday", "3h"

    Returns:
        生成的总结文本
    """
    now = datetime.now()
    end_time = now.strftime("%Y-%m-%d %H:%M:%S")

    if range_type == "today":
        start_time = now.strftime("%Y-%m-%d 00:00:00")
    elif range_type == "yesterday":
        yesterday = now - timedelta(days=1)
        start_time = yesterday.strftime("%Y-%m-%d 00:00:00")
        end_time = yesterday.strftime("%Y-%m-%d 23:59:59")
    elif range_type == "3h":
        start_time = (now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")
    else:
        raise ValueError(f"不支持的时间范围: {range_type}，可选: today, yesterday, 3h")

    return generate_summary(db=db, start_time=start_time, end_time=end_time)
