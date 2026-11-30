from __future__ import annotations

import json
import logging
import os
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .ai import AIClient
from .calendar import ensure_calendar_for_year, is_workday
from .classification import classify_sessions, filter_messages_by_labels
from .config import AppConfig, load_profile
from .context import save_context
from .dingtalk import DingTalkSender, save_report
from .pipeline import PipelineTracker
from .review import Reviewer
from .wechat_source import active_sessions_from_messages, limit_messages_for_ai, read_messages
from .wechat_source import list_sessions


def setup_logging(logs_dir: str) -> None:
    Path(logs_dir).mkdir(parents=True, exist_ok=True)
    log_path = str(Path(logs_dir) / "daily-reporter.log")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        if getattr(handler, "_daily_reporter_handler", False):
            if getattr(handler, "baseFilename", None) == str(Path(log_path).resolve()):
                return
            root.removeHandler(handler)
            handler.close()

    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler._daily_reporter_handler = True
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root.addHandler(handler)


def _load_state(path: str) -> dict:
    target = Path(path)
    if not target.exists():
        return {}
    return json.loads(target.read_text(encoding="utf-8"))


def _save_state(path: str, state: dict) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


@contextmanager
def run_lock(path: str):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise RuntimeError(f"another report run is active: {target}") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        yield
    finally:
        try:
            target.unlink()
        except FileNotFoundError:
            pass


def scheduled_time(config: AppConfig, now: datetime) -> datetime:
    value = config.agent.scan_time if config.agent.enabled else config.schedule.run_time
    hour, minute = [int(part) for part in value.split(":", 1)]
    return now.replace(hour=hour, minute=minute, second=0, microsecond=0)


def next_run_time(config: AppConfig, now: datetime) -> datetime:
    candidate = scheduled_time(config, now)
    if candidate <= now:
        candidate += timedelta(days=1)
    while not is_workday(candidate.date(), config.calendar):
        candidate += timedelta(days=1)
    return candidate


def should_run_now(config: AppConfig, now: datetime) -> bool:
    if not is_workday(now.date(), config.calendar):
        return False
    scheduled = scheduled_time(config, now)
    return scheduled <= now < scheduled + timedelta(minutes=1)


def should_catch_up_on_startup(config: AppConfig, now: datetime, state: dict) -> bool:
    if not config.schedule.run_on_startup_if_due:
        return False
    today = now.date().isoformat()
    if state.get("last_run_date") == today or not is_workday(now.date(), config.calendar):
        return False
    return now >= scheduled_time(config, now)


def make_draft(config: AppConfig, profile_path: str = "profile.yaml") -> Path:
    setup_logging(config.runtime.logs_dir)
    tracker = PipelineTracker(config.runtime.status_file, mode="draft")
    try:
        tracker.start("preflight", "初始化草稿生成任务")
        tracker.complete("preflight", "配置与日志初始化完成")
        tracker.start("load_profile", f"读取个人画像: {profile_path}")
        profile = load_profile(profile_path)
        tracker.complete("load_profile", f"个人画像字段数: {len(profile)}")
        tracker.start("read_wechat_messages", "读取微信聊天消息")
        raw_messages = read_messages(config.wechat)
        tracker.complete("read_wechat_messages", f"读取到 {len(raw_messages)} 条消息")
        tracker.start("save_raw_context", "保存未过滤的原始微信上下文")
        raw_md, raw_json = save_context(raw_messages, config.runtime.context_dir, kind="raw")
        tracker.complete("save_raw_context", "原始上下文已保存", raw_context_md=raw_md, raw_context_json=raw_json)
        if config.classification.auto_classify_before_run:
            tracker.start("classify_sessions", "刷新会话分类")
            labels = classify_sessions(
                active_sessions_from_messages(raw_messages), raw_messages, config.classification, config.ai, profile
            )
            tracker.complete("classify_sessions", f"会话标签共 {len(labels)} 个", labels_file=config.classification.labels_file)
        else:
            tracker.skip("classify_sessions", "配置关闭 auto_classify_before_run")
        tracker.start("filter_ai_context", "按会话标签筛选日报上下文")
        messages = filter_messages_by_labels(raw_messages, config.classification)
        filtered_count = len(messages)
        messages = limit_messages_for_ai(messages, config.wechat.max_messages)
        logging.info("draft context messages: %s", len(messages))
        limit_text = "不限制" if config.wechat.max_messages <= 0 else str(config.wechat.max_messages)
        tracker.complete("filter_ai_context", f"分类筛选后 {filtered_count} 条，AI 上下文限制 {limit_text}，实际使用 {len(messages)} 条")
        tracker.start("save_ai_context", "保存实际交给 AI 的上下文")
        ai_md, ai_json = save_context(messages, config.runtime.context_dir, kind="ai")
        tracker.complete("save_ai_context", "AI 上下文已保存", ai_context_md=ai_md, ai_context_json=ai_json)
        tracker.start("generate_draft", "生成日报初稿")
        draft = AIClient(config.ai).generate(profile, messages)
        draft_path = save_report(config.runtime.drafts_dir, draft, "draft")
        tracker.complete("generate_draft", "日报初稿已生成", draft=draft_path)
        for step in ["request_review", "revise_from_feedback", "save_final_report", "send_dingtalk", "update_state"]:
            tracker.skip(step, "draft 命令不执行该环节")
        tracker.done("草稿生成完成")
        return draft_path
    except Exception as exc:
        tracker.fail(tracker.current_step, exc)
        raise


