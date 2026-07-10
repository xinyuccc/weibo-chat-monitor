"""向经过验证的钉钉或企业微信 Webhook 发送通知。"""
from __future__ import annotations

from urllib.parse import urlparse

import requests

from config import WEBHOOK_URL, validate_outbound_url
from utils.logger import setup_logger

logger = setup_logger()

_DINGTALK_HOSTS = {"oapi.dingtalk.com", "api.dingtalk.com"}
_WECOM_HOSTS = {"qyapi.weixin.qq.com"}
_ALLOWED_HOSTS = _DINGTALK_HOSTS | _WECOM_HOSTS


def _payload_for_host(host: str, text: str, title: str) -> dict:
    if host in _WECOM_HOSTS:
        return {"msgtype": "markdown", "markdown": {"content": f"## {title}\n{text}"}}
    return {
        "msgtype": "markdown",
        "markdown": {"title": title, "text": text},
    }


def send_notification(text: str, title: str = "群聊总结") -> bool:
    """发送 Markdown 通知；HTTP 与业务状态都成功时才返回 True。"""
    if not WEBHOOK_URL:
        logger.debug("未配置 WEBHOOK_URL，跳过通知发送")
        return False

    try:
        url = validate_outbound_url(
            WEBHOOK_URL,
            allowed_hosts=_ALLOWED_HOSTS,
            allow_custom=False,
        )
        host = (urlparse(url).hostname or "").lower()
        response = requests.post(
            url,
            json=_payload_for_host(host, text, title),
            timeout=(5, 10),
            allow_redirects=False,
        )
        if response.status_code != 200:
            logger.warning("通知发送失败，HTTP 状态码: %d", response.status_code)
            return False

        try:
            body = response.json()
        except ValueError:
            logger.warning("通知服务返回了非 JSON 响应")
            return False

        errcode = body.get("errcode", body.get("error_code", 0))
        if errcode not in (0, "0", None):
            logger.warning("通知服务返回业务错误码: %s", errcode)
            return False

        logger.info("通知已发送成功")
        return True
    except (requests.RequestException, ValueError) as exc:
        logger.error("通知发送失败: %s", exc.__class__.__name__)
        return False


def send_summary_notification(summary_text: str) -> bool:
    """截断后发送群聊总结。"""
    truncated = summary_text[:2000]
    if len(summary_text) > 2000:
        truncated += "\n\n...（内容过长已截断）"
    return send_notification(truncated, title="微博群聊自动总结")
