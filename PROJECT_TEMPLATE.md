# PROJECT_TEMPLATE.md — 聊天监控+AI分析项目通用开发模板

> 从「微博群聊自动抓取与 AI 总结回怼系统」提炼的通用项目模板。
> 将平台相关的登录/抓取替换后，即可适配任何聊天平台（微信、钉钉、Telegram、Discord 等）。

---

## 1. 项目通用结构

```
new_chat_project/
├── main.py                     # CLI 入口（argparse 子命令）
├── config.py                   # [通用] 配置管理（.env 加载 + 校验）
├── requirements.txt            # [通用] Python 依赖清单
├── .env.example                # 配置模板（含注释说明）
├── .gitignore
│
├── crawler/                    # [平台相关 ★ 需要修改]
│   ├── __init__.py
│   ├── platform_login.py       # 登录 + Cookie/Token 持久化
│   └── chat_crawler.py         # 消息抓取 + 反检测 + 去重
│
├── ai/                         # [通用 ✓ 可直接复用]
│   ├── __init__.py
│   ├── summarizer.py           # AI 群聊总结生成
│   ├── comeback.py             # AI 多风格回怼生成
│   └── auto_reply.py           # 自动检测+回怼流水线（可选）
│
├── database/                   # [通用 ✓ 可直接复用]
│   ├── __init__.py
│   └── db_manager.py           # SQLite CRUD + 备份 + 查询
│
├── scheduler/                  # [通用 ✓ 可直接复用]
│   ├── __init__.py
│   └── task_scheduler.py       # APScheduler 定时任务管理
│
├── notifier/                   # [通用 ✓ 可直接复用]
│   ├── __init__.py
│   └── notifier.py             # Webhook 通知推送
│
├── utils/                      # [通用 ✓ 可直接复用]
│   ├── __init__.py
│   ├── logger.py               # 日志系统（控制台+文件轮转）
│   └── helpers.py              # 通用工具函数
│
├── data/                       # 运行时数据目录（自动创建）
│   ├── cookies/                # 登录凭证持久化
│   ├── backups/                # 数据库每日备份
│   ├── summaries/              # AI 总结 .md 文件
│   └── project.db              # SQLite 数据库
│
└── logs/                       # 日志文件（按天轮转）
    └── monitor.log
```

### 模块分类标注

| 模块 | 分类 | 说明 |
|---|---|---|
| `config.py` | 通用 | 任何项目都需要 .env 配置管理 |
| `utils/logger.py` | 通用 | 日志格式可自定义，架构不变 |
| `utils/helpers.py` | 通用 | 随机延迟、UA 轮转、文件工具 |
| `database/db_manager.py` | 通用 | SQLite schema 固定，接口通用 |
| `ai/summarizer.py` | 通用 | 替换 system prompt 即可适配新场景 |
| `ai/comeback.py` | 通用 | 替换 system prompt 即可适配新场景 |
| `ai/auto_reply.py` | 通用 | 检测 prompt + 风格 prompt 改为新平台语境 |
| `scheduler/task_scheduler.py` | 通用 | 完全通用，仅配置间隔 |
| `notifier/notifier.py` | 通用 | 钉钉/企微 Webhook 格式通用 |
| `crawler/platform_login.py` | **平台相关 ★** | 登录方式因平台而异 |
| `crawler/chat_crawler.py` | **平台相关 ★** | DOM 选择器、消息格式因平台而异 |
| `main.py` | **平台相关 ★** | CLI 参数可复用，但子命令实现需修改 |

---

## 2. 通用模块清单

### 2.1 config.py — 配置管理

**核心功能：**
- 通过 `python-dotenv` 从 `.env` 文件加载配置
- `_require(key)` — 获取必填配置项，缺失时抛出 `EnvironmentError`
- `_optional(key, default)` — 获取可选配置项，支持默认值

**导出的配置项（模板）：**

