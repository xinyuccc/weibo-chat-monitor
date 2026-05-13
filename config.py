"""
配置管理模块，从 .env 文件和环境变量加载所有配置项。
"""
import os
from dotenv import load_dotenv

load_dotenv()


def _require(key: str) -> str:
    """获取必需的环境变量，不存在则抛出异常。"""
    value = os.getenv(key)
    if value is None:
        raise EnvironmentError(f"缺少必需的环境变量: {key}，请在 .env 文件中配置")
    return value


def _optional(key: str, default: str = "") -> str:
    """获取可选的环境变量。"""
    return os.getenv(key, default)


# DeepSeek API
DEEPSEEK_API_KEY = _require("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = _require("DEEPSEEK_BASE_URL")

# 微博配置
WEIBO_GROUP_ID = _require("WEIBO_GROUP_ID")
WEIBO_GROUP_NAME = _require("WEIBO_GROUP_NAME")
WEIBO_CHAT_URL = _optional(
    "WEIBO_CHAT_URL",
    "https://api.weibo.com/chat/#/chat?to_uid={group_id}"
)

# 定时任务
SUMMARY_INTERVAL_MINUTES = int(_optional("SUMMARY_INTERVAL_MINUTES", "60"))
CRAWL_INTERVAL_SECONDS = int(_optional("CRAWL_INTERVAL_SECONDS", "30"))

# 数据库
DATABASE_PATH = _optional("DATABASE_PATH", "data/weibo_chat.db")

# 日志
LOG_LEVEL = _optional("LOG_LEVEL", "INFO")

# 通知
WEBHOOK_URL = _optional("WEBHOOK_URL", "")

# 目录
COOKIE_DIR = "data/cookies"
BACKUP_DIR = "data/backups"
SUMMARY_DIR = "data/summaries"
LOG_DIR = "logs"
