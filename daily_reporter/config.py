from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml


DEFAULT_CONFIG_PATH = Path("config.yaml")
DEFAULT_PROFILE_PATH = Path("profile.yaml")


@dataclass
class WeChatConfig:
    source_db_dir: str = ""
    decrypted_db_dir: str = "decrypted"
    keys_file: str = "all_keys.json"
    read_mode: str = "auto"
    decrypt_before_read: bool = False
    refresh_keys_before_decrypt: bool = False
    wechat_process_name: str = "Weixin.exe"
    include_sessions: list[str] = field(default_factory=list)
    exclude_sessions: list[str] = field(default_factory=list)
    include_session_keywords: list[str] = field(default_factory=list)
    exclude_session_keywords: list[str] = field(default_factory=list)
    include_groups: bool = True
    include_private: bool = True
    lookback_hours: int = 24
    max_messages: int = 500


@dataclass
class ScheduleConfig:
    run_time: str = "17:29"
    timezone: str = "Asia/Shanghai"
    run_on_startup_if_due: bool = False


@dataclass
class CalendarConfig:
    provider: str = "chinesecalendar"
    weekend_is_rest: bool = True
    workday_overrides: list[str] = field(default_factory=list)
    holiday_overrides: list[str] = field(default_factory=list)
    calendar_file: str = "runtime/workdays.yaml"
    auto_fetch_cn_holidays: bool = False
    cn_holiday_api_url: str = "https://timor.tech/api/holiday/year/{year}"


@dataclass
class AIConfig:
    provider: str = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4.1-mini"
    api_key: str = ""
    api_key_env: str = "OPENAI_API_KEY"
    temperature: float = 0.4
    timeout_seconds: int = 60


@dataclass
class ReviewConfig:
    mode: str = "file"
    send_command: list[str] | str | None = None
    poll_command: list[str] | str | None = None
    reminder_command: list[str] | str | None = None
    openclaw_state_dir: str = ""
    openclaw_account_id: str = ""
    openclaw_target_user_id: str = ""
    openclaw_context_token: str = ""
    openclaw_base_url: str = ""
    openclaw_token: str = ""
    openclaw_bot_agent: str = "DailyReporter/0.1"
    review_request_file: str = "runtime/review_request.md"
    review_reply_file: str = "runtime/review_reply.txt"
    approve_words: list[str] = field(default_factory=lambda: ["确认", "同意", "可以", "发送", "approve", "ok"])
    poll_interval_seconds: int = 20
    timeout_minutes: int = 90
    timeout_action: str = "fail"
    reminder_interval_minutes: int = 0
    max_reminders: int = 3


@dataclass
class DingTalkConfig:
    mode: str = "command"
    send_command: list[str] | str | None = None
    dry_run: bool = True
    dws_path: str = "dws"
    dws_template_name: str = "日报"
    dws_template_id: str = ""
    dws_report_field_name: str = ""
    dws_field_values: dict[str, str] = field(default_factory=dict)
    dws_to_user_ids: list[str] = field(default_factory=list)
    dws_to_chat: bool = False
    dws_dd_from: str = "daily-reporter"
    dws_contents_dir: str = "runtime/dingtalk"
    gui_app_name: str = "DingTalk"
    gui_report_url: str = ""
    gui_window_title_contains: str = ""
    gui_organization_name: str = ""
    gui_template_name: str = ""
    gui_editor_identifier: str = ""
    gui_submit_button_names: list[str] = field(default_factory=lambda: ["提交", "提交日志", "提交日报"])
    gui_operation_file: str = "runtime/dingtalk/gui-operations.json"
    timeout_seconds: int = 120


@dataclass
class ClassificationConfig:
    labels_file: str = "runtime/classification/session_labels.yaml"
    auto_classify_before_run: bool = True
    classify_on_startup: bool = True
    background_interval_minutes: int = 60
    include_categories: list[str] = field(
        default_factory=lambda: ["work_group", "work_private", "colleague", "customer", "unknown"]
    )
    exclude_categories: list[str] = field(default_factory=lambda: ["private_group", "friend", "family"])
    min_confidence: float = 0.0


