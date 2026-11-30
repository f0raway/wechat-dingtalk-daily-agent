from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .calendar import refresh_cn_calendar
from .classification import filter_messages_by_labels
from .config import AppConfig, load_config, validate_config, write_default_files
from .context import save_context
from .dingtalk import DingTalkSender
from .doctor import run_doctor
from .mac_report import TIMEZONE, is_scheduled_workday, prepare_mac_report
from .message_file import draft_from_message_file
from .openclaw_weixin import bind_conversation, login_with_qr
from .pipeline import load_pipeline_status, pipeline_plan
from .recipes import RECIPES, recipe_text
from .service import make_draft, next_run_time, refresh_classification, run_daemon, run_once
from .selftest import run_self_test
from .startup import install_startup_task, uninstall_startup_task
from .wechat_source import check_message_databases, limit_messages_for_ai, list_sessions, locate_db_storage, read_messages


def cmd_init(args: argparse.Namespace) -> int:
    write_default_files(args.config, args.profile)
    print(f"Created defaults if missing: {args.config}, {args.profile}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    validate_config(config)
    print(f"Config OK: {args.config}")
    return 0


def cmd_calendar_refresh(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    year = args.year or datetime.now().year
    path = refresh_cn_calendar(year, config.calendar)
    print(f"Calendar saved: {path}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    db_storage = locate_db_storage(config.wechat.decrypted_db_dir)
    messages = read_messages(config.wechat)
    now = datetime.now(ZoneInfo(config.schedule.timezone))
    pipeline_status = load_pipeline_status(config.runtime.status_file)
    print(f"Config OK: {args.config}")
    print(f"db_storage: {db_storage}")
    print(f"messages in window: {len(messages)}")
    print(f"next run: {next_run_time(config, now).strftime('%Y-%m-%d %H:%M %Z')}")
    print(f"dingtalk dry_run: {config.dingtalk.dry_run}")
    print(f"status file: {config.runtime.status_file}")
    if pipeline_status:
        current = pipeline_status.get("current_step") or "-"
        print(f"last pipeline: {pipeline_status.get('status')} current={current} updated={pipeline_status.get('updated_at')}")
    return 0


def cmd_pipeline(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    status = load_pipeline_status(config.runtime.status_file)
    if args.json:
        print(json.dumps({"plan": pipeline_plan(), "status": status}, ensure_ascii=False, indent=2))
        return 0
    print("日报运行流程：")
    for index, step in enumerate(pipeline_plan(), start=1):
        print(f"{index:02d}. {step['title']} ({step['key']})")
        print(f"    {step['description']}")
    if args.plan_only:
        return 0
    print()
    print(f"状态文件: {config.runtime.status_file}")
    if not status:
        print("最近状态: 暂无。执行 daily-reporter draft/run/daemon 后会生成。")
        return 0
    print(f"最近状态: {status.get('status')} | 模式: {status.get('mode')} | 更新: {status.get('updated_at')}")
    current = status.get("current_step")
    if current:
        step = next((item for item in status.get("steps", []) if item.get("key") == current), {})
        print(f"当前步骤: {step.get('title', current)} ({current})")
    print(f"最近消息: {status.get('message', '')}")
    artifacts = status.get("artifacts") or {}
    if artifacts:
        print("最近产物:")
        for name, value in artifacts.items():
            print(f"  {name}: {value}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    checks = run_doctor(config)
    for check in checks:
        mark = "OK" if check.ok else "WARN"
        print(f"[{mark}] {check.name}: {check.detail}")
    if args.strict and any(not check.ok for check in checks):
        return 1
    return 0


def cmd_production_ready(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    checks = run_doctor(config)
    blockers = [check for check in checks if not check.ok]
    if blockers:
        for check in blockers:
            print(f"[BLOCK] {check.name}: {check.detail}")
        return 1
    print("Production ready")
    return 0


def cmd_recipes(args: argparse.Namespace) -> int:
    names = [args.name] if args.name != "all" else sorted(RECIPES)
    for index, name in enumerate(names):
        if index:
            print()
        print(recipe_text(name).rstrip())
    return 0


def cmd_sessions(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    sessions = list_sessions(config.wechat.decrypted_db_dir, config.wechat)
    limit = args.limit if args.limit > 0 else len(sessions)
    print(f"{'type':<8} {'count':>8}  {'name':<32} id")
    print("-" * 92)
    for item in sessions[:limit]:
        kind = "group" if item.is_group else "private"
        name = item.session_name.replace("\n", " ")[:32]
        print(f"{kind:<8} {item.message_count:>8}  {name:<32} {item.session_id}")
    return 0


def cmd_classify(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    count = refresh_classification(config, args.profile)
    print(f"Session labels: {count}")
    print(f"Labels file: {config.classification.labels_file}")
    return 0


def _apply_wechat_cli_overrides(config: AppConfig, args: argparse.Namespace) -> None:
    if getattr(args, "db_dir", None) is not None:
        config.wechat.decrypted_db_dir = str(args.db_dir.expanduser())
        config.wechat.decrypt_before_read = False
        config.wechat.refresh_keys_before_decrypt = False
    if getattr(args, "keys_file", None):
        config.wechat.keys_file = args.keys_file
    if getattr(args, "read_mode", None):
        config.wechat.read_mode = args.read_mode


def cmd_context(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    _apply_wechat_cli_overrides(config, args)
    validate_config(config)
    if args.db_dir is not None:
        check_message_databases(config.wechat.decrypted_db_dir, config.wechat)
    if args.report_date is None:
        messages = read_messages(config.wechat)
    else:
        timezone = ZoneInfo(config.schedule.timezone)
        start = datetime.combine(args.report_date, time.min, tzinfo=timezone)
        end = datetime.combine(args.report_date + timedelta(days=1), time.min, tzinfo=timezone)
        messages = read_messages(config.wechat, end - timedelta(seconds=1), since=start)
    kind = "raw"
    if args.apply_labels:
        messages = filter_messages_by_labels(messages, config.classification)
        messages = limit_messages_for_ai(messages, config.wechat.max_messages)
        kind = "ai"
    md_path, json_path = save_context(messages, config.runtime.context_dir, kind=kind)
    print(f"Context markdown: {md_path}")
    print(f"Context json: {json_path}")
    return 0


def cmd_wechat_db_check(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    _apply_wechat_cli_overrides(config, args)
    validate_config(config)
    count = check_message_databases(config.wechat.decrypted_db_dir, config.wechat)
    print(f"Readable WeChat message databases: {count} (mode={config.wechat.read_mode})")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    from .commands import write_text
    from .review import approval_text_for_current_request

    approval = approval_text_for_current_request(config.review.review_request_file, args.text)
    path = write_text(config.review.review_reply_file, approval)
    print(f"Review reply written: {path}")
    return 0


def cmd_feedback(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    from .commands import write_text

    path = write_text(config.review.review_reply_file, args.text)
    print(f"Review feedback written: {path}")
    return 0


def cmd_weixin_login(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    result = login_with_qr(
        state_dir=args.state_dir or config.review.openclaw_state_dir,
        timeout_seconds=args.timeout_minutes * 60,
        open_browser=not args.no_browser,
    )
    if not args.no_update_config:
        _update_weixin_review_config(args.config, result.account_id, result.target_user_id, args.state_dir)
        print(f"Config updated: {args.config}")
    print("Weixin login OK")
    print(f"account_id: {result.account_id}")
    print(f"target_user_id: {result.target_user_id}")
    return 0


def cmd_weixin_bind(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    result = bind_conversation(
        state_dir=args.state_dir or config.review.openclaw_state_dir,
        account_id=args.account_id or config.review.openclaw_account_id,
        target_user_id="" if args.any_user else config.review.openclaw_target_user_id,
        base_url=config.review.openclaw_base_url,
        token=config.review.openclaw_token,
        bot_agent=config.review.openclaw_bot_agent,
        timeout_seconds=args.timeout_minutes * 60,
    )
    if not args.no_update_config:
        _update_weixin_review_config(
            args.config,
            args.account_id or config.review.openclaw_account_id,
            result.target_user_id,
            args.state_dir,
            context_token=result.context_token,
        )
        print(f"Config updated: {args.config}")
    print("Weixin conversation bind OK")
    print(f"target_user_id: {result.target_user_id}")
    print(f"received: {result.text}")
    return 0


def _update_weixin_review_config(
    config_path: str,
    account_id: str,
    target_user_id: str,
    state_dir: str,
    *,
    context_token: str = "",
) -> None:
    target = Path(config_path)
    if not target.exists():
        raise RuntimeError(f"config file not found: {target}")
    lines = target.read_text(encoding="utf-8").splitlines()
    updates = {
        "mode": '"openclaw_weixin"',
        "openclaw_account_id": _yaml_string(account_id),
        "openclaw_target_user_id": _yaml_string(target_user_id),
        "timeout_action": '"keep_waiting"',
        "reminder_interval_minutes": "30",
        "max_reminders": "6",
    }
    if state_dir:
        updates["openclaw_state_dir"] = _yaml_string(state_dir)
    if context_token:
        updates["openclaw_context_token"] = _yaml_string(context_token)
    updated = _update_yaml_section(lines, "review", updates)
    target.write_text("\n".join(updated) + "\n", encoding="utf-8")


def _yaml_string(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _update_yaml_section(lines: list[str], section: str, updates: dict[str, str]) -> list[str]:
    start = next((index for index, line in enumerate(lines) if line.strip() == f"{section}:") , None)
    if start is None:
        lines.append(f"{section}:")
        start = len(lines) - 1
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index] and not lines[index].startswith(" ") and not lines[index].startswith("#"):
            end = index
            break
    seen: set[str] = set()
    output = list(lines)
    for index in range(start + 1, end):
        stripped = output[index].strip()
        if ":" not in stripped or stripped.startswith("#"):
            continue
        key = stripped.split(":", 1)[0]
        if key in updates:
            output[index] = f"  {key}: {updates[key]}"
            seen.add(key)
    insert_at = end
    for key, value in updates.items():
        if key not in seen:
            output.insert(insert_at, f"  {key}: {value}")
            insert_at += 1
    return output


def cmd_run(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if config.agent.enabled:
        from .agent_service import run_agent_cycle

        final_path = run_agent_cycle(config, args.profile)
    else:
        final_path = run_once(config, args.profile)
    print(f"Final report: {final_path}")
    return 0


def cmd_draft(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.messages_file:
        report_date = args.report_date or datetime.now(ZoneInfo(config.schedule.timezone)).date()
        draft_path = draft_from_message_file(config, args.profile, args.messages_file, report_date, use_ai=args.use_ai)
    else:
        if args.report_date or args.use_ai:
            raise ValueError("--report-date and --use-ai require --messages-file")
        if config.agent.enabled:
            from .agent_service import make_agent_draft

            prepared = make_agent_draft(config, args.profile)
            draft_path = prepared.draft_path
            print(f"Scan progress: {config.agent.progress_file}")
            print(f"Review area: {prepared.review_path}")
        else:
            draft_path = make_draft(config, args.profile)
    print(f"Draft report: {draft_path}")
    return 0


def cmd_mac_prepare(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    report_date = args.report_date or datetime.now(TIMEZONE).date()
    result = prepare_mac_report(config, args.work_notes, report_date, scheduled=args.scheduled)
    if result is None:
        print(f"Skipped {report_date}: not a scheduled workday")
    else:
        print(result.resolve())
    return 0


def cmd_mac_workday(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    report_date = args.report_date or datetime.now(TIMEZONE).date()
    print("workday" if is_scheduled_workday(config, report_date) else "rest-day")
    return 0


def cmd_agent_status(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    progress_path = Path(config.agent.progress_file)
    progress = json.loads(progress_path.read_text(encoding="utf-8")) if progress_path.exists() else {}
    print(json.dumps(progress, ensure_ascii=False, indent=2))
    print(f"Review area: {config.agent.review_file}")
    return 0


def cmd_dingtalk_gui_inspect(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    from .dingtalk_gui import MacOSDingTalkGUI

    print(MacOSDingTalkGUI(config.dingtalk).inspect_form())
    return 0


def cmd_dingtalk_test(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    report_path = Path(args.file) if args.file else _default_report_file(config.runtime.drafts_dir)
    if not report_path.exists():
        raise RuntimeError(f"report file not found: {report_path}")
    report = report_path.read_text(encoding="utf-8")
    if args.real:
        config.dingtalk.dry_run = False
    DingTalkSender(config.dingtalk).send(report, report_path, approved=args.approved)
    mode = "real" if not config.dingtalk.dry_run else "dry-run"
    print(f"DingTalk test completed ({mode}): {report_path}")
    return 0


def _default_report_file(drafts_dir: str) -> Path:
    today = datetime.now().strftime("%Y-%m-%d")
    base = Path(drafts_dir)
    final = base / f"{today}-final.md"
    if final.exists():
        return final
    return base / f"{today}-draft.md"


def cmd_self_test(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    final_path = run_self_test(config, args.profile)
    print(f"Self-test final report: {final_path}")
    return 0


def cmd_daemon(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    run_daemon(config, args.profile)
    return 0


def cmd_install_startup(args: argparse.Namespace) -> int:
    install_startup_task(args.config, args.profile, trigger=args.trigger)
    backend = "LaunchAgent" if sys.platform == "darwin" else "scheduled task or Startup folder"
    print(f"Startup installed: AutoDingTalkDailyReporter ({args.trigger}, {backend})")
    return 0


def cmd_uninstall_startup(args: argparse.Namespace) -> int:
    uninstall_startup_task()
    print("Startup entry removed: AutoDingTalkDailyReporter")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="daily-reporter", description="Auto-generate DingTalk daily reports from WeChat data.")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="create config.yaml and profile.yaml")
    init.add_argument("-c", "--config", default="config.yaml")
    init.add_argument("-p", "--profile", default="profile.yaml")
    init.set_defaults(func=cmd_init)

    validate = sub.add_parser("validate", help="validate configuration")
    validate.add_argument("-c", "--config", default="config.yaml")
    validate.set_defaults(func=cmd_validate)

    calendar = sub.add_parser("calendar-refresh", help="fetch and cache Chinese holiday/workday overrides")
    calendar.add_argument("-c", "--config", default="config.yaml")
    calendar.add_argument("--year", type=int)
    calendar.set_defaults(func=cmd_calendar_refresh)

    status = sub.add_parser("status", help="check config, database location, message count, and next run")
    status.add_argument("-c", "--config", default="config.yaml")
    status.set_defaults(func=cmd_status)

    pipeline = sub.add_parser("pipeline", help="show the report workflow and latest live status")
    pipeline.add_argument("-c", "--config", default="config.yaml")
    pipeline.add_argument("--json", action="store_true", help="print machine-readable pipeline plan and status")
    pipeline.add_argument("--plan-only", action="store_true", help="only print the workflow plan")
    pipeline.set_defaults(func=cmd_pipeline)

    doctor = sub.add_parser("doctor", help="diagnose config, local data, external commands, and startup task")
    doctor.add_argument("-c", "--config", default="config.yaml")
    doctor.add_argument("--strict", action="store_true", help="return non-zero when any check is not ready")
    doctor.set_defaults(func=cmd_doctor)

    production = sub.add_parser("production-ready", help="strict preflight before enabling real daily sending")
    production.add_argument("-c", "--config", default="config.yaml")
    production.set_defaults(func=cmd_production_ready)

    recipes = sub.add_parser("recipes", help="print copyable config snippets for production setup")
    recipes.add_argument("name", nargs="?", default="production", choices=["all", *sorted(RECIPES)])
    recipes.set_defaults(func=cmd_recipes)

    sessions = sub.add_parser("sessions", help="list WeChat sessions available as report sources")
    sessions.add_argument("-c", "--config", default="config.yaml")
    sessions.add_argument("--limit", type=int, default=50)
    sessions.set_defaults(func=cmd_sessions)

    classify = sub.add_parser("classify", help="classify WeChat sessions into work/private/customer/family labels")
    classify.add_argument("-c", "--config", default="config.yaml")
    classify.add_argument("-p", "--profile", default="profile.yaml")
    classify.set_defaults(func=cmd_classify)

    context = sub.add_parser("context", help="export plaintext WeChat context from the last 24h or a specified date")
    context.add_argument("-c", "--config", default="config.yaml")
    context.add_argument("--apply-labels", action="store_true", help="filter exported context by session labels")
    context.add_argument("--db-dir", type=Path, help="use a plaintext or SQLCipher WeChat database directory")
    context.add_argument("--keys-file", help="override wechat.keys_file for SQLCipher databases")
    context.add_argument("--read-mode", choices=["auto", "plaintext", "sqlcipher"], help="override wechat.read_mode")
    context.add_argument("--report-date", type=date.fromisoformat, help="select a calendar date in the configured timezone")
    context.set_defaults(func=cmd_context)

    db_check = sub.add_parser("wechat-db-check", help="check whether the project can read a WeChat database directory")
    db_check.add_argument("db_dir", type=Path)
    db_check.add_argument("-c", "--config", default="config.yaml")
    db_check.add_argument("--keys-file", help="override wechat.keys_file for SQLCipher databases")
    db_check.add_argument("--read-mode", choices=["auto", "plaintext", "sqlcipher"], help="override wechat.read_mode")
    db_check.set_defaults(func=cmd_wechat_db_check)

    approve = sub.add_parser("approve", help="approve the current file-mode draft")
    approve.add_argument("-c", "--config", default="config.yaml")
    approve.add_argument("--text", default="确认")
    approve.set_defaults(func=cmd_approve)

    feedback = sub.add_parser("feedback", help="send file-mode feedback for the current draft")
    feedback.add_argument("text")
    feedback.add_argument("-c", "--config", default="config.yaml")
    feedback.set_defaults(func=cmd_feedback)

    weixin_login = sub.add_parser("weixin-login", help="scan QR code and configure native OpenClaw Weixin review")
    weixin_login.add_argument("-c", "--config", default="config.yaml")
    weixin_login.add_argument("--state-dir", default="", help="OpenClaw-compatible state dir; defaults to ~/.openclaw")
    weixin_login.add_argument("--timeout-minutes", type=int, default=8)
    weixin_login.add_argument("--no-browser", action="store_true", help="print QR URL without opening the browser")
    weixin_login.add_argument("--no-update-config", action="store_true", help="login only; do not write config.yaml")
    weixin_login.set_defaults(func=cmd_weixin_login)

    weixin_bind = sub.add_parser("weixin-bind", help="bind native OpenClaw Weixin review to the latest incoming chat")
    weixin_bind.add_argument("-c", "--config", default="config.yaml")
    weixin_bind.add_argument("--state-dir", default="", help="OpenClaw-compatible state dir; defaults to ~/.openclaw")
    weixin_bind.add_argument("--account-id", default="", help="override review.openclaw_account_id")
    weixin_bind.add_argument("--timeout-minutes", type=int, default=3)
    weixin_bind.add_argument("--any-user", action="store_true", help="accept the first incoming Weixin user instead of the configured target")
    weixin_bind.add_argument("--no-update-config", action="store_true", help="bind only; do not write config.yaml")
    weixin_bind.set_defaults(func=cmd_weixin_bind)

    run = sub.add_parser("run", help="run one report cycle now")
    run.add_argument("-c", "--config", default="config.yaml")
    run.add_argument("-p", "--profile", default="profile.yaml")
    run.set_defaults(func=cmd_run)

    draft = sub.add_parser("draft", help="generate a draft without review or DingTalk sending")
    draft.add_argument("-c", "--config", default="config.yaml")
    draft.add_argument("-p", "--profile", default="profile.yaml")
    draft.add_argument("--messages-file", type=Path, help="read selected work messages from a JSON file")
    draft.add_argument("--report-date", type=date.fromisoformat, help="report date for file input (YYYY-MM-DD)")
    draft.add_argument("--use-ai", action="store_true", help="send selected file messages to the configured AI endpoint for drafting")
    draft.set_defaults(func=cmd_draft)

    agent_status = sub.add_parser("agent-status", help="show Agent scan coverage and review-area paths")
    agent_status.add_argument("-c", "--config", default="config.yaml")
    agent_status.set_defaults(func=cmd_agent_status)

    mac_prepare = sub.add_parser("mac-prepare", help="prepare versioned DingTalk fields from verified work notes")
    mac_prepare.add_argument("-c", "--config", default="config.yaml")
    mac_prepare.add_argument("--work-notes", type=Path, required=True)
    mac_prepare.add_argument("--report-date", type=date.fromisoformat)
    mac_prepare.add_argument("--scheduled", action="store_true", help="skip Chinese rest days")
    mac_prepare.set_defaults(func=cmd_mac_prepare)

    mac_workday = sub.add_parser("mac-workday", help="check the Chinese workday calendar before opening apps")
    mac_workday.add_argument("-c", "--config", default="config.yaml")
    mac_workday.add_argument("--report-date", type=date.fromisoformat)
    mac_workday.set_defaults(func=cmd_mac_workday)

    gui_inspect = sub.add_parser("dingtalk-gui-inspect", help="inspect non-content DingTalk window/editor Accessibility metadata")
    gui_inspect.add_argument("-c", "--config", default="config.yaml")
    gui_inspect.set_defaults(func=cmd_dingtalk_gui_inspect)

    dingtalk_test = sub.add_parser("dingtalk-test", help="submit an existing report file through configured DingTalk sender")
    dingtalk_test.add_argument("-c", "--config", default="config.yaml")
    dingtalk_test.add_argument("--file", default="", help="report markdown file; defaults to today's final, then draft")
    dingtalk_test.add_argument("--real", action="store_true", help="override dingtalk.dry_run and really submit")
    dingtalk_test.add_argument("--approved", action="store_true", help="confirm this exact report is approved; required for every real backend")
    dingtalk_test.set_defaults(func=cmd_dingtalk_test)

    self_test = sub.add_parser("self-test", help="run a full local dry-run loop with simulated approval")
    self_test.add_argument("-c", "--config", default="config.yaml")
    self_test.add_argument("-p", "--profile", default="profile.yaml")
    self_test.set_defaults(func=cmd_self_test)

    daemon = sub.add_parser("daemon", help="run background scheduler loop")
    daemon.add_argument("-c", "--config", default="config.yaml")
    daemon.add_argument("-p", "--profile", default="profile.yaml")
    daemon.set_defaults(func=cmd_daemon)

    install = sub.add_parser("install-startup", help="install Windows scheduled task or macOS LaunchAgent")
    install.add_argument("-c", "--config", default="config.yaml")
    install.add_argument("-p", "--profile", default="profile.yaml")
    install.add_argument("--trigger", choices=["onlogon", "onstart"], default="onlogon")
    install.set_defaults(func=cmd_install_startup)

    uninstall = sub.add_parser("uninstall-startup", help="remove Windows scheduled task or macOS LaunchAgent")
    uninstall.set_defaults(func=cmd_uninstall_startup)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
