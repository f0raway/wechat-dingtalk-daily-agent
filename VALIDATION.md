# 验证范围

## 已执行（2026-11-30）

环境：Apple Silicon、macOS 27.2.1、Python 3.14.7、SQLCipher 4.20.0。

- 70 项 unittest 通过，使用人工生成的消息、联系人、密钥和数据库。
- SQLCipher 加密 `message/session/contact` 数据库读取、中文 TEXT、BLOB、参数绑定、错误密钥和只读拒写通过。
- 已提交 WAL 消息可被只读连接读取；读取前后主数据库 SHA-256 未变化。只读 WAL 仍可能由 SQLite 协调或更新 `-shm`，不承诺辅助文件完全不变。
- Agent 已读候选、选择性上下文、跨天任务关联、私人会话审阅隔离、部分覆盖和人工确认闸门通过人工样本测试。
- LaunchAgent plist 生成和 launchctl 调用使用模拟测试；未在用户系统注册或卸载真实任务。
- 两段 AppleScript 均通过 `osacompile` 语法检查；GUI 操作行为使用 mock 测试。
- 微信扫码确认改为跨平台 `webbrowser.open`，未发起真实扫码。

## 尚未执行

- 未读取真实微信聊天，未退出微信，未执行 LLDB 取钥或临时副本重签。
- 未在真实钉钉客户端点击提交，未验证特定组织的日志模板、Electron Accessibility 布局或服务器送达状态。
- 未验证所有微信版本、Intel Mac、所有 DingTalk 版本、多字段自定义模板及长时间后台运行。

首次部署必须先用本人文件传输助手/测试会话和钉钉测试模板验收。不要把人工样本测试等同于真实账号、真实 GUI 或服务器提交成功。