@dataclass
class RuntimeConfig:
    state_file: str = "runtime/state.json"
    status_file: str = "runtime/status.json"
    drafts_dir: str = "runtime/drafts"
    logs_dir: str = "runtime/logs"
    lock_file: str = "runtime/run.lock"
    context_dir: str = "runtime/context"


@dataclass
class AgentConfig:
    enabled: bool = False
    scan_time: str = "17:25"
    review_time: str = "17:30"
    scan_timeout_minutes: int = 5
    candidate_lookback_hours: int = 24
    task_lookback_days: int = 7
    max_candidates: int = 40
    max_messages_per_session: int = 60
    unknown_session_message_limit: int = 5
    familiar_sessions: list[str] = field(default_factory=list)
    work_keywords: list[str] = field(
        default_factory=lambda: [
            "任务", "分派", "交付", "客户", "合同", "需求", "接口", "上线", "验收", "反馈",
            "进度", "会议", "报价", "修复", "发布", "联调", "测试", "文档", "方案", "审核",
            "审批", "回款", "部署", "故障", "bug", "第二版",
        ]
    )
    use_ai_analysis: bool = False
    ledger_file: str = "runtime/agent/ledger.json"
    progress_file: str = "runtime/agent/progress.json"
    review_file: str = "runtime/agent/review.md"


