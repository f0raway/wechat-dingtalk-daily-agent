# 微信 + 钉钉 Agent 自动写工作日报

[![tests](https://github.com/f0raway/wechat-dingtalk-daily-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/f0raway/wechat-dingtalk-daily-agent/actions/workflows/tests.yml)

这是一个用微信工作消息生成钉钉日报、并在本人确认后调用 GUI/CLI 提交的 Agent 项目。Windows 保留原有的进程取钥、离线解密和计划任务流程；macOS 支持通过 SQLCipher 只读微信 4.x 原库及 WAL，并使用 launchd 登录自启。测试范围与未验证项见 [VALIDATION.md](VALIDATION.md)。

- Windows 使用当前项目里的 `wechat_decrypt_core` 解密微信 4.x 数据库。
- macOS 复用 [macos-wechat-export](https://github.com/imlewc/macos-wechat-export) 的首次取钥结果，日报程序直接只读 `message_*.db`、`session.db`、`contact.db`，不再生成明文数据库副本。
- 结合 `profile.yaml` 里的个人画像，让 AI 生成钉钉日报草稿。
- 通过可配置命令把初稿发到 OpenClaw 微信渠道，等待你确认或提出修改意见。
- 确认后调用可配置的钉钉 CLI 命令发送日报。
- `daily-reporter daemon` 可长期后台运行，默认每个工作日 `17:29` 执行，时间可在 `config.yaml` 修改。
- `daily-reporter install-startup` 在 Windows 注册计划任务，在 macOS 注册当前用户的 LaunchAgent。

## Agent 自动日报流程

设置 `agent.enabled=true` 后，`daily-reporter daemon` 按国务院公布的放假和补班安排，在工作日执行下面的流程：

1. **17:25 初筛候选**：读取最近有更新的群聊和私聊，不按未读数过滤，已读会话也纳入。先只看每个会话的最新时间和摘要；熟悉工作会话、已有工作分类和包含任务/交付/客户反馈线索的会话优先。
2. **按需读取上下文**：摘要明确时读取该会话的跨天上下文；摘要无法判断主题时只读最近几条。明确进展进入工作台账，归属不清但有工作线索的事项只进入审阅区。
3. **关联跨天任务**：将新进展与已有工作台账按会话和任务相似度关联，保留首次和最新来源时间。私人/朋友/家人分类中的内容默认不直接写入工作台账。
4. **17:30 草稿与进度一起送达**：审阅消息同时包含可提交草稿、已扫描/未扫描会话和警告。五分钟内没扫完时会明确最后覆盖位置，草稿只基于已覆盖内容生成。
5. **本人确认后才提交**：每版草稿都有独立审批码和 SHA-256，只有回复 `确认 DR-xxxxxxxxxxxx` 才会保存最终稿并调用提交器。旧审批码和单独“确认”无效；反馈修改只重写正文，不重新扫描私人会话。

```yaml
agent:
  enabled: true
  scan_time: "17:25"
  review_time: "17:30"
  scan_timeout_minutes: 5
  candidate_lookback_hours: 24
  task_lookback_days: 7
  familiar_sessions: ["项目群名称或微信内部ID"]
  # false：全部候选初筛和归属判断在本机完成。
  # true：把选中的候选上下文发给配置的 OpenAI-compatible 服务辅助判断。
  use_ai_analysis: false
```

工作台账为 `runtime/agent/ledger.json`，只保存确认属于工作的任务摘要、工作会话和来源时间；`runtime/agent/review.md` 保存待确认事项，`runtime/agent/progress.json` 保存覆盖进度。它们都在 `.gitignore` 排除的 `runtime/` 下。可用 `daily-reporter agent-status` 查看进度。

### 钉钉 GUI / computer-use 提交

macOS 可使用 Accessibility 驱动，默认仍建议先保持 `dry_run=true` 验收：

```yaml
dingtalk:
  mode: "macos_gui"
  dry_run: true  # 完成目标标识配置和人工验收后再改为 false
  gui_app_name: "DingTalk"
  # 可填日志表单链接；为空时，先手动打开目标表单并聚焦正文编辑区。
  gui_report_url: ""
  gui_window_title_contains: "实际窗口标题片段"
  gui_organization_name: "实际组织名"
  gui_template_name: "实际日志模板名"
  gui_editor_identifier: "通过 dingtalk-gui-inspect 查看的编辑器标识"
  gui_submit_button_names: ["提交", "提交日志", "提交日报"]
```

给运行终端或 Agent 宿主开启“辅助功能”权限。先打开目标表单并聚焦正文，运行 `daily-reporter dingtalk-gui-inspect` 查看窗口标题和编辑器标识；该命令不读取或修改正文。真实提交必须同时验证窗口、组织、模板和编辑器，缺少配置会拒绝执行。

GUI 驱动只支持单个正文编辑区：已有值无法读取或已有其他草稿时不会 Select All/Delete，填入后逐字读回校验，再查找提交按钮。操作日志在 `runtime/dingtalk/gui-operations.json`，并有跨进程文件锁；同一日期、组织、模板和正文哈希不会自动重复操作。**点击按钮不等于服务器确认送达**，日志状态因此是 `submit_clicked_unverified`。真实钉钉模板和 Electron Accessibility 布局因版本而异，首次必须先用测试日报人工验收。

使用其他 computer-use Agent 时保留 `mode=command`，把 `{report_file}` 交给你的 GUI Agent 命令，并按 `docs/COMPUTER_USE.md` 设置相同的人工确认、逐字核验和防重复规则。也可以继续使用下文的钉钉官方 `dws` CLI。

## 在 macOS 上读取微信并生成日报

已验证的是 **Apple Silicon + macOS 版微信 4.x** 的技术路径。首次取钥由上游项目在临时重签副本中完成；这一步需要正常退出微信，并可能需要手机确认。不要重签 `/Applications/WeChat.app`，不要关闭 SIP，也不要用 `sudo` 运行整套流程。密钥和聊天内容都只应留在本机。

### 1. 安装项目和 SQLCipher

```sh
git clone https://github.com/f0raway/wechat-dingtalk-daily-agent.git
cd wechat-dingtalk-daily-agent
brew install python@3.14 sqlcipher
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
mkdir -p .upstream
git clone https://github.com/imlewc/macos-wechat-export.git .upstream/macos-wechat-export
python -m unittest discover -s tests -v
```

SQLCipher 默认从 Homebrew 的 `/opt/homebrew/opt/sqlcipher/lib/libsqlcipher.dylib` 加载；Intel Homebrew 和其他安装位置可通过 `SQLCIPHER_LIBRARY` 指定。

### 2. 首次取得本人账号的密钥

先用上游工具查看本机账号的数据库目录，只输出文件元数据，不读取聊天正文：

```sh
PROJECT_DIR="$PWD"
python3.14 .upstream/macos-wechat-export/disk_inventory.py
WX_DB="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/替换为本人账号/db_storage"
```

保存微信草稿，从微信菜单正常退出，并确认 `pgrep -x WeChat` 没有输出。然后执行一次上游取钥流程：

```sh
python3.14 .upstream/macos-wechat-export/bootstrap_keys.py \
  --db-root "$WX_DB" \
  --state-dir "$PROJECT_DIR/.wechat-local" \
  --acknowledge-debug-copy
WX_KEYS="$PROJECT_DIR/.wechat-local/keys.json"
```

成功后应看到 `keys_saved_privately`，且原版微信已恢复。`.wechat-local/` 已被本项目的 `.gitignore` 排除，密钥文件权限必须保持为 `0600`。已有有效 `keys.json` 时直接复用，不要每天重新取钥。

### 3. 检查并读取加密数据库

```sh
daily-reporter wechat-db-check "$WX_DB" --keys-file "$WX_KEYS" --read-mode sqlcipher
daily-reporter context --db-dir "$WX_DB" --keys-file "$WX_KEYS" --read-mode sqlcipher
```

要让 `draft`、`sessions`、`run` 和后台任务使用同一数据源，在 `config.yaml` 中填写实际绝对路径：

```yaml
wechat:
  source_db_dir: ""
  decrypted_db_dir: "/替换为本人账号的实际路径/db_storage"
  keys_file: "/替换为项目实际路径/.wechat-local/keys.json"
  read_mode: "auto"
  decrypt_before_read: false
  refresh_keys_before_decrypt: false
```

这里沿用旧字段名 `decrypted_db_dir`，但在 `auto` / `sqlcipher` 模式下它可以直接指向加密原库。`auto` 会按文件头选择明文 SQLite 或 SQLCipher；密钥从文件读取，不会出现在进程参数或日志中。数据库以 `SQLITE_OPEN_READONLY` 和 `PRAGMA query_only=ON` 打开，可以读取已提交但仍在 WAL 中的消息。

日常运行：

```sh
daily-reporter sessions
daily-reporter draft
daily-reporter install-startup  # macOS 使用 onlogon LaunchAgent
# daily-reporter uninstall-startup 可移除
```

LaunchAgent 文件为 `~/Library/LaunchAgents/com.local.AutoDingTalkDailyReporter.plist`，启动日志在 `runtime/logs/launchd.out.log` 和 `runtime/logs/launchd.err.log`。安装时会加载并启动一次，以后在当前用户登录时启动。升级微信、换账号或密钥失效后，先按上游文档用新的状态目录重新初始化，再更新 `keys_file`；不要把 Windows 的 `refresh_keys_before_decrypt=true` 搬到 Mac。

### 4. 可选：只用筛选后的消息文件生成草稿

```sh
daily-reporter draft --messages-file examples/work-messages.json --report-date 2026-11-27
```

示例会生成 `runtime/drafts/2026-11-27-file-draft.md`。`--report-date` 按 `schedule.timezone` 的自然日选取消息，省略时使用该时区的当天。消息时间推荐带时区偏移，例如 `2026-11-27T14:30:00+08:00`。已有 Windows 上下文 JSON 使用相同字段，无偏移量的时间按 `schedule.timezone` 解释。

输入文件只应包含已挑选的工作消息，避免导入原始聊天备份。默认按时间整理成一份本地提纲。加上 `--use-ai` 后，程序会把选中的消息和个人画像发送到配置的 AI 服务生成正文。文件模式只写本地草稿，无需钉钉登录，也不会触发审核或提交。

已有明文 `db_storage` 时仍可直接使用 `daily-reporter wechat-db-check /path/to/db_storage` 和 `daily-reporter context --db-dir /path/to/db_storage`。`context` 会把对应时间窗口的明文消息写入本地 `runtime/context`，其中可能包含个人聊天；只把已筛选的工作内容用于下游生成与钉钉填写。

Windows 的离线解密器仍只处理主 `.db` 文件。使用离线快照时，仍在 `-wal` 中、尚未合并回主库的消息可能不完整；macOS 的 SQLCipher 直读模式没有这个限制。

## 在 Windows 上安装完整流程

```powershell
py -m pip install -r requirements.txt
py -m pip install -e .
```

初始化配置文件：

```powershell
daily-reporter init
```

也可以双击或运行一键安装脚本：

```text
setup_daily_reporter.bat
```

项目已提供：

- `config.yaml`: AI、微信数据路径、执行时间、OpenClaw/DingTalk 命令配置。
- `profile.yaml`: 你的岗位、项目、日报风格、隐私规则等个人画像。

## 微信数据源

如果你已经有解密后的数据库，配置：

```yaml
wechat:
  decrypted_db_dir: "decrypted"
  decrypt_before_read: false
```

程序会自动定位类似下面的目录：

```text
decrypted/<wxid>/db_storage/message/message_0.db
decrypted/<wxid>/db_storage/session/session.db
decrypted/<wxid>/db_storage/contact/contact.db
```

如果希望日报任务运行前自动增量解密：

```yaml
wechat:
  source_db_dir: "C:\\path\\to\\WeChat\\db_storage"
  decrypted_db_dir: "decrypted"
  keys_file: "all_keys.json"
  decrypt_before_read: true
  refresh_keys_before_decrypt: true
  wechat_process_name: "Weixin.exe"
```

`decrypt_before_read=true` 有两种用法：

- `refresh_keys_before_decrypt=false`: 使用已有 `all_keys.json` 解密，适合微信没有重登、key 没变的情况。
- `refresh_keys_before_decrypt=true`: 每次运行前先从正在运行的 `Weixin.exe` 重新提取 key，覆盖 `all_keys.json`，再增量解密，适合长期后台和开机自启。

如果微信退出、重登、升级或切换账号，旧的 `all_keys.json` 可能失效。长期无人值守运行建议开启 `refresh_keys_before_decrypt`，并确保微信客户端已登录运行；如果系统权限无法读取微信进程内存，需要用管理员权限安装/启动后台任务。

可以按群名、联系人备注或微信内部 ID 过滤日报数据源：

```yaml
wechat:
  include_session_keywords: ["项目群", "客户A"]
  exclude_session_keywords: ["闲聊", "家人"]
  lookback_hours: 24
  # 只限制实际交给 AI 的消息数，不影响 raw 原始上下文；0 表示不限制。
  max_messages: 0
```

`lookback_hours` 决定读取最近多少小时的微信消息。程序会把这个时间窗口内读到的消息完整保存为 `*-raw-wechat-context.*`，用于排查和复盘。

`max_messages` 不是“每个群/每个人最多多少条”，而是“所有会话经过分类过滤后，实际交给 AI 的总消息条数上限”。如果设置为正数，会保留时间上最新的 N 条；如果设置为 `0`，不按条数限制。原始 `raw` 上下文不受这个限制。

## AI 配置

支持 OpenAI-compatible `/chat/completions` 接口：

```yaml
ai:
  base_url: "https://api.openai.com/v1"
  model: "gpt-4.1-mini"
  api_key: "你的key"
  api_key_env: "OPENAI_API_KEY"
```

程序优先读取 `config.yaml` 里的 `ai.api_key`。这适合长期后台运行和开机自启，不依赖当前终端环境。

如果 `ai.api_key` 为空，才会读取 `api_key_env` 指定的环境变量。环境变量方式是可选方案：

```powershell
setx OPENAI_API_KEY "你的key"
```

也可以复制 `secrets.env.example` 为 `secrets.env`，填入后由程序启动时加载：

```text
OPENAI_API_KEY=你的key
```

没有配置 key 时，程序会使用本地保守模板生成草稿，方便先跑通流程。

## OpenClaw 微信确认

默认 `review.mode=file`，程序会把初稿写到：

```text
runtime/review_request.md
```

然后等待你在下面文件写入反馈：

```text
runtime/review_reply.txt
```

每版审阅消息会显示独立审批码（例如 `DR-0123456789ab`）和草稿 SHA-256。写入 `确认 DR-0123456789ab` 才会进入提交；单独 `确认`、旧版审批码或不匹配审批码都会被忽略，不会作为修改意见。写入其他内容会让 AI 按反馈重写一版并生成新的审批码。

也可以直接用命令确认或反馈：

```powershell
daily-reporter approve
daily-reporter feedback "明日计划再具体一点"
```

直接使用内置 OpenClaw 微信通道：

```yaml
review:
  mode: "openclaw_weixin"
  openclaw_target_user_id: "扫码后会自动写入"
  openclaw_account_id: ""
  openclaw_state_dir: ""
  openclaw_context_token: ""
  timeout_action: "keep_waiting"
  reminder_interval_minutes: 30
  max_reminders: 6
```

这个模式直接使用 `openclaw-weixin` 同款 HTTP JSON 协议收发微信消息，不需要安装 `openclaw` 命令，也不需要配置外部发送/轮询命令。

首次使用时运行：

```powershell
daily-reporter weixin-login
```

程序会打开二维码链接，你用手机微信扫码确认后，它会把 `review.mode`、`openclaw_account_id`、`openclaw_target_user_id` 自动写回 `config.yaml`，并把登录 token 保存到本机兼容 OpenClaw 的 `~/.openclaw/openclaw-weixin/accounts/` 目录。

扫码完成后，再绑定一次会话：

```powershell
daily-reporter weixin-bind
```

运行后，在微信里给这个连接发一条消息，例如 `绑定日报`。程序收到消息后会把 `openclaw_context_token` 写回 `config.yaml`。这个 token 用来让系统后续可以主动把日报初稿发到同一个微信会话。

如果你的状态目录不是默认的 `~/.openclaw`，可以运行：

```powershell
daily-reporter weixin-login --state-dir "D:\path\to\state"
daily-reporter weixin-bind --state-dir "D:\path\to\state"
```

你也可以继续使用命令模式，适配自己的脚本：

```yaml
review:
  mode: "command"
  send_command: ["openclaw", "message", "send", "--channel", "openclaw-weixin", "--target", "你的微信目标ID", "--message", "{draft}"]
  poll_command: ["你的-openclaw-cli", "poll-latest-reply"]
```

命令模式下，`poll_command` 的标准输出必须返回当前审阅消息中的 `确认 DR-xxxxxxxxxxxx` 才表示通过，返回其他文字表示修改意见。`daily-reporter approve` 会自动读取当前审批码并写入正确格式。

`timeout_action` 决定你没及时看微信时怎么处理：

- `fail`: 超时后本轮失败退出，不发钉钉。
- `keep_waiting`: 超时后继续等你确认，适合必须人工审阅后才发送。
- 旧配置里的 `auto_approve` 现在按 `fail` 处理。

配置 `reminder_command` 后，程序会按 `reminder_interval_minutes` 通过 OpenClaw 再提醒你，最多提醒 `max_reminders` 次。

可用占位符：

- `{draft}`: 日报草稿正文
- `{draft_file}`: 草稿文件路径
- `{reply_file}`: 回复文件路径
- `{reminder_count}`: 第几次提醒
- `{elapsed_minutes}`: 已等待分钟数

命令模式仅作为兼容自定义脚本保留；正常使用建议用 `openclaw_weixin` 原生模式。

## 钉钉发送

默认 `dingtalk.dry_run=true`，确认后只保存最终稿，不真实发送。

当前如果组织还没开启钉钉 CLI 权限，可以明确停在微信确认阶段：

```yaml
dingtalk:
  mode: "disabled"
  dry_run: true
```

此时流程为：生成初稿 -> 发微信审阅 -> 按反馈修改 -> 你确认 -> 保存最终稿。`send_dingtalk` 会被标记为 skipped。

接入钉钉官方 `dws` CLI 后，建议直接提交“钉钉日志/日报”，而不是发普通机器人消息：

```yaml
dingtalk:
  mode: "dws_report"
  dws_path: "C:\\Users\\admin\\.local\\bin\\dws.exe"
  dws_template_name: "定时日报"
  dws_template_id: ""
  # 为空时自动把整篇日报填到模板第一个文本字段。
  dws_report_field_name: ""
  # 精细映射：键是钉钉模板字段名，值支持 {report}、{date}、{report_file}。
  dws_field_values: {}
  dry_run: false
```

首次使用需要：

```powershell
dws auth login
dws report template list --format json
dws report template get --name "定时日报" --format json
```

如果 `dws auth login` 提示组织未开启 CLI 数据访问，需要组织主管理员在钉钉开放平台开启“允许成员通过 CLI 访问个人数据”，然后重新登录。

如果你使用第三方 `dingding` CLI：

```yaml
dingtalk:
  mode: "command"
  send_command: ["dingding", "--text", "{report}"]
  dry_run: false
```

可用占位符：

- `{report}`: 日报正文
- `{report_file}`: 最终稿文件路径
- `{report_sha256}`: 最终稿正文 SHA-256，用于绑定外部 computer-use 操作 ID
- `{date}`: 当前日期

## 运行

立即执行一轮：

```powershell
daily-reporter run
```

只生成草稿，不进入微信确认和钉钉发送：

```powershell
daily-reporter draft
```

完整本地 dry-run 自检，不真实发送：

```powershell
daily-reporter self-test
```

检查配置、数据库定位、消息数量和下一次运行时间：

```powershell
daily-reporter status
```

查看完整执行流程、当前步骤、最近产物路径：

```powershell
daily-reporter pipeline
```

机器可读输出：

```powershell
daily-reporter pipeline --json
```

诊断 AI key、OpenClaw、钉钉 CLI 和开机任务是否就绪：

```powershell
daily-reporter doctor
```

切到真实发送前跑严格检查：

```powershell
daily-reporter production-ready
```

打印可复制的生产配置片段：

```powershell
daily-reporter recipes all
```

列出可用于日报的数据源会话，便于配置群聊/私聊过滤：

```powershell
daily-reporter sessions --limit 30
```

刷新会话分类标签，输出到 `runtime/classification/session_labels.yaml`：

```powershell
daily-reporter classify
```

后台守护进程也会按 `classification.background_interval_minutes` 定期刷新分类，默认 60 分钟一次。

只导出前 24 小时明文聊天上下文，不生成日报：

```powershell
daily-reporter context
```

后台常驻：

```powershell
daily-reporter daemon
```

调试时可以在终端里手动运行上面的命令，窗口会一直显示。日常后台启动建议双击：

```text
start_daily_reporter.bat
```

这个 `.bat` 会调用隐藏启动脚本后立刻退出，不会挂一个黑色终端。也可以直接双击无窗口后台启动脚本：

```text
run_daily_reporter_hidden.vbs
```

停止隐藏后台进程：

```text
stop_daily_reporter.bat
```

注册开机自启：

```powershell
daily-reporter install-startup
```

也可以双击：

```text
install_startup.bat
```

取消开机自启：

```powershell
daily-reporter uninstall-startup
```

计划任务名称是 `AutoDingTalkDailyReporter`。默认触发时机是当前用户登录后启动后台守护进程，这更适合读取当前用户的微信数据。

如果确实希望系统启动时触发：

```powershell
daily-reporter install-startup --trigger onstart
```

安装命令会先尝试创建计划任务；如果系统策略或权限拒绝，会自动回退到当前用户的 Windows Startup 启动文件夹。只读取已有解密库时 Startup 文件夹方式也够用；如果需要每天自动读取微信进程密钥，建议用管理员终端重新安装计划任务。

## 工作日配置

默认使用 `chinesecalendar` 库判断中国法定节假日和调休工作日，不需要每年手动维护工作日。

如果公司有自己的特殊休假安排，仍可作为兜底修正：

```yaml
calendar:
  provider: "chinesecalendar"
  holiday_overrides: ["2026-10-01"]
  workday_overrides: ["2026-02-14"]
```

日报生成前会先把前 24 小时明文聊天上下文保存到 `runtime/context/`，再交给 AI。日报不理想时，优先检查这里的上下文文件。

- `*-raw-wechat-context.*`: 未按标签过滤的原始前 24 小时明文上下文。
- `*-ai-wechat-context.*`: 按会话分类过滤后，实际交给 AI 的上下文。

## 排查与自定义

如果想知道程序正在做什么，先看：

```powershell
daily-reporter pipeline
```

它会展示完整流水线和最近一次运行状态。实时状态也会写入：

```text
runtime/status.json
```

常见排查入口：

- `runtime/logs/daily-reporter.log`: 详细日志，适合看异常堆栈。
- `runtime/status.json`: 当前步骤、最近消息、草稿/上下文/最终稿路径。
- `runtime/context/*-raw-wechat-context.*`: 未过滤的微信明文上下文。
- `runtime/context/*-ai-wechat-context.*`: 实际交给 AI 的上下文。
- `runtime/classification/session_labels.yaml`: 群聊和私聊的分类结果。
- `runtime/drafts/*-draft.md`: AI 生成的日报初稿。
- `runtime/drafts/*-final.md`: 你确认后的最终稿。

一轮完整任务会依次执行：

1. 启动与配置检查
2. 读取 `profile.yaml`
3. 读取微信聊天数据库
4. 保存原始微信上下文
5. 刷新会话分类
6. 筛选实际交给 AI 的上下文
7. 保存 AI 上下文
8. 生成日报初稿
9. 发送/等待你确认
10. 按反馈修改草稿
11. 保存最终稿
12. 发送钉钉日报
13. 更新运行状态

你最常自定义的配置通常在 `config.yaml`：

- `schedule.run_time`: 每个工作日几点运行。
- `wechat.lookback_hours`: 读取最近多少小时聊天。
- `wechat.max_messages`: 实际交给 AI 的总消息条数上限，`0` 表示不限制；不影响 raw 原始上下文。
- `wechat.include_session_keywords` / `wechat.exclude_session_keywords`: 按关键词限制数据源。
- `classification.include_categories` / `classification.exclude_categories`: 控制哪些会话类别进入日报。
- `review.mode`、`review.send_command`、`review.poll_command`: 配置 OpenClaw 微信确认。
- `dingtalk.send_command`、`dingtalk.dry_run`: 配置钉钉真实发送。

会话分类结果保存在：

```text
runtime/classification/session_labels.yaml
```

分类类别包括 `work_group`、`work_private`、`colleague`、`customer`、`private_group`、`friend`、`family`、`unknown`。默认日报会排除 `private_group`、`friend`、`family`。

会话分类是增量维护的：

- 自动分类只处理当前读取时间窗口内有消息的活跃会话，默认就是 `wechat.lookback_hours` 指定的最近 24 小时。
- 已存在且 `category` 非空的会话不会被自动分类覆盖，适合你手动修正。
- 新出现的群聊/私聊会自动补分类。
- 如果想让某个已有会话重新自动识别，可以删除该会话条目，或把它的 `category` 改成空字符串 `""`。
- 手动指定优先级最高；只有没有手动指定分类时，才使用 AI 或本地启发式分类。

## 原有微信解密 CLI

仍然保留：

```powershell
wechat-decrypt-core keys "C:\path\to\db_storage" -o all_keys.json -v
wechat-decrypt-core decrypt "C:\path\to\db_storage" ".\decrypted" -k all_keys.json -v
wechat-decrypt-core all "C:\path\to\db_storage" ".\decrypted" -k all_keys.json -v
```

`all_keys.json`、解密后的 `.db` 和日报草稿都包含敏感信息，请不要提交或分享。
