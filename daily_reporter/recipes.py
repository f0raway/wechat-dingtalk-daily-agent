from __future__ import annotations


RECIPES: dict[str, str] = {
    "secrets": """# 可选方案：secrets.env
OPENAI_API_KEY=你的key
""",
    "ai": """# config.yaml
ai:
  base_url: "https://api.openai.com/v1"
  model: "gpt-4.1-mini"
  api_key: "你的key"
  api_key_env: "OPENAI_API_KEY"
""",
    "openclaw": """# config.yaml
review:
  mode: "openclaw_weixin"
  openclaw_target_user_id: "你的微信用户ID，例如 xxx@im.wechat"
  openclaw_account_id: ""
  openclaw_state_dir: ""
  openclaw_context_token: ""
  timeout_action: "keep_waiting"
  reminder_interval_minutes: 30
  max_reminders: 6
""",
    "dingtalk": """# config.yaml
dingtalk:
  mode: "dws_report"
  dws_path: "C:\\\\Users\\\\admin\\\\.local\\\\bin\\\\dws.exe"
  dws_template_name: "定时日报"
  # 为空时自动填入模板第一个文本字段；也可以指定“今日完成”等字段名。
  dws_report_field_name: ""
  dws_field_values: {}
  dry_run: false
""",
    "production": """# 生产启用顺序
1. 在 config.yaml 中填写 ai.base_url、ai.model、ai.api_key
2. 运行 daily-reporter weixin-login，用微信扫码并自动写入 review 配置
3. 运行 daily-reporter weixin-bind，然后在微信里发“绑定日报”，写入会话 token
4. 确认 config.yaml 中 review.mode=openclaw_weixin
5. 把 review.timeout_action 设置为 keep_waiting，避免你没及时看微信时流程失败
6. 组织管理员开启钉钉 CLI 数据访问后，重新运行 dws auth login
7. 在 config.yaml 中配置 dingtalk.mode=dws_report、dingtalk.dws_template_name，并设置 dingtalk.dry_run=false
8. daily-reporter self-test
9. daily-reporter production-ready
""",
}


def recipe_text(name: str) -> str:
    try:
        return RECIPES[name]
    except KeyError as exc:
        names = ", ".join(sorted(RECIPES))
        raise ValueError(f"unknown recipe: {name}; available: {names}") from exc