@dataclass
class AppConfig:
    env_file: str = "secrets.env"
    wechat: WeChatConfig = field(default_factory=WeChatConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    review: ReviewConfig = field(default_factory=ReviewConfig)
    dingtalk: DingTalkConfig = field(default_factory=DingTalkConfig)
    classification: ClassificationConfig = field(default_factory=ClassificationConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def _as_dict(config: AppConfig) -> dict[str, Any]:
    return {
        "env_file": config.env_file,
        "wechat": config.wechat.__dict__,
        "schedule": config.schedule.__dict__,
        "calendar": config.calendar.__dict__,
        "ai": config.ai.__dict__,
        "review": config.review.__dict__,
        "dingtalk": config.dingtalk.__dict__,
        "classification": config.classification.__dict__,
        "runtime": config.runtime.__dict__,
        "agent": config.agent.__dict__,
    }


def _dataclass_from_dict(data: dict[str, Any]) -> AppConfig:
    return AppConfig(
        env_file=data.get("env_file", "secrets.env"),
        wechat=WeChatConfig(**data.get("wechat", {})),
        schedule=ScheduleConfig(**data.get("schedule", {})),
        calendar=CalendarConfig(**data.get("calendar", {})),
        ai=AIConfig(**data.get("ai", {})),
        review=ReviewConfig(**data.get("review", {})),
        dingtalk=DingTalkConfig(**data.get("dingtalk", {})),
        classification=ClassificationConfig(**data.get("classification", {})),
        runtime=RuntimeConfig(**data.get("runtime", {})),
        agent=AgentConfig(**data.get("agent", {})),
    )


def load_config(path: str | os.PathLike[str] = DEFAULT_CONFIG_PATH) -> AppConfig:
    default = _as_dict(AppConfig())
    config_path = Path(path)
    if config_path.exists():
        with config_path.open("r", encoding="utf-8") as f:
            loaded = yaml.safe_load(f) or {}
        default = _merge(default, loaded)
    config = _dataclass_from_dict(default)
    load_env_file(config.env_file)
    validate_config(config)
    return config


def load_env_file(path: str | os.PathLike[str]) -> None:
    env_path = Path(path)
    if not env_path.exists():
        return
    with env_path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def validate_config(config: AppConfig) -> None:
    errors: list[str] = []
    _validate_time(config.schedule.run_time, errors)
    _validate_time(config.agent.scan_time, errors)
    _validate_time(config.agent.review_time, errors)
    if config.agent.scan_timeout_minutes <= 0:
        errors.append("agent.scan_timeout_minutes must be greater than 0")
    if config.agent.candidate_lookback_hours <= 0:
        errors.append("agent.candidate_lookback_hours must be greater than 0")
    if config.agent.task_lookback_days <= 0:
        errors.append("agent.task_lookback_days must be greater than 0")
    if config.agent.max_candidates <= 0 or config.agent.max_messages_per_session <= 0:
        errors.append("agent candidate and message limits must be greater than 0")
    if config.agent.unknown_session_message_limit <= 0:
        errors.append("agent.unknown_session_message_limit must be greater than 0")
    try:
        ZoneInfo(config.schedule.timezone)
    except ZoneInfoNotFoundError:
        errors.append(f"schedule.timezone is invalid: {config.schedule.timezone}")
    if config.wechat.lookback_hours <= 0:
        errors.append("wechat.lookback_hours must be greater than 0")
    if config.wechat.max_messages < 0:
        errors.append("wechat.max_messages must be greater than or equal to 0")
    if config.wechat.read_mode not in {"auto", "plaintext", "sqlcipher"}:
        errors.append("wechat.read_mode must be 'auto', 'plaintext', or 'sqlcipher'")
    if config.wechat.decrypt_before_read and not config.wechat.source_db_dir:
        errors.append("wechat.source_db_dir is required when decrypt_before_read=true")
    if config.wechat.decrypt_before_read and config.wechat.read_mode == "sqlcipher":
        errors.append("wechat.read_mode=sqlcipher reads source databases directly; set decrypt_before_read=false")
    if config.review.mode not in {"file", "command", "openclaw_weixin"}:
        errors.append("review.mode must be 'file', 'command', or 'openclaw_weixin'")
    if config.calendar.provider not in {"chinesecalendar", "manual"}:
        errors.append("calendar.provider must be 'chinesecalendar' or 'manual'")
    if config.review.mode == "command" and not config.review.send_command:
        errors.append("review.send_command is required when review.mode=command")
    if config.review.mode == "openclaw_weixin" and not config.review.openclaw_target_user_id:
        errors.append("review.openclaw_target_user_id is required when review.mode=openclaw_weixin")
    if config.review.poll_interval_seconds <= 0:
        errors.append("review.poll_interval_seconds must be greater than 0")
    if config.review.timeout_minutes <= 0:
        errors.append("review.timeout_minutes must be greater than 0")
    if config.review.timeout_action == "auto_approve":
        config.review.timeout_action = "fail"
    if config.review.timeout_action not in {"fail", "keep_waiting"}:
        errors.append("review.timeout_action must be 'fail' or 'keep_waiting'")
    if config.review.reminder_interval_minutes < 0:
        errors.append("review.reminder_interval_minutes must be greater than or equal to 0")
    if config.review.max_reminders < 0:
        errors.append("review.max_reminders must be greater than or equal to 0")
    if config.dingtalk.mode not in {"disabled", "command", "dws_report", "macos_gui"}:
        errors.append("dingtalk.mode must be 'disabled', 'command', 'dws_report', or 'macos_gui'")
    if not config.dingtalk.dry_run and config.dingtalk.mode == "command" and not config.dingtalk.send_command:
        errors.append("dingtalk.send_command is required when dingtalk.mode=command and dingtalk.dry_run=false")
    if not config.dingtalk.dry_run and config.dingtalk.mode == "dws_report" and not config.dingtalk.dws_template_name:
        errors.append("dingtalk.dws_template_name is required when dingtalk.mode=dws_report and dingtalk.dry_run=false")
    if not config.dingtalk.dry_run and config.dingtalk.mode == "macos_gui":
        for field_name in (
            "gui_app_name",
            "gui_window_title_contains",
            "gui_organization_name",
            "gui_template_name",
            "gui_editor_identifier",
        ):
            if not getattr(config.dingtalk, field_name).strip():
                errors.append(f"dingtalk.{field_name} is required for real macos_gui submission")
    if config.dingtalk.timeout_seconds <= 0:
        errors.append("dingtalk.timeout_seconds must be greater than 0")
    if config.classification.min_confidence < 0 or config.classification.min_confidence > 1:
        errors.append("classification.min_confidence must be between 0 and 1")
    if config.classification.background_interval_minutes <= 0:
        errors.append("classification.background_interval_minutes must be greater than 0")
    if errors:
        raise ValueError("; ".join(errors))


def _validate_time(value: str, errors: list[str]) -> None:
    try:
        hour_text, minute_text = value.split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)
    except ValueError:
        errors.append("schedule.run_time must be HH:MM")
        return
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        errors.append("schedule.run_time must be a valid HH:MM time")


def load_profile(path: str | os.PathLike[str] = DEFAULT_PROFILE_PATH) -> dict[str, Any]:
    profile_path = Path(path)
    if not profile_path.exists():
        return {}
    with profile_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def write_default_files(
    config_path: str | os.PathLike[str] = DEFAULT_CONFIG_PATH,
    profile_path: str | os.PathLike[str] = DEFAULT_PROFILE_PATH,
) -> None:
    config_target = Path(config_path)
    profile_target = Path(profile_path)
    if not config_target.exists():
        config_target.write_text(DEFAULT_CONFIG_TEXT, encoding="utf-8")
    if not profile_target.exists():
        profile_target.write_text(DEFAULT_PROFILE_TEXT, encoding="utf-8")


DEFAULT_CONFIG_TEXT = """# 自动写钉钉日报配置
env_file: "secrets.env"

wechat:
  # 原始微信 db_storage 目录；开启 decrypt_before_read 时必填。
  source_db_dir: ""
  # 数据库目录。可以直接填 db_storage，也可以填包含 db_storage 的父目录。
  # macOS 直读加密库时，这里也填原始 db_storage，并设置 decrypt_before_read=false。
  decrypted_db_dir: "decrypted"
  keys_file: "all_keys.json"
  # auto: 按文件头自动选择；plaintext: 仅明文 SQLite；sqlcipher: SQLCipher 4 只读加密库。
  read_mode: "auto"
  decrypt_before_read: false
  # true: 每次自动解密前，先从正在运行的微信进程重新提取 key 并覆盖 keys_file。
  refresh_keys_before_decrypt: false
  wechat_process_name: "Weixin.exe"
  include_sessions: []
  exclude_sessions: []
  include_session_keywords: []
  exclude_session_keywords: []
  include_groups: true
  include_private: true
  lookback_hours: 24
  # 只限制实际交给 AI 的消息数，不影响 raw 原始上下文；0 表示不限制。
  max_messages: 500

schedule:
  run_time: "17:29"
  timezone: "Asia/Shanghai"
  run_on_startup_if_due: false

agent:
  # true 后，后台在每个工作日 17:25 扫描，约 17:30 提交草稿与扫描覆盖进度给你审阅。
  enabled: false
  scan_time: "17:25"
  review_time: "17:30"
  scan_timeout_minutes: 5
  candidate_lookback_hours: 24
  task_lookback_days: 7
  max_candidates: 40
  max_messages_per_session: 60
  unknown_session_message_limit: 5
  familiar_sessions: []
  # 默认先本地判断；true 时才把候选会话上下文发给配置的 AI 做归属和任务关联。
  use_ai_analysis: false
  ledger_file: "runtime/agent/ledger.json"
  progress_file: "runtime/agent/progress.json"
  review_file: "runtime/agent/review.md"

calendar:
  provider: "chinesecalendar"
  weekend_is_rest: true
  # 调休日填这里，例如 ["2026-02-14"]。
  workday_overrides: []
  # 法定节假日或请假日填这里，例如 ["2026-10-01"]。
  holiday_overrides: []
  calendar_file: "runtime/workdays.yaml"
  auto_fetch_cn_holidays: false
  cn_holiday_api_url: "https://timor.tech/api/holiday/year/{year}"

ai:
  provider: "openai_compatible"
  base_url: "https://api.openai.com/v1"
  model: "gpt-4.1-mini"
  # 长期后台/开机自启运行时，可以直接把 key 填在这里。
  # 如果这里为空，程序才会读取下面 api_key_env 指定的环境变量。
  api_key: ""
  api_key_env: "OPENAI_API_KEY"
  temperature: 0.4
  timeout_seconds: 60

review:
  # file: 把初稿写入 review_request_file，等待你在 review_reply_file 写“确认”或修改意见。
  # command: 同时调用 send_command / poll_command，适配 OpenClaw 微信渠道。
  mode: "file"
  # OpenClaw 示例：
  # ["openclaw", "message", "send", "--channel", "openclaw-weixin", "--target", "你的微信目标ID", "--message", "{draft}"]
  send_command: null
  poll_command: null
  reminder_command: null
  # 原生 OpenClaw 微信通道：运行 daily-reporter weixin-login 扫码后自动写入。
  # mode=openclaw_weixin 后生效，不依赖 openclaw 命令。
  openclaw_state_dir: ""
  openclaw_account_id: ""
  openclaw_target_user_id: ""
  openclaw_context_token: ""
  openclaw_base_url: ""
  openclaw_token: ""
  openclaw_bot_agent: "DailyReporter/0.1"
  review_request_file: "runtime/review_request.md"
  review_reply_file: "runtime/review_reply.txt"
  approve_words: ["确认", "同意", "可以", "发送", "approve", "ok"]
  poll_interval_seconds: 20
  timeout_minutes: 90
  # fail: 超时后失败退出。keep_waiting: 超时后继续等你确认。
  timeout_action: "fail"
  reminder_interval_minutes: 0
  max_reminders: 3

dingtalk:
  # disabled: 只到微信人工确认并保存最终稿；command: 兼容任意第三方 CLI；
  # dws_report: 调用钉钉官方 dws 提交“钉钉日志/日报”。
  mode: "command"
  # command 模式示例：["dingding", "--text", "{report}"]
  send_command: null
  dry_run: true
  # macos_gui: 仅在人工确认后调用 macOS Accessibility 填写并点击提交；先用 dry_run=true 验收。
  # computer-use 工具可继续走 command 模式，把 {report_file} 传给它的任务命令。
  dws_path: "dws"
  dws_template_name: "日报"
  dws_template_id: ""
  # 为空时自动把整篇日报填入第一个文本字段；也可以指定模板里的字段名。
  dws_report_field_name: ""
  # 精细映射：键是钉钉模板字段名，值支持 {report}、{date}、{report_file}。
  dws_field_values: {}
  dws_to_user_ids: []
  dws_to_chat: false
  dws_dd_from: "daily-reporter"
  dws_contents_dir: "runtime/dingtalk"
  gui_app_name: "DingTalk"
  # 可选：钉钉日志表单的链接；为空时要求已打开目标表单并聚焦正文编辑区。
  gui_report_url: ""
  gui_window_title_contains: ""
  gui_organization_name: ""
  gui_template_name: ""
  gui_editor_identifier: ""
  gui_submit_button_names: ["提交", "提交日志", "提交日报"]
  gui_operation_file: "runtime/dingtalk/gui-operations.json"
  timeout_seconds: 120

classification:
  labels_file: "runtime/classification/session_labels.yaml"
  auto_classify_before_run: true
  classify_on_startup: true
  background_interval_minutes: 60
  include_categories: ["work_group", "work_private", "colleague", "customer", "unknown"]
  exclude_categories: ["private_group", "friend", "family"]
  min_confidence: 0.0

runtime:
  state_file: "runtime/state.json"
  status_file: "runtime/status.json"
  drafts_dir: "runtime/drafts"
  logs_dir: "runtime/logs"
  lock_file: "runtime/run.lock"
  context_dir: "runtime/context"
"""


DEFAULT_PROFILE_TEXT = """# 让 AI 了解你的个人情况，用于写出更像你的钉钉工作日报。
name: ""
role: ""
department: ""
manager: ""
work_style: "简洁、务实、偏结果导向"
daily_report_style:
  language: "中文"
  tone: "专业、自然，不夸张"
  format: |
    今日工作：
    1.
    2.

    明日计划：
    1.
    2.

    风险/需协助：
    无
focus_projects: []
responsibilities: []
common_terms: []
avoid_phrases:
  - "深入推进"
  - "赋能"
privacy_rules:
  - "不要暴露微信联系人原始ID"
  - "不要包含与工作无关的私聊细节"
"""
