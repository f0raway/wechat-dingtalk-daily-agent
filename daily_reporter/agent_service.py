from __future__ import annotations

import logging
import time as time_module
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .agent import AgentScanResult, AgentScanner, build_review_packet, fallback_agent_report
from .ai import AIClient
from .commands import write_text
from .config import AppConfig, load_profile
from .dingtalk import DingTalkSender, save_report
from .pipeline import PipelineTracker
from .review import Reviewer
from .service import run_lock, setup_logging


@dataclass
class AgentDraft:
    text: str
    review_text: str
    draft_path: Path
    review_path: Path
    result: AgentScanResult


def _review_at(config: AppConfig, now: datetime) -> datetime:
    hour, minute = [int(part) for part in config.agent.review_time.split(":", 1)]
    return datetime.combine(now.date(), time(hour, minute), tzinfo=now.tzinfo)


def scheduled_review_deadline(config: AppConfig, now: datetime) -> datetime:
    review_at = _review_at(config, now)
    if review_at <= now:
        return now + timedelta(minutes=config.agent.scan_timeout_minutes)
    return review_at


def _wait_for_scheduled_review(config: AppConfig, scheduled_start: datetime) -> None:
    review_at = _review_at(config, scheduled_start)
    delay = (review_at - datetime.now(scheduled_start.tzinfo)).total_seconds()
    if delay > 0:
        logging.info("agent draft is ready; waiting until %s for review notification", config.agent.review_time)
        time_module.sleep(delay)


def make_agent_draft(
    config: AppConfig,
    profile_path: str = "profile.yaml",
    *,
    now: datetime | None = None,
    deadline: datetime | None = None,
) -> AgentDraft:
    setup_logging(config.runtime.logs_dir)
    profile = load_profile(profile_path)
    timezone = ZoneInfo(config.schedule.timezone)
    current = now or datetime.now(timezone)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone)
    scan_deadline = deadline or current + timedelta(minutes=config.agent.scan_timeout_minutes)
    result = AgentScanner(config, profile).scan(current, scan_deadline)
    tasks = [asdict(task) for task in result.tasks]
    remaining_seconds = (scan_deadline - datetime.now(timezone)).total_seconds()
    if remaining_seconds <= config.ai.timeout_seconds + 0.5:
        draft = fallback_agent_report(result.tasks)
    else:
        try:
            draft = AIClient(config.ai).generate_task_report(profile, tasks)
        except Exception as exc:
            logging.exception("AI agent draft failed; using local task report")
            result.progress.warnings.append(f"AI 草稿失败，已使用本地工作台账生成 ({type(exc).__name__})")
            draft = fallback_agent_report(result.tasks)
    draft_path = save_report(config.runtime.drafts_dir, draft, "agent-draft", report_date=current.date())
    review_text = build_review_packet(draft, result)
    review_path = write_text(config.review.review_request_file, review_text)
    logging.info("agent draft saved: %s; review progress: %s", draft_path, config.agent.progress_file)
    return AgentDraft(draft, review_text, draft_path, review_path, result)


def run_agent_cycle(
    config: AppConfig,
    profile_path: str = "profile.yaml",
    *,
    now: datetime | None = None,
    scheduled: bool = False,
) -> Path:
    setup_logging(config.runtime.logs_dir)
    tracker = PipelineTracker(config.runtime.status_file, mode="agent")
    try:
        with run_lock(config.runtime.lock_file):
            current = now or datetime.now(ZoneInfo(config.schedule.timezone))
            if current.tzinfo is None:
                current = current.replace(tzinfo=ZoneInfo(config.schedule.timezone))
            deadline = scheduled_review_deadline(config, current) if scheduled else None
            tracker.start("read_wechat_messages", "Agent 初筛候选并读取选中的工作上下文")
            prepared = make_agent_draft(config, profile_path, now=current, deadline=deadline)
            tracker.complete(
                "read_wechat_messages",
                prepared.result.progress.coverage_note,
                agent_progress=config.agent.progress_file,
                agent_review=config.agent.review_file,
            )
            tracker.start("generate_draft", "根据已确认工作台账生成日报")
            tracker.complete("generate_draft", "日报和扫描覆盖进度已生成", draft=prepared.draft_path)
            draft = prepared.text
            review_text = prepared.review_text
            ai = AIClient(config.ai)
            reviewer = Reviewer(config.review)
            profile = load_profile(profile_path)
            tasks = [asdict(task) for task in prepared.result.tasks]
            revision_count = 0
            if scheduled:
                _wait_for_scheduled_review(config, current)
            while True:
                tracker.start("request_review", "等待你确认草稿和扫描覆盖范围")
                decision = reviewer.request_review(draft, display_text=review_text)
                if decision.approved:
                    tracker.complete("request_review", "本人已确认当天草稿")
                    tracker.start("save_final_report", "保存经本人确认的最终稿")
                    final_path = save_report(config.runtime.drafts_dir, draft, "final", report_date=current.date())
                    tracker.complete("save_final_report", "最终稿已保存", final_report=final_path)
                    if config.dingtalk.mode == "disabled":
                        tracker.skip("send_dingtalk", "钉钉提交已禁用")
                    else:
                        tracker.start("send_dingtalk", "通过已确认的提交适配器发送日报")
                        DingTalkSender(config.dingtalk).send(draft, final_path, approved=True)
                        tracker.complete("send_dingtalk", "钉钉提交适配器已返回", final_report=final_path)
                    tracker.done("Agent 日报流程完成")
                    return final_path
                revision_count += 1
                tracker.start("revise_from_feedback", f"根据第 {revision_count} 次反馈修改，不重新扫描私人会话")
                draft = ai.generate_task_report(profile, tasks, previous_draft=draft, feedback=decision.feedback)
                save_report(config.runtime.drafts_dir, draft, "agent-draft", report_date=current.date())
                review_text = build_review_packet(draft, prepared.result)
                prepared.review_path = write_text(config.review.review_request_file, review_text)
                tracker.complete("revise_from_feedback", "修改版草稿已生成")
    except Exception as exc:
        tracker.fail(tracker.current_step, exc)
        raise
