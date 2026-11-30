from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
import yaml

from .config import AIConfig, ClassificationConfig
from .wechat_source import ChatMessage, ChatSession


@dataclass(frozen=True)
class SessionLabel:
    session_id: str
    session_name: str
    category: str
    confidence: float
    reason: str
    updated_at: str


WORK_KEYWORDS = ("项目", "客户", "工作", "需求", "开发", "测试", "上线", "会议", "交付", "运营", "安服", "集团")
PRIVATE_GROUP_KEYWORDS = ("家", "亲友", "同学", "朋友", "闲聊", "拼车", "小区", "业主")
FAMILY_KEYWORDS = ("爸", "妈", "爸爸", "妈妈", "老婆", "老公", "家人", "姐姐", "哥哥", "弟弟", "妹妹")
CUSTOMER_KEYWORDS = ("客户", "集团", "公司", "能源", "银行", "医院", "学校")


def load_labels(path: str) -> dict[str, SessionLabel]:
    target = Path(path)
    if not target.exists():
        return {}
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    sessions = data.get("sessions", {})
    labels: dict[str, SessionLabel] = {}
    for key, value in sessions.items():
        labels[key] = SessionLabel(
            session_id=key,
            session_name=str(value.get("session_name", key)),
            category=str(value.get("category", "") or ""),
            confidence=float(value.get("confidence", 0)),
            reason=str(value.get("reason", "")),
            updated_at=str(value.get("updated_at", "")),
        )
    return labels


def save_labels(path: str, labels: dict[str, SessionLabel]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now().isoformat(sep=" ", timespec="seconds"),
        "categories": {
            "work_group": "工作群",
            "work_private": "工作私聊",
            "colleague": "同事",
            "customer": "客户",
            "private_group": "私人群",
            "friend": "朋友",
            "family": "家人",
            "unknown": "未知",
        },
        "sessions": {
            key: {
                "session_name": value.session_name,
                "category": value.category,
                "confidence": float(value.confidence),
                "reason": value.reason,
                "updated_at": value.updated_at,
            }
            for key, value in sorted(labels.items(), key=lambda item: item[1].session_name)
        },
    }
    target.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return target


def classify_sessions(
    sessions: list[ChatSession],
    messages: list[ChatMessage],
    config: ClassificationConfig,
    ai_config: AIConfig,
    profile: dict[str, Any] | None = None,
) -> dict[str, SessionLabel]:
    existing = load_labels(config.labels_file)
    session_map = {session.session_id: session for session in sessions}
    labels = _merge_existing_labels(existing, session_map)
    pending = [
        session
        for session in sessions
        if session.session_id not in labels or not labels[session.session_id].category.strip()
    ]
    if pending:
        new_labels = _classify_with_ai(pending, messages, ai_config, profile or {})
        if new_labels is None:
            new_labels = {session.session_id: _heuristic_label(session) for session in pending}
        labels.update(new_labels)
    save_labels(config.labels_file, labels)
    return labels


def filter_messages_by_labels(
    messages: list[ChatMessage],
    config: ClassificationConfig,
) -> list[ChatMessage]:
    labels = load_labels(config.labels_file)
    if not labels:
        return messages
    include = set(config.include_categories)
    exclude = set(config.exclude_categories)
    filtered: list[ChatMessage] = []
    for message in messages:
        label = labels.get(message.session_id)
        if not label:
            filtered.append(message)
            continue
        if label.confidence < config.min_confidence:
            filtered.append(message)
            continue
        if label.category in exclude:
            continue
        if include and label.category not in include:
            continue
        filtered.append(message)
    return filtered


def _heuristic_label(session: ChatSession) -> SessionLabel:
    name = session.session_name or session.session_id
    if session.is_group:
        if _contains_any(name, PRIVATE_GROUP_KEYWORDS):
            category, confidence, reason = "private_group", 0.65, "群名命中私人关键词"
        elif _contains_any(name, WORK_KEYWORDS):
            category, confidence, reason = "work_group", 0.72, "群名命中工作关键词"
        else:
            category, confidence, reason = "unknown", 0.35, "无明显关键词"
    else:
        if _contains_any(name, FAMILY_KEYWORDS):
            category, confidence, reason = "family", 0.75, "联系人名命中家人关键词"
        elif _contains_any(name, CUSTOMER_KEYWORDS):
            category, confidence, reason = "customer", 0.68, "联系人名命中客户关键词"
        elif _contains_any(name, WORK_KEYWORDS):
            category, confidence, reason = "work_private", 0.65, "联系人名命中工作关键词"
        else:
            category, confidence, reason = "unknown", 0.35, "无明显关键词"
    return SessionLabel(
        session_id=session.session_id,
        session_name=session.session_name,
        category=category,
        confidence=confidence,
        reason=reason,
        updated_at=datetime.now().isoformat(sep=" ", timespec="seconds"),
    )


def _merge_existing_labels(
    existing: dict[str, SessionLabel],
    session_map: dict[str, ChatSession],
) -> dict[str, SessionLabel]:
    labels: dict[str, SessionLabel] = {}
    for session_id, label in existing.items():
        session = session_map.get(session_id)
        session_name = session.session_name if session else label.session_name
        labels[session_id] = SessionLabel(
            session_id=session_id,
            session_name=session_name,
            category=label.category,
            confidence=label.confidence,
            reason=label.reason,
            updated_at=label.updated_at,
        )
    return labels


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword.lower() in text.lower() for keyword in keywords)


def _classify_with_ai(
    sessions: list[ChatSession],
    messages: list[ChatMessage],
    config: AIConfig,
    profile: dict[str, Any],
) -> dict[str, SessionLabel] | None:
    api_key = config.api_key or os.getenv(config.api_key_env, "")
    if not api_key:
        return None

    examples = _classification_context(sessions, messages)
    prompt = f"""请根据会话名称、消息摘要和用户画像判断每个微信会话类别。
类别只能是: work_group, work_private, colleague, customer, private_group, friend, family, unknown。
返回 JSON 对象，key 为 session_id，value 包含 category, confidence(0-1), reason。

用户画像:
{profile}

会话上下文:
{examples}
"""
    try:
        response = requests.post(
            config.base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": config.model,
                "messages": [
                    {"role": "system", "content": "你是微信会话分类器，只输出 JSON。"},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0,
            },
            timeout=config.timeout_seconds,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"].strip()
        raw = json.loads(_strip_json_fence(content))
    except Exception:
        return None

    now = datetime.now().isoformat(sep=" ", timespec="seconds")
    session_map = {session.session_id: session for session in sessions}
    labels: dict[str, SessionLabel] = {}
    for session_id, item in raw.items():
        session = session_map.get(session_id)
        if not session:
            continue
        labels[session_id] = SessionLabel(
            session_id=session_id,
            session_name=session.session_name,
            category=str(item.get("category", "unknown")),
            confidence=float(item.get("confidence", 0.5)),
            reason=str(item.get("reason", "AI 分类")),
            updated_at=now,
        )
    return labels or None


def _classification_context(sessions: list[ChatSession], messages: list[ChatMessage]) -> str:
    by_session: dict[str, list[str]] = {}
    for message in messages[-300:]:
        by_session.setdefault(message.session_id, []).append(message.content[:120])
    lines = []
    for session in sessions[:80]:
        snippets = " / ".join(by_session.get(session.session_id, [])[-5:])
        kind = "group" if session.is_group else "private"
        lines.append(f"- id={session.session_id}; name={session.session_name}; type={kind}; snippets={snippets}")
    return "\n".join(lines)


def _strip_json_fence(text: str) -> str:
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        return "\n".join(lines)
    return text
