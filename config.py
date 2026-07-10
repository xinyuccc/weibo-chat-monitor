"""安全、可打包的配置与运行时路径管理。"""
from __future__ import annotations

import os
import sys
import ipaddress
import importlib.util
import re
import socket
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv


APP_NAME = "WeiboChatMonitor"
PROJECT_ROOT = Path(__file__).resolve().parent


def _default_app_home() -> Path:
    override = os.getenv("WEIBO_MONITOR_HOME")
    if override:
        return Path(override).expanduser().resolve()

    if os.name == "nt":
        base = Path(os.getenv("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return (base / APP_NAME).resolve()


APP_HOME = _default_app_home()

# 源码开发时仍支持仓库根目录的 .env；冻结后的 EXE 只读取 AppData 中的配置。
_explicit_config = os.getenv("WEIBO_MONITOR_CONFIG")
if _explicit_config:
    CONFIG_PATH = Path(_explicit_config).expanduser().resolve()
elif not getattr(sys, "frozen", False) and (PROJECT_ROOT / ".env").exists():
    CONFIG_PATH = PROJECT_ROOT / ".env"
else:
    CONFIG_PATH = APP_HOME / "config.env"

load_dotenv(CONFIG_PATH, override=False)


def _configure_bundled_playwright() -> None:
    """Use package-local browsers only when the build actually contains them."""
    if os.getenv("PLAYWRIGHT_BROWSERS_PATH"):
        return
    spec = importlib.util.find_spec("playwright")
    if spec is None or not spec.origin:
        return
    local_browsers = Path(spec.origin).resolve().parent / "driver" / "package" / ".local-browsers"
    if local_browsers.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "0"


_configure_bundled_playwright()


def _optional(key: str, default: str = "") -> str:
    return os.getenv(key, default).strip()


def _bool(key: str, default: bool = False) -> bool:
    raw = _optional(key, "true" if default else "false").lower()
    if raw not in {"1", "0", "true", "false", "yes", "no", "on", "off"}:
        raise EnvironmentError(f"{key} 必须是 true/false")
    return raw in {"1", "true", "yes", "on"}


def _positive_int(key: str, default: int, minimum: int = 1) -> int:
    try:
        value = int(_optional(key, str(default)))
    except ValueError as exc:
        raise EnvironmentError(f"{key} 必须是整数") from exc
    if value < minimum:
        raise EnvironmentError(f"{key} 必须大于等于 {minimum}")
    return value


def _runtime_path(key: str, default: str) -> str:
    raw = Path(_optional(key, default)).expanduser()
    if not raw.is_absolute():
        raw = APP_HOME / raw
    return os.fspath(raw.resolve())


# 外部服务。密钥不在模块导入时强制要求，使 help/login/query 可独立工作。
DEEPSEEK_API_KEY = _optional("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = _optional("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
ALLOW_CUSTOM_AI_ENDPOINT = _bool("ALLOW_CUSTOM_AI_ENDPOINT", False)

# 微博配置。
WEIBO_GROUP_ID = _optional("WEIBO_GROUP_ID")
WEIBO_GROUP_NAME = _optional("WEIBO_GROUP_NAME")
WEIBO_CHAT_URL = _optional(
    "WEIBO_CHAT_URL",
    "https://api.weibo.com/chat/#/chat?to_uid={group_id}",
)
SELF_USER_ID = _optional("SELF_USER_ID")
SELF_DISPLAY_NAME = _optional("SELF_DISPLAY_NAME")

# 自动回复使用泛化、安全的默认风格；个性画像只能放在未跟踪的本机配置中。
AUTO_REPLY_STYLE_PROMPT = _optional(
    "AUTO_REPLY_STYLE_PROMPT",
    "使用简洁、冷静、基于事实的中文回复；指出逻辑问题但避免讽刺、人身攻击和挑衅。",
)

# 定时任务。
SUMMARY_INTERVAL_MINUTES = _positive_int("SUMMARY_INTERVAL_MINUTES", 60)
CRAWL_INTERVAL_SECONDS = _positive_int("CRAWL_INTERVAL_SECONDS", 60, minimum=15)

# 所有可变数据都位于用户目录，而不是源码、安装目录或 PyInstaller 临时目录。
DATA_DIR = _runtime_path("DATA_DIR", "data")
DATABASE_PATH = _runtime_path("DATABASE_PATH", "data/weibo_chat.db")
COOKIE_DIR = _runtime_path("COOKIE_DIR", "data/cookies")
BACKUP_DIR = _runtime_path("BACKUP_DIR", "data/backups")
SUMMARY_DIR = _runtime_path("SUMMARY_DIR", "data/summaries")
DRAFT_DIR = _runtime_path("DRAFT_DIR", "data/drafts")
LOG_DIR = _runtime_path("LOG_DIR", "logs")
BACKUP_RETENTION_COUNT = _positive_int("BACKUP_RETENTION_COUNT", 14)
DATA_RETENTION_DAYS = _positive_int("DATA_RETENTION_DAYS", 30)

# 日志与通知。
LOG_LEVEL = _optional("LOG_LEVEL", "INFO")
LOG_RETENTION_DAYS = _positive_int("LOG_RETENTION_DAYS", 14)
WEBHOOK_URL = _optional("WEBHOOK_URL")


def require_settings(*names: str) -> None:
    """在执行具体功能时验证所需配置，而不是在导入模块时失败。"""
    missing = [name for name in names if not globals().get(name)]
    if missing:
        joined = ", ".join(missing)
        raise EnvironmentError(
            f"缺少必需配置: {joined}。请编辑 {CONFIG_PATH} 或设置对应环境变量。"
        )


def validate_outbound_url(
    url: str,
    *,
    allowed_hosts: set[str],
    allow_custom: bool = False,
) -> str:
    """仅允许 HTTPS 和明确批准的外连主机。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme.lower() != "https" or not host:
        raise ValueError("外连地址必须是有效的 HTTPS URL")
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("外连地址不得指向本机")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address and not address.is_global:
        raise ValueError("外连地址不得指向私有、回环或链路本地 IP")
    is_allowlisted = host in allowed_hosts
    if not allow_custom and not is_allowlisted:
        raise ValueError(f"不允许的外连主机: {host}")
    if allow_custom and not is_allowlisted and address is None:
        try:
            resolved = {
                ipaddress.ip_address(item[4][0])
                for item in socket.getaddrinfo(
                    host,
                    parsed.port or 443,
                    type=socket.SOCK_STREAM,
                )
            }
        except (OSError, ValueError) as exc:
            raise ValueError("自定义外连主机无法安全解析") from exc
        if not resolved or any(not item.is_global for item in resolved):
            raise ValueError("自定义外连主机不得解析到私有或本地网络")
    if parsed.username or parsed.password:
        raise ValueError("外连地址不得包含用户名或密码")
    return url


def get_ai_settings() -> tuple[str, str]:
    """返回经过验证的 AI API key 与端点。"""
    require_settings("DEEPSEEK_API_KEY")
    base_url = validate_outbound_url(
        DEEPSEEK_BASE_URL,
        allowed_hosts={"api.deepseek.com"},
        allow_custom=ALLOW_CUSTOM_AI_ENDPOINT,
    )
    return DEEPSEEK_API_KEY, base_url


def get_weibo_chat_url(group_id: str | None = None) -> str:
    """Build a chat URL restricted to Weibo's official HTTPS endpoint."""
    effective_group_id = (group_id if group_id is not None else WEIBO_GROUP_ID).strip()
    if not re.fullmatch(r"-?\d{1,30}", effective_group_id):
        raise ValueError("WEIBO_GROUP_ID 必须是最多 30 位的数字 ID")
    try:
        url = WEIBO_CHAT_URL.format(group_id=effective_group_id)
    except (KeyError, ValueError) as exc:
        raise ValueError("WEIBO_CHAT_URL 必须包含有效的 {group_id} 占位符") from exc

    parsed = urlparse(url)
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").lower().rstrip(".") != "api.weibo.com"
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.path.rstrip("/") != "/chat"
        or f"to_uid={effective_group_id}" not in parsed.fragment
    ):
        raise ValueError(
            "WEIBO_CHAT_URL 必须指向 https://api.weibo.com/chat/ 并包含目标群 ID"
        )
    return url


def validate_weibo_settings() -> None:
    require_settings("WEIBO_GROUP_ID", "WEIBO_GROUP_NAME")
    get_weibo_chat_url()


def initialize_config(force: bool = False) -> Path:
    """在用户目录创建不含真实凭据的配置模板。"""
    APP_HOME.mkdir(parents=True, exist_ok=True)
    if CONFIG_PATH.exists() and not force:
        return CONFIG_PATH

    example = PROJECT_ROOT / ".env.example"
    if example.exists():
        content = example.read_text(encoding="utf-8")
    else:
        content = (
            "DEEPSEEK_API_KEY=\n"
            "DEEPSEEK_BASE_URL=https://api.deepseek.com\n"
            "WEIBO_GROUP_ID=\n"
            "WEIBO_GROUP_NAME=\n"
            "SELF_USER_ID=\n"
            "SELF_DISPLAY_NAME=\n"
        )
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(content, encoding="utf-8")
    return CONFIG_PATH
