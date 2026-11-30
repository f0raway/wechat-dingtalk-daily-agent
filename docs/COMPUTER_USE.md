# 接入外部 computer-use Agent

项目本身提供 macOS Accessibility 单字段驱动，也可以把“已确认的最终稿”交给支持截图、鼠标和键盘的 computer-use Agent。微信读取、扫描覆盖和人工确认仍由本项目完成，外部 Agent 只负责最后的钉钉 GUI 操作。

## 安全契约

外部 Agent 必须遵守：

1. 只读取 `final.md` 和必要的工作画像，不读取微信密钥、原始聊天数据库或 `runtime/agent/ledger.json`。
2. 最终稿出现即代表已经通过本人确认；不要根据审阅区、扫描进度或待确认事项补充正文。
3. 打开正确的钉钉日志模板，核对日期和接收组织。
4. 不覆盖已有草稿；如已有内容，停止并请求人工处理。
5. 填入后逐字段读回或截图核对全文，不能只看“输入成功”的提示。
6. 每次操作 ID 只能点击一次提交。点击后结果不确定时记录为未知，禁止盲目重试。
7. 点击提交不代表服务器已接收；需要检查可见成功状态，仍无法确定时明确报告人工核验。

## command 配置示例

`send_command` 支持 `{report}`、`{report_file}`、`{report_sha256}` 和 `{date}`。推荐使用文件，避免长正文和 shell 转义问题；操作 ID 同时绑定日期和正文哈希：

```yaml
dingtalk:
  mode: "command"
  dry_run: false
  send_command:
    - "/path/to/your-computer-use-cli"
    - "run"
    - "--playbook"
    - "/path/to/this-project/docs/COMPUTER_USE.md"
    - "--report-file"
    - "{report_file}"
    - "--operation-id"
    - "daily-report-{date}-{report_sha256}"
```

数组形式不会经过 shell。命令返回非零时，本项目将本轮标记为失败；外部命令自身也必须实现操作 ID 去重，因为不同 GUI Agent 的操作日志格式不共享。

## 建议验收顺序

1. 保持 `dry_run=true`，确认 17:25 扫描、17:30 草稿和覆盖提醒符合预期。
2. 用专门的测试模板和一条明显标记的测试日报，人工监督 computer-use 填表。
3. 验证已有草稿、错误模板、无权限、提交结果未知和重复操作 ID 五种停止分支。
4. 确认外部 Agent 无法读取微信密钥及原始聊天后，再启用真实模板。
