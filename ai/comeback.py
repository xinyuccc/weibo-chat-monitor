"""
AI 回怼言论生成模块，支持多种风格的回复生成。
"""
import time
from typing import Optional

from openai import OpenAI

from config import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, WEIBO_GROUP_ID
from database.db_manager import DatabaseManager
from utils.logger import setup_logger

logger = setup_logger()

MAX_RETRIES = 3
RETRY_BASE_DELAY = 2

# 各种风格的 System Prompt
STYLE_PROMPTS = {
    "sharp": (
        "你是一个犀利直率的辩论高手。你的回怼要一针见血、直击要害，"
        "用简洁有力的语言指出对方言论中的逻辑漏洞或荒谬之处。"
        "语气要自信、果断、不拖泥带水，但不要人身攻击。"
        "回复要简短有力，控制在 100 字以内。"
    ),
    "sarcastic": (
        "你是一个阴阳怪气的吐槽达人。你的回怼要用阴阳怪气、明褒暗贬的方式回应，"
        "表面客气但话里有话，让读者能感受到讽刺的意味。"
        "用词要巧妙，可以适当使用反语和夸张。"
        "回复要简短有趣，控制在 100 字以内。"
    ),
    "humorous": (
        "你是一个幽默风趣的段子手。你的回怼要用幽默搞笑的方式化解尴尬或反驳对方，"
        "可以用谐音梗、网络流行语、俏皮话等，让人读后忍俊不禁。"
        "风格要轻松愉快，即使反驳也不要带有攻击性。"
        "回复要简短有趣，控制在 100 字以内。"
    ),
    "rational": (
        "你是一个理性冷静的思辨者。你的回怼要用逻辑严密、有理有据的方式进行反驳，"
        "引用事实和逻辑分析对方的观点，逐条指出不合理之处。"
        "语气要冷静克制，以理服人，不进行情绪化攻击。"
        "回复要条理清晰，控制在 150 字以内。"
    ),
}


def _create_client() -> OpenAI:
    """创建 DeepSeek API 客户端。"""
    return OpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_BASE_URL)


def _call_api_with_retry(client: OpenAI, messages: list[dict],
                         max_retries: int = MAX_RETRIES) -> str:
    """调用 API 并自动重试。"""
    last_error = None
    for attempt in range(max_retries):
        try:
            response = client.chat.completions.create(
                model="deepseek-chat",
                messages=messages,
                temperature=0.8,
                max_tokens=512,
            )
            return response.choices[0].message.content
        except Exception as e:
            last_error = e
            delay = RETRY_BASE_DELAY ** (attempt + 1)
            logger.warning("API 调用失败 (尝试 %d/%d): %s，%d秒后重试",
                           attempt + 1, max_retries, e, delay)
            time.sleep(delay)

    raise RuntimeError(f"API 调用失败，已重试 {max_retries} 次: {last_error}")


def _get_context_messages(db: DatabaseManager, target_msg_id: int,
                          context_count: int = 20) -> list[dict]:
    """
    获取目标消息及其上下文。

    Args:
        db: 数据库管理器
        target_msg_id: 目标消息 ID
        context_count: 需要获取的上下文消息数量

    Returns:
        消息列表（按时间排序），最后一条为目标消息
    """
    # 获取目标消息
    all_msgs = db.query_messages(WEIBO_GROUP_ID, limit=200)
    all_msgs.reverse()  # 按时间正序

    target_msg = None
    target_idx = -1
    for i, m in enumerate(all_msgs):
        if m["id"] == target_msg_id:
            target_msg = m
            target_idx = i
            break

    if target_msg is None:
        raise ValueError(f"未找到消息 ID: {target_msg_id}")

    # 取目标消息之前的若干条作为上下文
    start = max(0, target_idx - context_count)
    context = all_msgs[start:target_idx + 1]

    return context


def generate_comeback(
    target_msg_id: int,
    style: str = "sharp",
    db: Optional[DatabaseManager] = None,
) -> str:
    """
    针对指定消息生成回怼言论。

    Args:
        target_msg_id: 目标消息的数据库 ID
        style: 回怼风格 — sharp / sarcastic / humorous / rational
        db: 数据库管理器

    Returns:
        生成的回怼文本
    """
    if style not in STYLE_PROMPTS:
        raise ValueError(
            f"不支持的回怼风格: {style}，可选: {', '.join(STYLE_PROMPTS.keys())}"
        )

    db = db or DatabaseManager()
    logger.info("正在生成回怼 (风格: %s, 目标消息ID: %d)", style, target_msg_id)

    # 获取上下文和目标消息
    context = _get_context_messages(db, target_msg_id)
    target_msg = context[-1]

    # 构建聊天上下文文本
    context_lines = []
    for m in context:
        label = "【目标消息】" if m["id"] == target_msg_id else ""
        context_lines.append(f"[{m['send_time']}] {m['sender_name']}: {label}{m['content']}")

    chat_context = "\n".join(context_lines)

    # 构建 AI 提示
    system_prompt = STYLE_PROMPTS[style]
    user_prompt = f"""以下是群聊中的一段对话，最后一条标有【目标消息】的是你需要回怼的消息。

请根据上下文，针对【目标消息】生成一条合适的回怼：

---
{chat_context}
---

请直接输出回怼内容，不要加任何前缀或说明。"""

    client = _create_client()
    ai_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    comeback_text = _call_api_with_retry(client, ai_messages)
    logger.info("回怼生成完成 (风格: %s)", style)
    return comeback_text
