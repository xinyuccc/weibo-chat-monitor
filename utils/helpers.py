"""
通用工具函数。
"""
import os
import random
import time
import re


# 常用 User-Agent 列表
_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:120.0) Gecko/20100101 Firefox/120.0",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
]


def random_delay(min_s: float = 1.0, max_s: float = 3.0) -> None:
    """随机等待一段时间，模拟人类操作间隔。"""
    time.sleep(random.uniform(min_s, max_s))


def random_user_agent() -> str:
    """返回一个随机的 User-Agent 字符串。"""
    return random.choice(_USER_AGENTS)


def ensure_dir(path: str) -> None:
    """确保目录存在，不存在则创建。"""
    # ``os.path.dirname('file.db')`` 会返回空字符串；这种情况下文件位于
    # 当前目录，无需创建父目录。
    if path:
        os.makedirs(path, exist_ok=True)


def sanitize_filename(name: str) -> str:
    """将字符串转为安全的文件名（移除特殊字符）。"""
    return re.sub(r"[^\w\-_.]", "_", name)


def now_str() -> str:
    """返回当前时间的格式化字符串。"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


def timestamp_str() -> str:
    """返回适合文件名的当前时间戳字符串。"""
    return time.strftime("%Y%m%d_%H%M%S", time.localtime())
