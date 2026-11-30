from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .commands import write_text
from .wechat_source import ChatMessage


def format_messages_markdown(messages: list[ChatMessage], title: str = "WeChat Context") -> str:
    lines = [f"# {title}", ""]
    if not messages:
        lines.append("_No messages found in the selected window._")
        return "\n".join(lines) + "\n"

    current_session = None
    for item in messages:
        if item.session_name != current_session:
            current_session = item.session_name
            kind = "群聊" if item.is_group else "私聊"
            lines.extend(["", f"## {item.session_name} ({kind})", ""])
        timestamp = item.create_time.strftime("%Y-%m-%d %H:%M:%S")
        sender = item.sender or "unknown"
        lines.append(f"- `{timestamp}` **{sender}**: {item.content}")
    return "\n".join(lines) + "\n"


def messages_to_jsonable(messages: list[ChatMessage]) -> list[dict]:
    return [
        {
            "session_id": item.session_id,
            "session_name": item.session_name,
            "is_group": item.is_group,
            "sender": item.sender,
            "create_time": item.create_time.isoformat(sep=" ", timespec="seconds"),
            "content": item.content,
        }
        for item in messages
    ]


def save_context(
    messages: list[ChatMessage],
    context_dir: str,
    now: datetime | None = None,
    kind: str = "raw",
) -> tuple[Path, Path]:
    current = now or datetime.now()
    stamp = current.strftime("%Y-%m-%d-%H%M%S")
    base = Path(context_dir)
    safe_kind = "".join(ch for ch in kind if ch.isalnum() or ch in ("-", "_")) or "raw"
    md_path = base / f"{stamp}-{safe_kind}-wechat-context.md"
    json_path = base / f"{stamp}-{safe_kind}-wechat-context.json"
    write_text(md_path, format_messages_markdown(messages, f"WeChat Context ({safe_kind})"))
    write_text(json_path, json.dumps(messages_to_jsonable(messages), ensure_ascii=False, indent=2))
    return md_path, json_path
