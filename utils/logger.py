"""
日志系统模块，支持控制台输出和按天轮转的文件日志。
"""
import logging
import os
import re
from logging.handlers import TimedRotatingFileHandler
from config import LOG_LEVEL, LOG_DIR, LOG_RETENTION_DAYS


_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)(authorization:\s*bearer\s+)[^\s]+"),
    re.compile(r"(?i)(access_token=)[^&\s]+"),
    re.compile(r"(?i)(secret=)[^&\s]+"),
)


class SensitiveDataFilter(logging.Filter):
    """在任何 handler 写出前遮盖常见凭据格式。"""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        for pattern in _SECRET_PATTERNS:
            if pattern.groups:
                message = pattern.sub(r"\1[REDACTED]", message)
            else:
                message = pattern.sub("[REDACTED]", message)
        record.msg = message
        record.args = ()
        return True


def setup_logger(name: str = "weibo_monitor") -> logging.Logger:
    """
    创建并配置日志记录器。

    Args:
        name: 日志记录器名称

    Returns:
        配置完成的 Logger 实例
    """
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, LOG_LEVEL.upper(), logging.INFO))
    logger.propagate = False

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "[%(asctime)s][%(levelname)s][%(module)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # 控制台输出
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(SensitiveDataFilter())
    logger.addHandler(console_handler)

    # help/status 在受限环境也必须可用；文件目录不可写时安全降级到控制台。
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            os.path.join(LOG_DIR, "monitor.log"),
            when="midnight",
            interval=1,
            backupCount=LOG_RETENTION_DAYS,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(SensitiveDataFilter())
        logger.addHandler(file_handler)
    except OSError:
        # 受限沙箱、只读介质和 --help/status 场景允许仅使用控制台。
        pass

    return logger