| 配置项 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `API_KEY` | str | 是 | AI API 密钥 |
| `API_BASE_URL` | str | 是 | AI API 地址 |
| `CHAT_GROUP_ID` | str | 是 | 目标群聊 ID |
| `CHAT_GROUP_NAME` | str | 是 | 目标群聊名称 |
| `CRAWL_INTERVAL_SECONDS` | int | 否(30) | 抓取间隔 |
| `SUMMARY_INTERVAL_MINUTES` | int | 否(60) | 总结间隔 |
| `DATABASE_PATH` | str | 否 | 数据库文件路径 |
| `LOG_LEVEL` | str | 否(INFO) | 日志级别 |
| `WEBHOOK_URL` | str | 否 | 通知推送 Webhook |
| `COOKIE_DIR` / `BACKUP_DIR` / `SUMMARY_DIR` / `LOG_DIR` | str | 否 | 各数据目录路径 |

**依赖：** `python-dotenv`

---

### 2.2 database/db_manager.py — 数据库管理

**Schema（两张表）：**

```sql
-- messages: 聊天消息主表
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,          -- 群聊标识
    sender_id TEXT NOT NULL,         -- 发送人标识（哈希值）
    sender_name TEXT NOT NULL,       -- 发送人显示名
    content TEXT NOT NULL,           -- 消息正文
    send_time TEXT NOT NULL,         -- 发送时间 YYYY-MM-DD HH:MM:SS
    is_processed INTEGER DEFAULT 0,  -- 是否已处理（用于去重/标记）
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- summaries: AI 总结记录
CREATE TABLE summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    summary_text TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

**核心接口：**

| 方法 | 说明 | 返回值 |
|---|---|---|
| `DatabaseManager(db_path)` | 初始化数据库，自动建表 | — |
| `insert_message(group_id, sender_id, sender_name, content, send_time)` | 插入消息（自动去重） | `int \| None` |
| `message_exists(group_id, sender_id, content, send_time)` | 检查消息是否存在 | `bool` |
| `get_unprocessed_messages(group_id, start_time, end_time)` | 获取未处理消息 | `list[dict]` |
| `mark_processed(message_ids)` | 标记消息为已处理 | — |
| `query_messages(group_id, start_time, end_time, sender_name, limit)` | 查询历史消息 | `list[dict]` |
| `save_summary(group_id, start_time, end_time, summary_text)` | 保存总结 | `int` |
| `get_summaries(group_id, limit)` | 获取最近总结列表 | `list[dict]` |
| `backup_database()` | 备份数据库到 backups 目录 | `str` (路径) |

**去重策略：** `(group_id, sender_id, content, send_time)` 四元组精确匹配，已存在则跳过插入。

**使用规范：**
- `sender_id` 建议用 `str(abs(hash(sender_name)) % 10**10)` 生成稳定哈希
- `send_time` 格式必须为 `YYYY-MM-DD HH:MM:SS`（不足补零）
- 连接使用 `PRAGMA journal_mode=WAL` 提升并发性能
- `row_factory = sqlite3.Row`，查询结果可直接 `dict(row)`

**依赖：** 无第三方依赖（仅标准库 `sqlite3`, `shutil`）

---

### 2.3 ai/summarizer.py — AI 群聊总结

**核心功能：**
- 从数据库获取指定时间范围的消息
- 构建聊天上下文文本（`[time] sender: content` 格式）
- 调用 AI API 生成结构化总结（主要话题 / 参与人员 / 关键观点 / 重要信息）
- 保存总结到数据库 + Markdown 文件

**核心接口：**

| 函数 | 说明 |
|---|---|
| `generate_summary(db, start_time, end_time, save_to_file)` | 按时间范围生成总结 |
| `generate_summary_by_range(db, range_type)` | 按预设范围生成（today/yesterday/3h） |
| `build_chat_context(messages, max_messages)` | 将消息列表转为 AI 可读文本 |

**API 调用模式：**
```python
client = OpenAI(api_key=API_KEY, base_url=API_BASE_URL)
response = client.chat.completions.create(
    model="deepseek-chat",  # 替换为你的模型
    messages=[...],
    temperature=0.7,
    max_tokens=2048,
)
```

**重试策略：** 3 次重试，指数退避（2s → 4s → 8s）

**适配要点：**
- 将 `SUMMARY_SYSTEM_PROMPT` 替换为新场景的总结要求
- 将 `WEIBO_GROUP_ID` 替换为你的群聊标识
- 如果 AI 模型不是 DeepSeek，修改 `model` 参数

**依赖：** `openai`

---

### 2.4 ai/comeback.py — AI 多风格回怼

**核心功能：**
- 根据目标消息 ID 获取上下文
- 按指定风格生成回怼言论
- 4 种内置风格：`sharp` / `sarcastic` / `humorous` / `rational`

**核心接口：**

| 函数 | 说明 |
|---|---|
| `generate_comeback(target_msg_id, style, db)` | 针对指定消息 ID 生成回怼 |

**风格扩展方法：**
在 `STYLE_PROMPTS` 字典中添加新的 key：
```python
STYLE_PROMPTS["new_style"] = "你的 system prompt 描述"
```

**适配要点：**
- 替换风格 prompt 以适配新平台的语境
- 修改 `context_count` 参数控制上下文窗口大小

**依赖：** `openai`

---

### 2.5 ai/auto_reply.py — 自动检测+回怼流水线

**核心功能：**
1. 判断消息是否需要回怼（调用 AI 检测）
2. 模仿指定用户的风格生成回怼
3. 完整的 `detect → generate` 流水线

**核心接口：**

| 函数 | 说明 | 返回值 |
|---|---|---|
| `should_reply(message)` | 判断单条消息是否需要回怼 | `(bool, str)` |
| `generate_user_style_comeback(target_msg, context_msgs)` | 按用户风格生成回怼 | `str` |
| `auto_reply_pipeline(msg, sender, context)` | 完整流水线（检测+生成） | `dict` |

**适配要点：**
- 修改 `DETECT_PROMPT` 以匹配新场景的攻击性言论特征
- 修改 `USER_STYLE_PROMPT` 以模仿新用户的说话风格
- 如果不需自动回怼功能，此模块可删除

**依赖：** `openai`

---

### 2.6 scheduler/task_scheduler.py — 定时任务调度

**核心功能：**
- 基于 APScheduler `BackgroundScheduler` 管理定时任务
- 3 个标准任务：抓取（interval）、总结（interval）、备份（cron）

**核心接口：**

| 方法 | 说明 |
|---|---|
| `TaskScheduler()` | 创建调度器（时区 Asia/Shanghai） |
| `register_crawl_job(func)` | 注册抓取回调 |
| `register_summary_job(func)` | 注册总结回调 |
| `register_backup_job(func)` | 注册备份回调 |
| `start()` | 启动所有任务 |
| `stop()` | 停止所有任务 |
| `is_running()` | 查询调度器状态 |

**任务配置：**

| 任务 | 触发器 | 默认间隔 | 配置项 |
|---|---|---|---|
| 抓取 | `IntervalTrigger` | 30 秒 | `CRAWL_INTERVAL_SECONDS` |
| 总结 | `IntervalTrigger` | 60 分钟 | `SUMMARY_INTERVAL_MINUTES` |
| 备份 | `CronTrigger` | 每天 3:00 AM | — |

**注意事项：**
- 调度器在后台线程中执行任务，需处理 Playwright Sync API 与事件循环的兼容性
- 每个任务回调内部必须 `try/except` 捕获所有异常，避免单个任务失败导致调度器停止

**依赖：** `apscheduler`

---

### 2.7 notifier/notifier.py — 通知推送

**核心功能：**
- 通过 Webhook 将消息推送到钉钉/企业微信机器人
- 支持 Markdown 格式消息
- 自动截断超长内容（2000 字符限制）

**核心接口：**

| 函数 | 说明 |
|---|---|
| `send_notification(text, title)` | 发送 Markdown 通知 |
| `send_summary_notification(summary_text)` | 发送总结通知（含截断处理） |

**适配要点：**
- 如目标平台不是钉钉/企微，修改 `payload` 格式即可
- 未配置 `WEBHOOK_URL` 时自动跳过（不报错）

**依赖：** `requests`

---

### 2.8 utils/logger.py — 日志系统

**核心功能：**
- 双输出：控制台 + 文件
- 文件按天轮转（保留 30 天）
- 统一格式：`[时间][级别][模块名] 消息`

**核心接口：**

| 函数 | 说明 |
|---|---|
| `setup_logger(name)` | 创建/获取 Logger 实例（单例模式） |

**使用方式：**
```python
from utils.logger import setup_logger
logger = setup_logger()
logger.info("xxx")
logger.error("xxx: %s", error)
```

**依赖：** 标准库 `logging`

---

### 2.9 utils/helpers.py — 通用工具

**核心接口：**

| 函数 | 说明 |
|---|---|
| `random_delay(min_s, max_s)` | 随机等待（默认 1-3 秒） |
| `random_user_agent()` | 返回随机 UA 字符串 |
| `ensure_dir(path)` | 确保目录存在 |
| `sanitize_filename(name)` | 清理文件名中的特殊字符 |
| `now_str()` | 当前时间字符串 `YYYY-MM-DD HH:MM:SS` |
| `timestamp_str()` | 时间戳字符串 `YYYYMMDD_HHMMSS` |

**依赖：** 标准库 `os`, `random`, `time`, `re`

---

## 3. 代码规范与风格

### 3.1 文件结构规范

- 每个 Python 文件开头一行简短描述（docstring）
- `__init__.py` 可为空，仅用于包声明
- import 顺序：标准库 → 第三方库 → 项目内部模块，每组之间空行分隔

### 3.2 函数/方法规范

- **类型注解：** 所有函数必须标注参数和返回值类型
- **Docstring：** 使用 Google 风格（`Args:` / `Returns:` / `Raises:`），中文描述
- **命名：**
  - 公开函数：`snake_case`（如 `generate_summary`）
  - 私有方法：`_leading_underscore`（如 `_parse_messages`）
  - 类名：`PascalCase`（如 `DatabaseManager`）
  - 常量：`UPPER_SNAKE_CASE`（如 `MAX_RETRIES`）
- **单文件长度：** 每个模块文件控制在 200-500 行，职责单一

### 3.3 错误处理规范

```python
# API 调用：固定重试次数 + 指数退避
for attempt in range(MAX_RETRIES):
    try:
        ...
    except Exception as e:
        delay = RETRY_BASE_DELAY ** (attempt + 1)
        logger.warning("重试 %d/%d: %s", attempt + 1, MAX_RETRIES, e)
        time.sleep(delay)
