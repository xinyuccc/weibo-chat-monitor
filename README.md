# 微博群聊监控与安全 AI 助手

使用 Playwright 抓取指定微博群聊，将消息保存到本机 SQLite，并按需调用 DeepSeek 生成总结或回复草稿。项目默认不会自动发送回复；所有可变数据均放在用户数据目录，不写入源码或安装目录。

## 隐私边界

- 当前仓库不应包含真实 API Key、Webhook、Cookie、群 ID、聊天记录、数据库、日志或个人风格画像。
- Windows Cookie 使用当前用户的 DPAPI 加密，无法直接复制到其他账户使用。
- `config.env` 中的 API Key 和 Webhook 仍是本机明文配置，不受 DPAPI 保护；不要放入 OneDrive、共享目录或任何会自动同步/备份的位置，并限制 Windows 账户访问。
- 总结和回复功能会把所选群聊内容、发送者名称和附近上下文发送给配置的 AI 服务。
- Webhook 通知会把生成的总结发送到钉钉或企业微信；默认关闭。
- 数据库、总结和备份仍包含私密聊天内容。默认位于 `%LOCALAPPDATA%\WeiboChatMonitor`，不应放入 OneDrive、共享目录或安装包。
- 自动发送具有账号、关系和平台风控风险，只应在明确知情并完成目标群与本人 UID 配置后使用。

## 安装源码版

要求 Windows 10/11、Python 3.10+；推荐 Python 3.12。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

创建外部配置模板：

```powershell
.\.venv\Scripts\python.exe main.py init
```

编辑 `%LOCALAPPDATA%\WeiboChatMonitor\config.env`。源码开发时也可以复制 `.env.example` 为仓库根目录的 `.env`；这两个文件均不得提交。

最低配置：

```ini
DEEPSEEK_API_KEY=sk-your-api-key-here
DEEPSEEK_BASE_URL=https://api.deepseek.com
WEIBO_GROUP_ID=your_group_id_here
WEIBO_GROUP_NAME=your_exact_group_name_here
SELF_USER_ID=your_weibo_uid_here
```

`SELF_USER_ID` 只在自动发送时强制要求，用于防止机器人回复自己的消息。

## 使用

```powershell
# 只检查文件/运行状态，不显示配置值
python main.py status

# 离线验证 DPAPI、SQLite 和打包的 Chromium
python main.py doctor

# 扫码登录；Cookie 会使用 DPAPI 加密保存
python main.py login

# 默认只监控并写入本地数据库；不调用 AI、不发 Webhook
python main.py run

# 显式启用每小时 AI 总结；结果只写数据库，不发 Webhook
python main.py run --summary

# 再次显式允许把总结发送到已配置 Webhook
python main.py run --summary --notify

# 显式把本轮新消息交给 AI 生成草稿并显示在控制台，不发送
python main.py run --auto-reply

# 高风险：生成并自动发送；首次抓取只建立历史基线，不会回复历史消息
python main.py run --auto-reply --auto-send
```

手动操作：

```powershell
python main.py summary --range today
python main.py summary --range 3h --notify
# 只有显式指定时才额外保存本地 Markdown
python main.py summary --range today --save-file
python main.py comeback --msg-id 5 --style rational
python main.py comeback --msg-id 5 --style rational --send
python main.py query --sender 张三 --limit 20
python main.py backup

# 显式删除数据库中 30 天以前的消息和总结
python main.py purge --days 30 --confirm DELETE
```

所有发送动作都会要求侧栏中存在唯一、精确匹配的群名；找不到或存在重名时安全失败。程序只在输入框发送后被确认清空时报告提交成功，但这不等同于微博服务器最终送达回执。

## 数据安全改进

- 将微博原始消息 ID 持久化并建立唯一索引，避免重启后重复抓取。
- `summary_processed` 与 `reply_processed` 分离，两个任务不会互相吞消息。
- 支持常见的今天、昨天、日期和 Unix 时间戳，避免历史消息被标成今天。
- 使用 SQLite Backup API 合并 WAL 中的已提交数据；默认保留 14 份备份。
- 默认保留数据库记录 30 天；定时维护会先备份再清理，可在配置中调整。
- AI 输入使用 JSON 和明确的不可信数据边界；格式异常时自动回复判断安全失败。
- 自动发送前会拒绝链接、@、手机号、身份证号、长数字串和常见密钥形态；这只能降低风险，不能替代人工确认。
- Webhook 默认只允许钉钉和企业微信官方 HTTPS 主机，不跟随重定向。

## 构建 Windows EXE

项目提供 PyInstaller `onedir + console` 构建。构建脚本安装与 Playwright 版本匹配的 Chromium，删除 Playwright 的构建机链接元数据，并扫描配置、Cookie、数据库、日志、真实密钥形态和构建用户绝对路径；发现任一项即失败。

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_windows.ps1
```

产物位于 `dist\WeiboChatMonitor\WeiboChatMonitor.exe`。Chromium 会显著增加体积；首版不使用 `onefile`，避免每次启动解压整个浏览器。

## Codex Skill

`skills/operate-weibo-chat-monitor` 是安全控制层，只调用本地源码或 EXE：

- 默认只做 `status`；
- 不读取、搜索或输出 API Key、Webhook、Cookie 和浏览器数据；
- AI 外传、写文件、单次发送和无人值守自动发送分别要求独立确认；
- `-AutoReply` 只生成草稿；只有再加 `-AutoSend` 才允许自动发送。

安装时复制整个 `operate-weibo-chat-monitor` 文件夹到个人 Codex skills 目录。Skill 不承担 24/7 常驻运行，长期监控仍由 EXE 或 Windows 任务计划负责。

## 验证

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m compileall -q ai crawler database notifier scheduler utils main.py config.py tests
```

微博网页 DOM 可能变化。发送或长期运行前，应先用专用测试群验证选择器、登录状态和目标群校验。