def refresh_classification(config: AppConfig, profile_path: str = "profile.yaml") -> int:
    profile = load_profile(profile_path)
    messages = read_messages(config.wechat)
    labels = classify_sessions(active_sessions_from_messages(messages), messages, config.classification, config.ai, profile)
    logging.info("session labels: %s", len(labels))
    return len(labels)


def run_once(config: AppConfig, profile_path: str = "profile.yaml") -> Path:
    setup_logging(config.runtime.logs_dir)
    tracker = PipelineTracker(config.runtime.status_file, mode="run")
    try:
        tracker.start("preflight", "检查工作日配置并获取运行锁")
        ensure_calendar_for_year(datetime.now().year, config.calendar)
        with run_lock(config.runtime.lock_file):
            tracker.complete("preflight", f"运行锁已获取: {config.runtime.lock_file}")
            tracker.start("load_profile", f"读取个人画像: {profile_path}")
            profile = load_profile(profile_path)
            tracker.complete("load_profile", f"个人画像字段数: {len(profile)}")
            tracker.start("read_wechat_messages", "读取微信聊天消息")
            raw_messages = read_messages(config.wechat)
            tracker.complete("read_wechat_messages", f"读取到 {len(raw_messages)} 条消息")
            tracker.start("save_raw_context", "保存未过滤的原始微信上下文")
            raw_md, raw_json = save_context(raw_messages, config.runtime.context_dir, kind="raw")
            logging.info("raw context saved: %s %s", raw_md, raw_json)
            tracker.complete("save_raw_context", "原始上下文已保存", raw_context_md=raw_md, raw_context_json=raw_json)
            if config.classification.auto_classify_before_run:
                tracker.start("classify_sessions", "刷新会话分类")
                labels = classify_sessions(
                    active_sessions_from_messages(raw_messages), raw_messages, config.classification, config.ai, profile
                )
                tracker.complete("classify_sessions", f"会话标签共 {len(labels)} 个", labels_file=config.classification.labels_file)
            else:
                tracker.skip("classify_sessions", "配置关闭 auto_classify_before_run")
            tracker.start("filter_ai_context", "按会话标签筛选日报上下文")
            messages = filter_messages_by_labels(raw_messages, config.classification)
            filtered_count = len(messages)
            messages = limit_messages_for_ai(messages, config.wechat.max_messages)
            logging.info("report context messages: %s", len(messages))
            limit_text = "不限制" if config.wechat.max_messages <= 0 else str(config.wechat.max_messages)
            tracker.complete("filter_ai_context", f"分类筛选后 {filtered_count} 条，AI 上下文限制 {limit_text}，实际使用 {len(messages)} 条")
            tracker.start("save_ai_context", "保存实际交给 AI 的上下文")
            context_md, context_json = save_context(messages, config.runtime.context_dir, kind="ai")
            logging.info("ai context saved: %s %s", context_md, context_json)
            tracker.complete("save_ai_context", "AI 上下文已保存", ai_context_md=context_md, ai_context_json=context_json)
            ai = AIClient(config.ai)
            reviewer = Reviewer(config.review)
            sender = DingTalkSender(config.dingtalk)

            tracker.start("generate_draft", "生成日报初稿")
            draft = ai.generate(profile, messages)
            draft_path = save_report(config.runtime.drafts_dir, draft, "draft")
            tracker.complete("generate_draft", "日报初稿已生成", draft=draft_path)
            revision_count = 0
            while True:
                tracker.start("request_review", "等待你确认初稿或给出修改意见")
                decision = reviewer.request_review(draft)
                if decision.approved:
                    tracker.complete("request_review", "你已确认日报")
                    tracker.start("save_final_report", "保存最终日报")
                    final_path = save_report(config.runtime.drafts_dir, draft, "final")
                    tracker.complete("save_final_report", "最终日报已保存", final_report=final_path)
                    if config.dingtalk.mode == "disabled":
                        tracker.skip("send_dingtalk", "钉钉发送暂未启用；流程停在微信确认和最终稿保存")
                        logging.info("dingtalk sending disabled; final report saved: %s", final_path)
                    else:
                        tracker.start("send_dingtalk", "发送钉钉日报")
                        sender.send(draft, final_path, approved=True)
                        logging.info("daily report sent: %s", final_path)
                        tracker.complete("send_dingtalk", "钉钉发送环节完成", final_report=final_path)
                    tracker.start("update_state", "本次 run 命令无需更新 daemon 日期状态")
                    tracker.complete("update_state", "运行状态已记录")
                    tracker.done("日报流程完成")
                    return final_path
                tracker.complete("request_review", "收到修改意见，准备重写草稿")
                revision_count += 1
                tracker.start("revise_from_feedback", f"第 {revision_count} 次按反馈修改日报")
                draft = ai.generate(profile, messages, draft, decision.feedback)
                draft_path = save_report(config.runtime.drafts_dir, draft, "draft")
                tracker.complete("revise_from_feedback", "修改版草稿已生成", draft=draft_path)
    except Exception as exc:
        tracker.fail(tracker.current_step, exc)
        raise


