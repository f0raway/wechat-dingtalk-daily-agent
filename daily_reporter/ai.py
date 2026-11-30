from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

from .config import AIConfig
from .wechat_source import ChatMessage


def _profile_text(profile: dict[str, Any]) -> str:
    lines: list[str] = []
    for key, value in profile.items():
        lines.append(f"{key}: {value}")
    return "\n".join(lines)


def _messages_text(messages: list[ChatMessage]) -> str:
    lines = []
    for item in messages:
        kind = "群聊" if item.is_group else "私聊"
        lines.append(
            f"[{item.create_time.strftime('%H:%M')}] [{kind}] {item.session_name} / {item.sender}: {item.content}"
        )
    return "\n".join(lines)


def build_prompt(profile: dict[str, Any], messages: list[ChatMessage], previous_draft: str = "", feedback: str = "") -> list[dict[str, str]]:
    system = (
        "你是一个帮助用户撰写钉钉工作日报的助手。"
        "请从微信聊天记录中提炼真实工作事项，过滤闲聊、隐私和无关内容。"
        "输出要适合直接提交到钉钉日报，具体、克制、可执行。"
        "严格遵循个人画像中的日报格式、措辞偏好、禁用词和隐私规则。"
    )
    user = f"""个人画像:
{_profile_text(profile)}

今日微信工作上下文:
{_messages_text(messages) or "没有读取到聊天记录，请根据个人画像生成一份保守的日报草稿。"}
"""
    if previous_draft and feedback:
        user += f"""

上一版日报:
{previous_draft}

修改意见:
{feedback}

请基于修改意见输出新版日报，只输出日报正文。
"""
    else:
        user += "\n请输出日报正文，不要解释推理过程。"
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


class AIClient:
    def __init__(self, config: AIConfig):
        self.config = config

    def generate(self, profile: dict[str, Any], messages: list[ChatMessage], previous_draft: str = "", feedback: str = "") -> str:
        if not (self.config.api_key or os.getenv(self.config.api_key_env, "")):
            return fallback_report(messages, previous_draft, feedback)
        return self._chat(build_prompt(profile, messages, previous_draft, feedback), self.config.temperature)

    def _chat(self, messages: list[dict[str, str]], temperature: float) -> str:
        api_key = self.config.api_key or os.getenv(self.config.api_key_env, "")
        if not api_key:
            raise RuntimeError("AI API key is not configured")
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        response = requests.post(
            url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": self.config.model, "messages": messages, "temperature": temperature},
            timeout=self.config.timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        return data["choices"][0]["message"]["content"].strip()

    def analyze_session(
        self,
        profile: dict[str, Any],
        candidate: Any,
        messages: list[ChatMessage],
        existing_tasks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        history = "\n".join(
            f"[{item.create_time.isoformat()}] {item.sender}: {item.content}" for item in messages
        )
        prompt = f"""个人画像:
{_profile_text(profile)}

候选会话: {candidate.session_name} ({candidate.session_id})
最近摘要: {candidate.preview}
跨天消息:
{history or '无'}

已有工作台账（仅用于关联任务，不要把旧事项当成本次新进展）:
{json.dumps(existing_tasks[-50:], ensure_ascii=False)}

只输出 JSON，格式为:
{{"tasks":[{{"summary":"明确工作进展","source_time":"消息原始ISO时间","related_task_id":"已有task_id或空字符串","status":"updated"}}],"ambiguous":[{{"summary":"有工作线索但归属不清的事项","source_time":"消息原始ISO时间","reason":"原因"}}]}}
没有匹配内容时输出空数组。"""
        system = (
            "你是工作日报 Agent 的会话归属分析器。只提取消息中明确表达的任务分派、交付、客户反馈和实际进展，"
            "不猜测、不编造。过滤闲聊和私人事项；有工作线索但归属不清时放 ambiguous。"
            "source_time 必须逐字来自输入消息，related_task_id 只能来自已有台账。"
        )
        content = self._chat(
            [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            0.1,
        )
        data = _parse_json_object(content)
        if not isinstance(data.get("tasks", []), list) or not isinstance(data.get("ambiguous", []), list):
            raise ValueError("AI session analysis returned invalid task arrays")
        return data

    def generate_task_report(
        self,
        profile: dict[str, Any],
        tasks: list[dict[str, Any]],
        previous_draft: str = "",
        feedback: str = "",
    ) -> str:
        if not (self.config.api_key or os.getenv(self.config.api_key_env, "")):
            from .agent import WorkTask, fallback_agent_report

            return fallback_agent_report(
                [WorkTask(**task) for task in tasks], feedback=feedback, previous_draft=previous_draft
            )
        prompt = f"""个人画像:
{_profile_text(profile)}

已确认的工作事项台账（只能使用这些事项）:
{json.dumps(tasks, ensure_ascii=False)}

上一版草稿:
{previous_draft}

修改意见:
{feedback}

请生成或修改日报正文。只输出可提交到钉钉的正文，不要包含扫描进度、归属待确认事项或推理过程。"""
        return self._chat(
            [{"role": "system", "content": "你是克制、真实的日报撰写助手，不得补造台账之外的工作成果。"},
             {"role": "user", "content": prompt}],
            self.config.temperature,
        )


def _parse_json_object(content: str) -> dict[str, Any]:
    stripped = content.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*|\s*```$", "", stripped, flags=re.MULTILINE).strip()
    data = json.loads(stripped)
    if not isinstance(data, dict):
        raise ValueError("AI response must be a JSON object")
    return data


def fallback_report(messages: list[ChatMessage], previous_draft: str = "", feedback: str = "") -> str:
    if previous_draft and feedback:
        return previous_draft + f"\n\n根据反馈补充：{feedback}"
    sessions = []
    for item in messages:
        if item.session_name not in sessions:
            sessions.append(item.session_name)
    focus = "、".join(sessions[:5]) if sessions else "常规工作事项"
    return f"""今日工作：
1. 跟进并处理了 {focus} 相关沟通事项，整理关键信息并推进后续动作。
2. 根据当天沟通内容同步了任务进展，确认了优先级和待办边界。

明日计划：
1. 继续跟进今日未完成事项，推动相关问题闭环。
2. 按优先级整理输出材料，及时同步进展。

风险/需协助：
无"""