raise RuntimeError(f"已重试 {MAX_RETRIES} 次")

# 定时任务回调：必须吞掉所有异常
def job_callback():
    try:
        ...
    except Exception as e:
        logger.error("任务失败: %s", e)

# 浏览器操作：try/finally 确保资源释放
try:
    browser = ...
except Exception as e:
    logger.error("xxx: %s", e)
finally:
    browser.close()
```

### 3.4 日志规范

```python
logger.info("操作描述: %s", detail)     # 关键步骤
logger.warning("警告: %s", reason)      # 需关注但非致命
logger.error("失败: %s", error)         # 异常但系统继续
logger.debug("调试信息: %s", data)      # 仅开发时有用
```

### 3.5 注释规范

- **不写**「这段代码做了什么」—— 函数名应该自解释
- **只写**「为什么这样做」—— 非显而易见的业务逻辑、反爬策略、边界处理
- **禁止** 多行 docstring 段落、TODO 注释、作者标注

### 3.6 通用依赖清单 (requirements.txt)

```
playwright>=1.40.0          # 浏览器自动化（平台相关）
apscheduler>=3.10.0          # 定时任务调度
requests>=2.31.0             # HTTP 请求（通知推送）
openai>=1.6.0                # AI API 调用（兼容 DeepSeek/OpenAI）
python-dotenv>=1.0.0         # .env 配置加载
```

### 3.7 通用配置项清单 (.env.example)

```ini
# ===== AI API 配置（必填）=====
API_KEY=sk-your-key-here
API_BASE_URL=https://api.deepseek.com

