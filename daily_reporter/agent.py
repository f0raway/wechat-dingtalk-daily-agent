from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .ai import AIClient
from .classification import load_labels
from .config import AppConfig
from .wechat_source import ChatCandidate, ChatMessage, discover_recent_sessions, read_session_messages


@dataclass
class WorkTask:
    task_id: str
    session_name: str
    summary: str
    source_time: str
    first_source_time: str = ""
    status: str = "updated"


@dataclass
class AmbiguousWork:
    session_name: str
    summary: str
    source_time: str
    reason: str


@dataclass
class ScanProgress:
    status: str = "pending"
    started_at: str = ""
    deadline: str = ""
    discovered: int = 0
    selected: int = 0
    scanned: int = 0
    current_session: str = ""
    last_scanned_session: str = ""
    covered_sessions: list[str] = field(default_factory=list)
    uncovered_sessions: list[str] = field(default_factory=list)
    partial: bool = False
    coverage_note: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class AgentScanResult:
    tasks: list[WorkTask]
    ambiguous: list[AmbiguousWork]
    progress: ScanProgress


def _atomic_write(path: str | Path, content: str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target.parent, 0o700)
    except OSError:
        pass
    fd, temporary_name = tempfile.mkstemp(prefix=".agent-", dir=target.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _save_json(path: str | Path, value: Any) -> Path:
    return _atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def load_work_ledger(path: str | Path) -> list[WorkTask]:
    target = Path(path)
    if not target.exists():
        return []
    data = json.loads(target.read_text(encoding="utf-8"))
    rows = data.get("tasks", []) if isinstance(data, dict) else []
    tasks: list[WorkTask] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        summary = str(row.get("summary", "")).strip()
        source_time = str(row.get("source_time", "")).strip()
        if not summary or not source_time:
            continue
        tasks.append(
            WorkTask(
                task_id=str(row.get("task_id", "")),
                session_name=str(row.get("session_name", "")),
                summary=summary,
                source_time=source_time,
                first_source_time=str(row.get("first_source_time", source_time)),
                status=str(row.get("status", "updated")),
            )
        )
    return tasks


def save_work_ledger(path: str | Path, tasks: list[WorkTask]) -> Path:
    # Deliberately persist only confirmed work metadata, never raw private conversations.
    return _save_json(path, {"version": 1, "tasks": [asdict(task) for task in tasks]})


def _keyword_hits(text: str, keywords: list[str]) -> list[str]:
    lowered = text.casefold()
    return [keyword for keyword in keywords if keyword.casefold() in lowered]


def _task_tokens(text: str) -> set[str]:
    normalized = re.sub(r"\s+", "", text.casefold())
    words = set(re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]{2,}", normalized))
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]", normalized))
    grams = {chinese[index : index + 2] for index in range(max(0, len(chinese) - 1))}
    return words | grams


def _related_task(task: WorkTask, summary: str, session_name: str, ledger: list[WorkTask]) -> WorkTask | None:
    best: tuple[float, WorkTask] | None = None
    tokens = _task_tokens(summary)
    for existing in ledger:
        if existing.session_name != session_name:
            continue
        if existing.task_id == task.task_id and task.task_id:
            return existing
        other = _task_tokens(existing.summary)
        union = tokens | other
        overlap = len(tokens & other) / len(union) if union else 0.0
        similarity = difflib.SequenceMatcher(None, summary, existing.summary).ratio()
        score = max(overlap, similarity)
        if score >= 0.28 and (best is None or score > best[0]):
            best = (score, existing)
    return best[1] if best else None


def _source_on_report_date(source_time: str, current: datetime) -> bool:
    try:
        source = datetime.fromisoformat(source_time)
    except ValueError:
        return False
    if source.tzinfo is None:
        source = source.replace(tzinfo=current.tzinfo)
    return source.astimezone(current.tzinfo).date() == current.date()


def _new_task(candidate: ChatCandidate, message: ChatMessage) -> WorkTask:
    summary = message.content.strip()[:240]
    source_time = message.create_time.isoformat()
    digest = hashlib.sha256(f"{candidate.session_id}|{summary}".encode("utf-8")).hexdigest()[:16]
    return WorkTask(
        task_id=f"task_{digest}",
        session_name=candidate.session_name,
        summary=summary,
        source_time=source_time,
        first_source_time=source_time,
    )