def run_daemon(config: AppConfig, profile_path: str = "profile.yaml") -> None:
    setup_logging(config.runtime.logs_dir)
    tracker = PipelineTracker(config.runtime.status_file, mode="daemon")
    tz = ZoneInfo(config.schedule.timezone)
    state = _load_state(config.runtime.state_file)
    ensure_calendar_for_year(datetime.now(tz).year, config.calendar)
    logging.info("daily reporter daemon started")
    tracker.write_message(f"后台守护进程已启动，下一次运行: {next_run_time(config, datetime.now(tz)).strftime('%Y-%m-%d %H:%M %Z')}")
    startup_checked = False
    last_classified_at: datetime | None = None

    while True:
        now = datetime.now(tz)
        today = now.date().isoformat()
        should_classify = not config.agent.enabled and config.classification.classify_on_startup and last_classified_at is None
        if last_classified_at is not None:
            should_classify = should_classify or now - last_classified_at >= timedelta(
                minutes=config.classification.background_interval_minutes
            )
        if should_classify:
            try:
                tracker.start("classify_sessions", "后台定期刷新会话分类")
                refresh_classification(config, profile_path)
                last_classified_at = now
                tracker.complete("classify_sessions", "后台会话分类刷新完成", labels_file=config.classification.labels_file)
            except Exception:
                tracker.fail("classify_sessions", RuntimeError("background session classification failed"))
                logging.exception("session classification failed")
        due = should_run_now(config, now) or (not startup_checked and should_catch_up_on_startup(config, now, state))
        startup_checked = True
        if due and state.get("last_run_date") != today:
            try:
                if config.agent.enabled:
                    from .agent_service import run_agent_cycle

                    final_path = run_agent_cycle(config, profile_path, now=now, scheduled=True)
                else:
                    final_path = run_once(config, profile_path)
                state["last_run_date"] = today
                state["last_report"] = str(final_path)
                _save_state(config.runtime.state_file, state)
                tracker = PipelineTracker(config.runtime.status_file, mode="daemon")
                tracker.start("update_state", "保存后台运行日期和最终稿路径")
                tracker.complete("update_state", "后台运行状态已更新", final_report=final_path, state_file=config.runtime.state_file)
                tracker.done(f"后台任务完成，下一次运行: {next_run_time(config, now).strftime('%Y-%m-%d %H:%M %Z')}")
            except Exception:
                logging.exception("daily report run failed")
                tracker.fail(tracker.current_step, RuntimeError("daily report run failed"))
        time.sleep(20)