# ===== 聊天平台配置（必填）=====
CHAT_GROUP_ID=your_group_id
CHAT_GROUP_NAME=your_group_name
CHAT_URL=https://example.com/chat/{group_id}

# ===== 定时任务配置（可选）=====
SUMMARY_INTERVAL_MINUTES=60
CRAWL_INTERVAL_SECONDS=30

# ===== 数据库与日志（可选）=====
DATABASE_PATH=data/project.db
LOG_LEVEL=INFO

# ===== 通知推送（可选）=====
# WEBHOOK_URL=https://hooks.example.com/webhook
```

---

## 4. 新任务开发流程

### 4.1 快速启动（4 步法）

#### Step 1：复制通用模块

```bash
# 创建新项目目录
mkdir my_chat_bot && cd my_chat_bot

# 从本模板复制所有通用模块（无需修改）
cp -r ../auto_comment/config.py .
cp -r ../auto_comment/database/ .
cp -r ../auto_comment/ai/ .
cp -r ../auto_comment/scheduler/ .
cp -r ../auto_comment/notifier/ .
cp -r ../auto_comment/utils/ .
cp ../auto_comment/requirements.txt .
cp ../auto_comment/.env.example .
cp ../auto_comment/.gitignore .
```

#### Step 2：修改平台相关模块

**只需创建/修改 3 个文件：**

**（A）`crawler/platform_login.py` — 实现登录逻辑**

需要实现的函数：
```python
def login() -> list[dict]:
    """执行登录，返回凭证（Cookie/dict/Token 等）"""
    ...