def _merge_task(task: WorkTask, ledger: list[WorkTask]) -> WorkTask:
    related = _related_task(task, task.summary, task.session_name, ledger)
    if related is None:
        ledger.append(task)
        return task
    if not related.first_source_time:
        related.first_source_time = task.first_source_time or task.source_time
    if task.source_time < related.source_time:
        related.first_source_time = min(related.first_source_time, task.source_time)
        return related
    related.summary = task.summary
    related.source_time = task.source_time
    related.status = task.status
    return related


class AgentScanner:
    def __init__(self, config: AppConfig, profile: dict[str, Any]) -> None:
        self.config = config
        self.profile = profile
        self.ai = AIClient(config.ai)
        self.labels = load_labels(config.classification.labels_file)
        self.progress_path = Path(config.agent.progress_file)

    def _candidate_score(self, candidate: ChatCandidate) -> tuple[int, float]:
        text = f"{candidate.session_name} {candidate.preview}"
        score = 5 * len(_keyword_hits(text, self.config.agent.work_keywords))
        familiar = set(self.config.agent.familiar_sessions)
        if candidate.session_id in familiar or candidate.session_name in familiar:
            score += 20
        label = self.labels.get(candidate.session_id)
        if label:
            if label.category in self.config.classification.include_categories:
                score += 8
            if label.category in self.config.classification.exclude_categories:
                score -= 12
        return score, candidate.last_message_time.timestamp()

    def scan(self, now: datetime | None = None, deadline: datetime | None = None) -> AgentScanResult:
        timezone = ZoneInfo(self.config.schedule.timezone)
        current = now or datetime.now(timezone)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone)
        if deadline is None:
            deadline = current + timedelta(minutes=self.config.agent.scan_timeout_minutes)
        budget_seconds = max(0.0, (deadline - current).total_seconds())
        started_monotonic = time.monotonic()
        ledger = load_work_ledger(self.config.agent.ledger_file)
        candidates = discover_recent_sessions(
            self.config.wechat,
            current,
            since=current - timedelta(hours=self.config.agent.candidate_lookback_hours),
        )
        candidates.sort(key=self._candidate_score, reverse=True)
        selected = candidates[: self.config.agent.max_candidates]
        progress = ScanProgress(
            status="scanning",
            started_at=current.isoformat(),
            deadline=deadline.isoformat(),
            discovered=len(candidates),
            selected=len(selected),
            uncovered_sessions=[item.session_name for item in candidates[self.config.agent.max_candidates :]],
        )
        _save_json(self.progress_path, asdict(progress))
        confirmed: list[WorkTask] = []
        ambiguous: list[AmbiguousWork] = []
        for candidate in selected:
            if time.monotonic() - started_monotonic >= budget_seconds:
                break
            progress.current_session = candidate.session_name
            _save_json(self.progress_path, asdict(progress))
            clues = _keyword_hits(
                f"{candidate.session_name} {candidate.preview}", self.config.agent.work_keywords
            )
            familiar = candidate.session_id in self.config.agent.familiar_sessions or candidate.session_name in self.config.agent.familiar_sessions
            limit = self.config.agent.max_messages_per_session if clues or familiar else self.config.agent.unknown_session_message_limit
            try:
                messages = read_session_messages(
                    self.config.wechat,
                    candidate.session_id,
                    since=current - timedelta(days=self.config.agent.task_lookback_days),
                    end=current,
                    limit=limit,
                )
                remaining_seconds = max(0.0, budget_seconds - (time.monotonic() - started_monotonic))
                tasks, uncertain = self._analyze(candidate, messages, ledger, progress, remaining_seconds)
            except Exception as exc:
                logging.exception("agent candidate scan failed: %s", candidate.session_id)
                progress.warnings.append(f"{candidate.session_name}: {type(exc).__name__}")
                progress.current_session = ""
                _save_json(self.progress_path, asdict(progress))
                continue
            for task in tasks:
                merged = _merge_task(task, ledger)
                if _source_on_report_date(merged.source_time, current):
                    confirmed.append(merged)
            ambiguous.extend(item for item in uncertain if _source_on_report_date(item.source_time, current))
            progress.scanned += 1
            progress.last_scanned_session = candidate.session_name
            progress.covered_sessions.append(candidate.session_name)
            progress.current_session = ""
            _save_json(self.progress_path, asdict(progress))

        covered = set(progress.covered_sessions)
        progress.uncovered_sessions.extend(item.session_name for item in selected if item.session_name not in covered)
        progress.partial = progress.scanned < len(selected) or len(selected) < len(candidates)
        progress.status = "partial" if progress.partial else "completed"
        progress.coverage_note = self._coverage_note(progress, current)
        save_work_ledger(self.config.agent.ledger_file, ledger)
        _save_json(self.progress_path, asdict(progress))
        self._save_review(ambiguous, progress)
        return AgentScanResult(confirmed, ambiguous, progress)

    def _coverage_note(self, progress: ScanProgress, current: datetime) -> str:
        note = (
            f"最近 {self.config.agent.candidate_lookback_hours} 小时内发现 {progress.discovered} 个活跃会话；"
            f"已扫描 {progress.scanned}/{progress.selected} 个候选，跨天上下文回溯 {self.config.agent.task_lookback_days} 天。"
        )
        if progress.partial:
            remaining = max(progress.discovered - progress.scanned, 0)
            note += f" {self.config.agent.review_time} 前未全部覆盖，剩余约 {remaining} 个会话；最后扫描：{progress.last_scanned_session or '无'}。"
        else:
            note += " 本轮候选已在时间预算内覆盖。"
        return note

    def _privacy_excluded(self, candidate: ChatCandidate) -> bool:
        familiar = candidate.session_id in self.config.agent.familiar_sessions or candidate.session_name in self.config.agent.familiar_sessions
        label = self.labels.get(candidate.session_id)
        excluded = set(self.config.classification.exclude_categories) | {"private_group", "friend", "family"}
        return not familiar and label is not None and label.category in excluded

    def _analyze(
        self,
        candidate: ChatCandidate,
        messages: list[ChatMessage],
        ledger: list[WorkTask],
        progress: ScanProgress,
        remaining_seconds: float,
    ) -> tuple[list[WorkTask], list[AmbiguousWork]]:
        if (
            not self._privacy_excluded(candidate)
            and self.config.agent.use_ai_analysis
            and remaining_seconds > self.config.ai.timeout_seconds + 0.5
        ):
            try:
                tasks, ambiguous = self._analyze_with_ai(candidate, messages, ledger)
                return self._privacy_guard(candidate, tasks, ambiguous)
            except Exception as exc:
                logging.exception("AI session analysis failed; using local rules")
                progress.warnings.append(
                    f"{candidate.session_name}: AI 分析失败，已使用本地规则 ({type(exc).__name__})"
                )
        tasks, ambiguous = self._analyze_locally(candidate, messages)
        return self._privacy_guard(candidate, tasks, ambiguous)

    def _privacy_guard(
        self,
        candidate: ChatCandidate,
        tasks: list[WorkTask],
        ambiguous: list[AmbiguousWork],
    ) -> tuple[list[WorkTask], list[AmbiguousWork]]:
        label = self.labels.get(candidate.session_id)
        if not self._privacy_excluded(candidate):
            return tasks, ambiguous
        converted = [
            AmbiguousWork(
                session_name=task.session_name,
                summary=task.summary,
                source_time=task.source_time,
                reason=f"会话已标记为 {label.category}，工作归属需人工确认",
            )
            for task in tasks
        ]
        return [], converted + ambiguous

    def _analyze_locally(
        self,
        candidate: ChatCandidate,
        messages: list[ChatMessage],
    ) -> tuple[list[WorkTask], list[AmbiguousWork]]:
        tasks: list[WorkTask] = []
        ambiguous: list[AmbiguousWork] = []
        familiar = candidate.session_id in self.config.agent.familiar_sessions or candidate.session_name in self.config.agent.familiar_sessions
        for message in reversed(messages[-self.config.agent.max_messages_per_session :]):
            hits = _keyword_hits(message.content, self.config.agent.work_keywords)
            if hits:
                tasks.append(_new_task(candidate, message))
            elif familiar and _keyword_hits(message.content, ["确认", "完成", "明天", "明早", "后续", "待办"]):
                ambiguous.append(
                    AmbiguousWork(
                        session_name=candidate.session_name,
                        summary=message.content[:240],
                        source_time=message.create_time.isoformat(),
                        reason="熟悉工作会话中有进展线索，但本地规则无法确认任务归属",
                    )
                )
            if len(tasks) >= 5:
                break
        label = self.labels.get(candidate.session_id)
        if not candidate.is_group and not familiar and (label is None or label.category in {"", "unknown"}):
            converted = [
                AmbiguousWork(
                    session_name=task.session_name,
                    summary=task.summary,
                    source_time=task.source_time,
                    reason="新私聊的工作归属缺少本地证据，需人工确认或启用 AI 判断",
                )
                for task in tasks
            ]
            return [], converted + ambiguous[:10]
        return tasks, ambiguous[:10]

    def _analyze_with_ai(
        self,
        candidate: ChatCandidate,
        messages: list[ChatMessage],
        ledger: list[WorkTask],
    ) -> tuple[list[WorkTask], list[AmbiguousWork]]:
        data = self.ai.analyze_session(self.profile, candidate, messages, [asdict(task) for task in ledger])
        valid_times = {message.create_time.isoformat() for message in messages}
        valid_task_ids = {task.task_id for task in ledger}
        tasks: list[WorkTask] = []
        for row in data.get("tasks", [])[:5]:
            summary = str(row.get("summary", "")).strip()[:240]
            source_time = str(row.get("source_time", "")).strip()
            if not summary or source_time not in valid_times:
                continue
            task_id = str(row.get("related_task_id", "")).strip()
            if task_id not in valid_task_ids:
                task_id = f"task_{hashlib.sha256(f'{candidate.session_id}|{summary}'.encode()).hexdigest()[:16]}"
            tasks.append(
                WorkTask(
                    task_id=task_id,
                    session_name=candidate.session_name,
                    summary=summary,
                    source_time=source_time,
                    first_source_time=source_time,
                    status=str(row.get("status", "updated"))[:40],
                )
            )
        ambiguous = [
            AmbiguousWork(
                session_name=candidate.session_name,
                summary=str(row.get("summary", "")).strip()[:240],
                source_time=str(row.get("source_time", "")).strip(),
                reason=str(row.get("reason", "归属待人工确认")).strip()[:200],
            )
            for row in data.get("ambiguous", [])[:10]
            if row.get("summary") and str(row.get("source_time", "")).strip() in valid_times
        ]
        return tasks, ambiguous

    def _save_review(self, ambiguous: list[AmbiguousWork], progress: ScanProgress) -> None:
        lines = ["# 日报 Agent 审阅区", "", progress.coverage_note, "", "## 归属待确认", ""]
        if not ambiguous:
            lines.append("无")
        for item in ambiguous:
            lines.extend(
                [
                    f"- **{item.summary}**",
                    f"  - 来源：{item.session_name} / {item.source_time}",
                    f"  - 原因：{item.reason}",
                ]
            )
        if progress.uncovered_sessions:
            lines.extend(["", "## 尚未覆盖", ""])
            lines.extend(f"- {name}" for name in progress.uncovered_sessions)
        if progress.warnings:
            lines.extend(["", "## 扫描警告", ""])
            lines.extend(f"- {warning}" for warning in progress.warnings)
        _atomic_write(self.config.agent.review_file, "\n".join(lines) + "\n")


