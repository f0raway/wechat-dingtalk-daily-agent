# 第三方项目与接口说明

- macOS 微信 4.x 的首次取钥流程复用 [imlewc/macos-wechat-export](https://github.com/imlewc/macos-wechat-export)，其许可证和验证范围以该仓库为准。本项目不复制其 LLDB 取钥实现，只读取它生成的本地密钥清单。
- 加密数据库通过 SQLCipher 4 API 只读打开。SQLCipher 是独立第三方组件，由用户通过 Homebrew 等渠道安装。
- Windows 微信取钥、微信/钉钉客户端及 OpenClaw 协议分别属于各自项目或服务；使用时需遵守其条款。
- 本项目中的测试消息、联系人、群名和密钥均为人工生成，不包含真实聊天或真实凭据。