def get_credentials() -> list[dict]:
    """获取有效凭证，优先使用缓存，失效则重新登录"""
    ...

def save_credentials(credentials) -> None:
    """保存凭证到本地文件"""
    ...

def load_credentials() -> list[dict] | None:
    """从本地文件加载凭证，不存在返回 None"""
    ...
```

实现模式（以 Playwright + Cookie 为例）：
1. 打开目标平台登录页
2. 等待用户手动扫码/输入密码
3. 检测登录成功标志（URL 跳转 / 特定元素出现）
4. 获取 Cookie/Token 并保存为 JSON
5. 超时处理（建议 180 秒）

**（B）`crawler/chat_crawler.py` — 实现消息抓取**

需要实现的类/函数：
```python
class ChatCrawler:
    def __init__(self, group_name, group_id, db):
        ...
    def _launch_browser(self) -> None:
        """启动浏览器 + 注入凭证"""
        ...
    def _navigate_to_chat(self) -> bool:
        """导航到目标群聊页面"""
        ...
    def _parse_messages(self) -> list[ParsedMessage]:
        """解析页面 DOM，返回消息列表"""
        ...
    def crawl_once(self) -> int:
        """执行一次抓取，返回新消息数"""
        ...
    def _close_browser(self) -> None:
        """关闭浏览器 + 清理 Playwright 实例（必须调用 .stop()）"""
        ...

def crawl_single_round(db=None) -> int:
    """独立抓取函数（供调度器调用）"""
    ...
```

关键数据结构：
```python
@dataclass
class ParsedMessage:
    msg_id: str           # 消息唯一 ID（用于去重）
    sender_id: str        # 发送人标识（稳定哈希）
    sender_name: str      # 发送人显示名
    content: str          # 消息正文
    send_time: str        # 发送时间（YYYY-MM-DD HH:MM:SS）
    avatar_url: str = ""  # 头像 URL（可选）
