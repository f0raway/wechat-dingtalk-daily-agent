# 安全与隐私

## 使用边界

- 仅用于本人设备、本人微信账号和本人有权提交的钉钉日报。
- 不上传 `keys.json`、微信数据库、WAL、聊天导出、截图、OpenClaw token、AI key 或 `runtime/`。
- macOS 首次取钥由 `macos-wechat-export` 完成；不要重签原版微信、关闭 SIP 或用 `sudo` 跑整套流程。
- 日报 Agent 的工作台账只保存确认属于工作的任务摘要、工作会话和来源时间。私人会话中的归属不清线索只进入本地审阅区。
- 默认 `agent.use_ai_analysis=false`。开启前，应确认候选聊天发送到所选 AI 服务符合你的组织和客户保密要求。
- 钉钉默认 dry-run；真实 GUI/CLI 提交只能发生在本人确认当天草稿之后。

## 公开问题报告

请只提供工具版本、操作系统版本、微信/钉钉版本和脱敏错误码。不要附密钥、完整聊天、数据库、个人 token、表单截图或签名 URL。

## 本地敏感文件

`.gitignore` 已排除常见密钥、配置和 `runtime/`，但排除规则不能替代人工检查。公开 fork 或推送前，请检查 `git status --ignored` 和暂存 diff。
