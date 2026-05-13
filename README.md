# 微博群聊自动抓取与 AI 总结回怼系统

自动监控微博网页版群聊，抓取新消息存入本地 SQLite 数据库，并通过 DeepSeek API 定时生成群聊总结和多风格回怼言论。

## 功能概览

- **自动登录**：Playwright 无头浏览器 + 扫码登录，Cookie 持久化，一次登录长期有效
- **实时监控**：定时抓取指定微博群聊的新消息，智能去重，反爬保护
- **数据存储**：SQLite 本地数据库，支持按时间/发送人查询，每日自动备份
- **AI 总结**：每小时自动总结群聊话题、参与者、关键观点，输出 Markdown 文件
- **AI 回怼**：四种风格（犀利/阴阳怪气/幽默/理性反驳），针对单条消息智能生成
- **通知推送**：可选钉钉/企业微信机器人 Webhook 推送总结

## 环境要求

- Python 3.10+
- Playwright 浏览器（Chromium）

## 安装步骤

### 1. 克隆项目

```bash
cd auto_comment
```

### 2. 安装 Python 依赖

```bash
pip install -r requirements.txt
```

### 3. 安装 Playwright 浏览器

```bash
playwright install chromium
```

### 4. 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env` 文件，填入你的配置：

```ini
# DeepSeek API 配置（必填）
DEEPSEEK_API_KEY=sk-your-api-key-here
DEEPSEEK_BASE_URL=https://api.deepseek.com/v1

# 微博群聊 ID（必填）
WEIBO_GROUP_ID=your_group_id_here

# 定时任务间隔（可选，默认值如下）
SUMMARY_INTERVAL_MINUTES=60
CRAWL_INTERVAL_SECONDS=30

# 可选：通知推送
# WEBHOOK_URL=https://hooks.example.com/your-webhook-url
```

### 5. 登录微博

```bash
python main.py login
```

执行后会打开浏览器窗口显示微博登录页，用手机微博扫码即可完成登录。Cookie 会自动保存，后续无需重复登录。

## 使用方法

### 启动持续监控

```bash
python main.py run
```

启动后会在后台定时抓取群聊消息，并按配置的间隔自动生成 AI 总结。

### 手动生成总结

```bash
# 今日总结
python main.py summary --range today

# 昨日总结
python main.py summary --range yesterday

# 最近 3 小时总结
python main.py summary --range 3h

# 同时推送通知
python main.py summary --range today --notify
```

### 生成回怼

```bash
# 对消息 ID 为 5 的消息生成犀利型回怼
python main.py comeback --msg-id 5 --style sharp

# 幽默风格
python main.py comeback --msg-id 5 --style humorous

# 阴阳怪气
python main.py comeback --msg-id 5 --style sarcastic

# 理性反驳
python main.py comeback --msg-id 5 --style rational
```

### 查询历史消息

```bash
# 查询指定发送人的消息
python main.py query --sender 张三

# 按时间范围查询
python main.py query --from "2026-05-13 10:00:00" --to "2026-05-13 12:00:00"

# 限制返回条数
python main.py query --sender 李四 --limit 100
```

### 手动备份数据库

```bash
python main.py backup
```

## 如何获取微博群聊 ID

1. 在网页版微博中打开群聊页面
2. 查看浏览器地址栏 URL
3. URL 中的数字即为群聊 ID（如 `https://weibo.com/chat/group/123456` 中的 `123456`）
4. 将该 ID 填入 `.env` 文件的 `WEIBO_GROUP_ID`

## 项目结构

```
auto_comment/
├── main.py                  # 程序入口
├── config.py                # 配置管理
├── database/db_manager.py   # 数据库操作
├── crawler/
│   ├── weibo_login.py       # 微博登录
│   └── chat_crawler.py      # 消息抓取
├── ai/
│   ├── summarizer.py        # AI 总结
│   └── comeback.py          # AI 回怼
├── scheduler/
│   └── task_scheduler.py    # 定时任务
├── notifier/
│   └── notifier.py          # 通知推送
├── utils/
│   ├── logger.py            # 日志系统
│   └── helpers.py           # 工具函数
├── data/                    # 运行时数据
│   ├── cookies/             # 登录 Cookie
│   ├── backups/             # 数据库备份
│   └── summaries/           # 总结 Markdown
└── logs/                    # 日志文件
```

## 常见问题

### Q: 登录后提示 Cookie 失效？

Cookie 有效期通常为一周左右。失效后重新执行 `python main.py login` 即可。

### Q: 抓取不到消息？

1. 确认群聊 ID 正确
2. 确认该群聊中有新消息
3. 微博页面结构可能已更新，查看 `logs/monitor.log` 了解详细错误
4. 尝试在 `chat_crawler.py` 中调整 `MESSAGE_SELECTORS` 选择器

### Q: API 调用失败？

1. 确认 `.env` 中 `DEEPSEEK_API_KEY` 正确
2. 确认 DeepSeek 账户余额充足
3. 系统会自动重试 3 次，查看日志确认是否全部失败

### Q: 如何修改总结的定时间隔？

修改 `.env` 中的 `SUMMARY_INTERVAL_MINUTES` 值（单位为分钟）。

### Q: 数据库文件在哪？

默认在 `data/weibo_chat.db`，可通过 `.env` 中的 `DATABASE_PATH` 自定义路径。