```

实现要点：
- 使用 `page.query_selector_all()`（返回 ElementHandle，有 `.query_selector()`）而非 `page.locator().all()`（返回 Locator，无子查询）
- 时间格式统一为 `YYYY-MM-DD HH:MM:SS`
- 去重交给 `DatabaseManager.insert_message()` 处理
- `sync_playwright().start()` 返回的 playwright 实例必须调用 `.stop()` 彻底清理
- 如果调度器使用多线程，每次调用 Playwright 前需 `asyncio.set_event_loop(asyncio.new_event_loop())`

**（C）`main.py` — 替换群聊 ID 引用 + 调整 CLI**

将 `WEIBO_GROUP_ID` / `WEIBO_GROUP_NAME` 全部替换为新平台的对应常量即可。
CLI 子命令结构（login/run/summary/comeback/query/backup）可原样复用。

#### Step 3：配置 .env

```bash
cp .env.example .env
# 填入新平台的配置：API_KEY, CHAT_GROUP_ID, CHAT_GROUP_NAME 等
```

#### Step 4：安装依赖并运行

```bash
pip install -r requirements.txt
playwright install chromium                    # 如果使用 Playwright
python main.py login                           # 首次登录
python main.py run                             # 启动监控
python main.py run --auto-reply                # 启动监控+自动回怼
```

### 4.2 适配检查清单

| 检查项 | 说明 |
|---|---|
| [ ] 新平台登录 | `crawler/platform_login.py` 已实现，Cookie/Token 能持久化 |
| [ ] 新平台抓取 | `crawler/chat_crawler.py` 能正确解析 DOM 并写入数据库 |
| [ ] 消息时间格式 | 所有时间均为 `YYYY-MM-DD HH:MM:SS` 格式 |
| [ ] 去重验证 | 同一消息不会重复插入数据库 |
| [ ] AI 总结 prompt | `ai/summarizer.py` 的 `SUMMARY_SYSTEM_PROMPT` 已适配 |
| [ ] AI 回怼 prompt | `ai/comeback.py` 的 `STYLE_PROMPTS` 和 `ai/auto_reply.py` 的 prompt 已适配 |
| [ ] .env 配置 | `.env` 中所有必填项已填入，`.env.example` 已更新为模板 |
| [ ] 通知推送 | `notifier/notifier.py` 的 Webhook 格式匹配目标平台（可选） |
| [ ] 反检测策略 | UA 池、随机延迟、headless 参数已按新平台调整 |
| [ ] Playwright 清理 | 所有 `sync_playwright().start()` 都有对应的 `.stop()` |
| [ ] 调度器兼容 | 调度器线程中正确处理 asyncio 事件循环 |

### 4.3 常见适配场景

| 场景 | 需修改的文件 | 工作量 |
|---|---|---|
| 换个群聊 | `.env` 中的 `CHAT_GROUP_ID` | 1 分钟 |
| 换 AI 模型（如 GPT-4） | `config.py` + ai 模块中 `model` 参数 | 5 分钟 |
| 换聊天平台（如 Telegram） | `crawler/` + `main.py` + `.env` | 2-4 小时 |
| 换通知平台（如飞书） | `notifier/notifier.py` 的 payload 格式 | 30 分钟 |
| 增加新的 AI 功能 | 在 `ai/` 下新增模块，复用 `_create_client()` 模式 | 30 分钟 |
| 增加新的定时任务 | 在 `TaskScheduler` 中注册新 job | 10 分钟 |

---

## 5. 项目架构数据流

```
[聊天平台] --抓取--> [Chat Crawler] --新消息--> [SQLite DB]
                                                    │
                        [APScheduler 触发]            │
                              │                      │
                    ┌─────────┼─────────┐            │
                    │         │         │            │
              [AI 总结]  [AI 回怼]  [数据库备份]      │
                    │         │         │            │
                    │    [发送到群聊]    │            │
                    │         │         │            │
              [Markdown]  [群聊消息]  [.db 备份]     │
                    │                               │
              [可选: Webhook 通知]                    │
                                                    │
              [全部消息标记为 is_processed=1] <────────┘
```

---

*基于微博群聊监控项目 v1.0 提炼。更新日期：2026-05-13*
