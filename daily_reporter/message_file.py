from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .ai import AIClient
from .config import AppConfig, load_profile
from .dingtalk import save_report
from .wechat_source import ChatMessage, limit_messages_for_ai


def read_message_file(path: Path, report_date: date, timezone: ZoneInfo) -> list[ChatMessage]:
    records = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(records, list):
        raise ValueError("message file must contain a JSON array")

    messages: list[ChatMessage] = []
    seen: set[ChatMessage] = set()
    for index, record in enumerate(records, 1):
        try:
            if not isinstance(record, dict) or type(record.get("is_group")) is not bool:
                raise ValueError
            fields = [record[key] for key in ("session_id", "session_name", "sender", "create_time", "content")]
            if not all(isinstance(value, str) for value in fields):
                raise ValueError
            session_id, session_name, sender, timestamp, content = (value.strip() for value in fields)
            if not session_id or not session_name or not content:
                raise ValueError
            if timestamp.endswith("Z"):
                timestamp = timestamp[:-1] + "+00:00"
            if "T" not in timestamp and " " not in timestamp:
                raise ValueError
            sent_at = datetime.fromisoformat(timestamp)
            sent_at = sent_at.astimezone(timezone) if sent_at.tzinfo else sent_at.replace(tzinfo=timezone)
        except (KeyError, ValueError, OverflowError):
            raise ValueError(f"invalid message at row {index}: check fields and ISO 8601 timestamp") from None

        if sent_at.date() == report_date:
            message = ChatMessage(session_id, session_name, record["is_group"], sender, sent_at, content)
            if message not in seen:
                seen.add(message)
                messages.append(message)

    if not messages:
        raise ValueError(f"no messages for report date {report_date.isoformat()} in {timezone.key}")
    return sorted(messages, key=lambda message: message.create_time)


def draft_from_message_file(
    config: AppConfig,
    profile_path: str,
    message_file: Path,
    report_date: date,
    *,
    use_ai: bool = False,
) -> Path:
    messages = read_message_file(message_file, report_date, ZoneInfo(config.schedule.timezone))
    if use_ai:
        if not (config.ai.api_key or os.getenv(config.ai.api_key_env)):
            raise ValueError(f"AI drafting requires the configured credential ({config.ai.api_key_env})")
        messages = limit_messages_for_ai(messages, config.wechat.max_messages)
        body = AIClient(config.ai).generate(load_profile(profile_path), messages)
    else:
        lines = ["## 工作事项（待整理）", ""]
        for message in messages:
            first, *rest = message.content.splitlines()
            lines.append(f"- {first}")
            lines.extend(f"  {line}" for line in rest)
        body = "\n".join(lines)
    report = f"# 工作日报草稿\n\n日报日期：{report_date.isoformat()}\n\n{body.strip()}\n"
    return save_report(config.runtime.drafts_dir, report, "file-draft", report_date=report_date)
