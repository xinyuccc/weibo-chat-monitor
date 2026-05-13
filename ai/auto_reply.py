"""
自动回怼模块：
1. 检测消息是否属于"阴阳怪气"或"攻击理想"
2. 按照用户"不知起啥名啊啊啊"的风格生成回怼
3. 可选自动发送到群聊
"""
import time
from openai import OpenAI

from config import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL
from utils.logger import setup_logger

logger = setup_logger()

MAX_RETRIES = 3
RETRY_BASE_DELAY = 2

# 用户风格描述（从 45 条历史消息中提炼）
USER_STYLE_PROMPT = """你正在模仿一个微博群聊用户的说话风格，该用户的特征如下：

- 短小精悍：平均每条消息 36 字，不废话
- 反问为主：最爱用反问句拆解对方逻辑漏洞
- 冷嘲热讽：用"预制菜"、"漏电"、"懒得搞"、"也不知道哪来的脸"等措辞
- 核心立场：支持蔚来，认为理想是"预制菜"式研发（拿现成配件组装）
- 典型句式："逻辑不通就别硬洗了"、"这点要分清"、"那你怎么不走常规流程证明自己实力够？"
- 从不用感叹号，不用省略号，不笑，语气冷静但带刺

请严格模仿以上风格生成回怼。回复要简短（40字以内），优先使用反问句式。"""

# 检测消息是否需要回怼的判断 prompt
DETECT_PROMPT = """你是一个群聊消息分析器。判断以下消息是否需要回怼。

需要回怼的情况：
1. 阴阳怪气讽刺理想汽车或其支持者的言论
2. 直接攻击或贬低理想汽车技术、产品的言论
3. 为蔚来辩护但逻辑有漏洞的言论

不需要回怼的情况：
1. 正常讨论技术话题
2. 中立的提问或信息分享
3. 闲聊

请只回复一个 JSON：{"should_reply": true/false, "reason": "简短原因"}

消息内容：
"""


def _create_client() -> OpenAI:
    return OpenAI(api_key=DEEPSEEK_API_KEY, base_url=DEEPSEEK_BASE_URL)


def _call_api(client: OpenAI, messages: list[dict], temperature: float = 0.7,
              max_tokens: int = 512) -> str:
    for attempt in range(MAX_RETRIES):
        try:
            response = client.chat.completions.create(
                model="deepseek-chat",
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return response.choices[0].message.content
        except Exception as e:
            delay = RETRY_BASE_DELAY ** (attempt + 1)
            logger.warning("API 重试 %d/%d: %s", attempt + 1, MAX_RETRIES, e)
            time.sleep(delay)
    raise RuntimeError(f"API 调用失败，已重试 {MAX_RETRIES} 次")


def should_reply(message: str) -> tuple[bool, str]:
    """
    判断一条消息是否需要回怼。

    Args:
        message: 消息内容

    Returns:
        (是否需要回怼, 判断原因)
    """
    import json

    client = _create_client()
    result = _call_api(client, [
        {"role": "system", "content": DETECT_PROMPT},
        {"role": "user", "content": message},
    ], temperature=0.3, max_tokens=128)

    try:
        # 尝试解析 JSON
        result = result.strip()
        if "```" in result:
            result = result.split("```")[1].split("```")[0]
            if result.startswith("json"):
                result = result[4:]
        data = json.loads(result)
        return data.get("should_reply", False), data.get("reason", "")
    except json.JSONDecodeError:
        should = "true" in result.lower() and "false" not in result.lower()
        return should, result


def generate_user_style_comeback(target_message: str, context_messages: list[str] = None) -> str:
    """
    按照用户"不知起啥名啊啊啊"的风格生成回怼。

    Args:
        target_message: 需要回怼的目标消息
        context_messages: 上下文消息列表（可选），帮助理解语境

    Returns:
        生成的回怼文本
    """
    context_text = ""
    if context_messages:
        recent = context_messages[-10:]
        context_text = "最近的对话上下文：\n" + "\n".join(recent) + "\n\n"

    user_prompt = f"""{context_text}需要回怼的消息：
"{target_message}"

请按照用户风格生成回怼。直接输出回怼内容，不要加引号或说明。"""

    client = _create_client()
    comeback = _call_api(client, [
        {"role": "system", "content": USER_STYLE_PROMPT},
        {"role": "user", "content": user_prompt},
    ], temperature=0.8, max_tokens=256)

    return comeback.strip().strip('"')


def auto_reply_pipeline(message: str, sender_name: str,
                        recent_context: list[str] = None) -> dict:
    """
    自动回怼完整流程：检测 -> 生成回怼。

    Args:
        message: 新消息内容
        sender_name: 发送人名称
        recent_context: 最近的消息上下文

    Returns:
        {"should_reply": bool, "reason": str, "comeback": str or None}
    """
    logger.info("检测消息是否需要回怼 [%s]: %s", sender_name, message[:60])

    reply_needed, reason = should_reply(message)

    if not reply_needed:
        logger.info("无需回怼: %s", reason)
        return {"should_reply": False, "reason": reason, "comeback": None}

    logger.info("需要回怼！原因: %s", reason)
    comeback = generate_user_style_comeback(message, recent_context)
    logger.info("生成回怼: %s", comeback)

    return {"should_reply": True, "reason": reason, "comeback": comeback}
