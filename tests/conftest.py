import os
import tempfile
from pathlib import Path


# 隔离所有测试产生的数据库、日志和 Cookie，不触碰用户真实 AppData。
TEST_HOME = Path(tempfile.mkdtemp(prefix="weibo-monitor-tests-"))
os.environ["WEIBO_MONITOR_HOME"] = str(TEST_HOME)
os.environ.pop("WEIBO_MONITOR_CONFIG", None)
os.environ.pop("DEEPSEEK_API_KEY", None)