def fallback_agent_report(tasks: list[WorkTask], feedback: str = "", previous_draft: str = "") -> str:
    if previous_draft and feedback:
        return previous_draft + f"\n\n根据反馈补充：{feedback}"
    unique: list[WorkTask] = []
    seen: set[str] = set()
    for task in tasks:
        if task.task_id not in seen:
            unique.append(task)
            seen.add(task.task_id)
    if unique:
        completed = "\n".join(f"{index}. {task.summary}" for index, task in enumerate(unique[:8], start=1))
        plans = "\n".join(f"{index}. 继续跟进：{task.summary}" for index, task in enumerate(unique[:3], start=1))
    else:
        completed = "1. 本轮未发现可明确归属的工作进展，请结合审阅区补充。"
        plans = "1. 核对未覆盖会话和待确认事项后补充后续计划。"
    return f"""今日工作：
{completed}

明日计划：
{plans}

风险/需协助：
无"""


def build_review_packet(draft: str, result: AgentScanResult) -> str:
    lines = [draft, "", "---", "## 扫描进度（不会提交到钉钉）", result.progress.coverage_note]
    if result.ambiguous:
        lines.extend(["", "## 归属待确认（不会写入工作台账或提交到钉钉）"])
        for item in result.ambiguous:
            lines.append(f"- {item.summary}（{item.session_name} / {item.source_time}）：{item.reason}")
    if result.progress.warnings:
        lines.extend(["", "## 警告", *[f"- {item}" for item in result.progress.warnings]])
    return "\n".join(lines)
