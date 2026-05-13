"""
消息通知模块，支持通过 Webhook 将总结推送到钉钉/企业微信机器人。
"""
import requests

from config import WEBHOOK_URL
from utils.logger import setup_logger

logger = setup_logger()


def send_notification(text: str, title: str = "群聊总结") -> bool:
    """
    通过 Webhook 发送通知消息（钉钉/企业微信机器人）。

    支持钉钉和企微通用的 Markdown 消息格式。

    Args:
        text: 消息正文（Markdown 格式）
        title: 消息标题

    Returns:
        发送成功返回 True，未配置 Webhook 或发送失败返回 False
    """
    if not WEBHOOK_URL:
        logger.debug("未配置 WEBHOOK_URL，跳过通知发送")
        return False

    # 钉钉/企微机器人通用的 Markdown 消息体
    payload = {
        "msgtype": "markdown",
        "markdown": {
            "title": title,
            "text": text,
        },
    }

    try:
        resp = requests.post(WEBHOOK_URL, json=payload, timeout=10)
        if resp.status_code == 200:
            logger.info("通知已发送成功")
            return True
        else:
            logger.warning("通知发送失败，状态码: %d, 响应: %s", resp.status_code, resp.text)
            return False
    except Exception as e:
        logger.error("通知发送异常: %s", e)
        return False


def send_summary_notification(summary_text: str) -> bool:
    """
    将群聊总结通过 Webhook 推送。

    Args:
        summary_text: 总结内容

    Returns:
        发送成功返回 True
    """
    # 截取前 2000 字符（Webhook 消息有长度限制）
    truncated = summary_text[:2000]
    if len(summary_text) > 2000:
        truncated += "\n\n...（内容过长已截断）"
    return send_notification(truncated, title="微博群聊自动总结")
