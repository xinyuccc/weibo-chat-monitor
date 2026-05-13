"""
日志系统模块，支持控制台输出和按天轮转的文件日志。
"""
import logging
import os
from logging.handlers import TimedRotatingFileHandler
from config import LOG_LEVEL, LOG_DIR


def setup_logger(name: str = "weibo_monitor") -> logging.Logger:
    """
    创建并配置日志记录器。

    Args:
        name: 日志记录器名称

    Returns:
        配置完成的 Logger 实例
    """
    os.makedirs(LOG_DIR, exist_ok=True)

    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, LOG_LEVEL.upper(), logging.INFO))

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "[%(asctime)s][%(levelname)s][%(module)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # 控制台输出
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # 文件输出（每天轮转）
    file_handler = TimedRotatingFileHandler(
        os.path.join(LOG_DIR, "monitor.log"),
        when="midnight",
        interval=1,
        backupCount=30,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger
