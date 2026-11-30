from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
import json

from .commands import run_command
from .config import AppConfig, validate_config
from .startup import startup_entry_status
from .wechat_source import locate_db_storage, read_messages


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    ok: bool
    detail: str


def _command_name(command: list[str] | str | None) -> str | None:
    if not command:
        return None
    if isinstance(command, list):
        return command[0] if command else None
    return command.strip().split()[0] if command.strip() else None


def _command_available(command: list[str] | str | None) -> tuple[bool, str]:
    name = _command_name(command)
    if not name:
        return False, "not configured"
    if shutil.which(name):
        return True, name
    return False, f"{name} not found in PATH"


def _dws_auth_status(path: str) -> tuple[bool, str]:
    result = run_command([path, "auth", "status"], {}, timeout=30)
    if result.returncode != 0:
        return False, result.stderr.strip() or result.stdout.strip() or "dws auth status failed"
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return False, "dws auth status returned invalid JSON"
    if data.get("authenticated"):
        return True, "authenticated"
    return False, str(data.get("message") or "not authenticated")


def run_doctor(config: AppConfig) -> list[DoctorCheck]:
    checks: list[DoctorCheck] = []

    try:
        validate_config(config)
        checks.append(DoctorCheck("config", True, "valid"))
    except Exception as exc:
        checks.append(DoctorCheck("config", False, str(exc)))

    try:
        db_storage = locate_db_storage(config.wechat.decrypted_db_dir)
        messages = read_messages(config.wechat)
        checks.append(DoctorCheck("wechat db", True, f"{db_storage} ({len(messages)} messages in window)"))
    except Exception as exc:
        checks.append(DoctorCheck("wechat db", False, str(exc)))

    api_key = config.ai.api_key or os.getenv(config.ai.api_key_env, "")
    if api_key:
        source = "config.yaml" if config.ai.api_key else f"env {config.ai.api_key_env}"
        checks.append(DoctorCheck("ai key", True, source))
    else:
        checks.append(
            DoctorCheck(
                "ai key",
                False,
                f"missing config.ai.api_key or env {config.ai.api_key_env}; env_file={config.env_file}",
            )
        )

    if config.review.mode == "file":
        checks.append(DoctorCheck("review channel", True, f"file mode: {config.review.review_reply_file}"))
    elif config.review.mode == "openclaw_weixin":
        checks.append(
            DoctorCheck(
                "review channel",
                bool(config.review.openclaw_target_user_id),
                "native OpenClaw Weixin channel" if config.review.openclaw_target_user_id else "missing openclaw_target_user_id",
            )
        )
    else:
        ok, detail = _command_available(config.review.send_command)
        checks.append(DoctorCheck("openclaw command", ok, detail))
        if config.review.poll_command:
            ok, detail = _command_available(config.review.poll_command)
            checks.append(DoctorCheck("review poll command", ok, detail))
        else:
            checks.append(DoctorCheck("review poll command", False, "not configured; cannot receive approval automatically"))
        if config.review.reminder_command:
            ok, detail = _command_available(config.review.reminder_command)
            checks.append(DoctorCheck("review reminder command", ok, detail))

    if config.dingtalk.mode == "disabled":
        checks.append(DoctorCheck("dingtalk command", False, "disabled; workflow stops after WeChat approval and final draft save"))
    elif config.dingtalk.dry_run:
        checks.append(DoctorCheck("dingtalk command", False, "dry_run=true; real sending disabled"))
        if config.dingtalk.mode == "dws_report":
            ok, detail = _command_available(config.dingtalk.dws_path)
            checks.append(DoctorCheck("dws command", ok, detail))
    else:
        if config.dingtalk.mode == "dws_report":
            ok, detail = _command_available(config.dingtalk.dws_path)
            checks.append(DoctorCheck("dws command", ok, detail))
            if ok:
                ok, detail = _dws_auth_status(config.dingtalk.dws_path)
                checks.append(DoctorCheck("dws auth", ok, detail))
        elif config.dingtalk.mode == "macos_gui":
            ok = sys.platform == "darwin" and bool(shutil.which("osascript"))
            checks.append(DoctorCheck("dingtalk macos gui", ok, "Accessibility approval required; submit clicks are not server acknowledgements"))
        else:
            ok, detail = _command_available(config.dingtalk.send_command)
            checks.append(DoctorCheck("dingtalk command", ok, detail))

    ok, detail = startup_entry_status()
    checks.append(DoctorCheck("startup entry", ok, detail))
    return checks
