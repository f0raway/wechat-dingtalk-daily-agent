from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .commands import run_command, write_text
from .config import ReviewConfig
from .openclaw_weixin import OpenClawWeixinClient


@dataclass(frozen=True)
class ReviewDecision:
    approved: bool
    feedback: str = ""


def _approval_parts(text: str, approve_words: list[str]) -> tuple[str, str] | None:
    normalized = text.strip().casefold()
    for word in sorted((item.strip().casefold() for item in approve_words), key=len, reverse=True):
        if not word:
            continue
        if normalized == word:
            return word, ""
        match = re.match(rf"^{re.escape(word)}\s*[:#]?\s+(dr-[0-9a-f]{{12}})$", normalized)
        if match:
            return word, match.group(1)
        match = re.match(rf"^{re.escape(word)}\s*[:#]\s*(dr-[0-9a-f]{{12}})$", normalized)
        if match:
            return word, match.group(1)
    return None


def _is_approved(text: str, approve_words: list[str], request_id: str, *, require_request_id: bool = True) -> bool:
    parts = _approval_parts(text, approve_words)
    if parts is None:
        return False
    _, supplied_id = parts
    if require_request_id:
        return supplied_id == request_id.casefold()
    return not supplied_id or supplied_id == request_id.casefold()


def _request_metadata_path(request_file: str) -> Path:
    return Path(str(request_file) + ".json")


def approval_text_for_current_request(request_file: str, word: str = "确认") -> str:
    metadata_path = _request_metadata_path(request_file)
    if not metadata_path.exists():
        raise RuntimeError("No active review request; generate a draft before approving")
    data = json.loads(metadata_path.read_text(encoding="utf-8"))
    request_id = str(data.get("request_id", ""))
    if not re.fullmatch(r"DR-[0-9a-f]{12}", request_id):
        raise RuntimeError("Active review request has an invalid approval ID")
    return f"{word} {request_id}"


class Reviewer:
    def __init__(self, config: ReviewConfig):
        self.config = config

    def request_review(self, draft: str, display_text: str = "", *, require_approval_id: bool = True) -> ReviewDecision:
        request_id = "DR-" + uuid.uuid4().hex[:12]
        draft_sha256 = hashlib.sha256(draft.encode("utf-8")).hexdigest()
        metadata_path = _request_metadata_path(self.config.review_request_file)
        write_text(
            metadata_path,
            json.dumps(
                {"request_id": request_id, "draft_sha256": draft_sha256, "created_at": time.time()},
                ensure_ascii=False,
                indent=2,
            ) + "\n",
        )
        review_text = display_text or draft
        if require_approval_id:
            review_text += (
                f"\n\n---\n审批码：`{request_id}`\n草稿 SHA-256：`{draft_sha256}`\n"
                f"确认这一版请回复：`确认 {request_id}`。旧审批码和单独“确认”均无效。"
            )
        request_path = write_text(self.config.review_request_file, review_text)
        reply_path = Path(self.config.review_reply_file)
        if reply_path.exists():
            reply_path.unlink()

        started_at = time.time()
        context = {
            "draft": draft,
            "draft_file": request_path,
            "reply_file": reply_path,
            "request_id": request_id,
            "draft_sha256": draft_sha256,
        }
        weixin = self._weixin_client()
        if weixin:
            weixin.send_text(review_text)
        if self.config.mode == "command" and self.config.send_command:
            result = run_command(self.config.send_command, context)
            if result.returncode != 0:
                raise RuntimeError(f"review send_command failed: {result.stderr.strip() or result.stdout.strip()}")

        deadline = started_at + self.config.timeout_minutes * 60
        reminder_count = 0
        invalid_approval_notified = False
        next_reminder = _next_reminder_time(started_at, self.config.reminder_interval_minutes)
        while True:
            feedback = self._read_feedback(reply_path, context, weixin)
            if feedback:
                approved = _is_approved(
                    feedback,
                    self.config.approve_words,
                    request_id,
                    require_request_id=require_approval_id,
                )
                approval_parts = _approval_parts(feedback, self.config.approve_words)
                if approved or not (require_approval_id and approval_parts is not None):
                    return ReviewDecision(approved, feedback)
                if not invalid_approval_notified:
                    logging.warning("ignored approval with missing or stale request ID")
                    if weixin:
                        weixin.send_text(f"审批码缺失或已过期。确认当前版本请回复：确认 {request_id}")
                    invalid_approval_notified = True
            now = time.time()
            if self._should_remind(now, next_reminder, reminder_count):
                reminder_count += 1
                self._send_reminder(draft, request_path, reply_path, reminder_count, started_at, weixin, request_id)
                next_reminder = _next_reminder_time(now, self.config.reminder_interval_minutes)
            if now >= deadline:
                if self.config.timeout_action == "keep_waiting":
                    logging.info("review timed out; still waiting because timeout_action=keep_waiting")
                    deadline = now + self.config.timeout_minutes * 60
                else:
                    raise TimeoutError("review timed out")
            time.sleep(self.config.poll_interval_seconds)

    def _read_feedback(self, reply_path: Path, context: dict, weixin: OpenClawWeixinClient | None) -> str:
        if weixin:
            reply = weixin.poll_reply()
            if reply:
                return reply.text
        if self.config.mode == "command" and self.config.poll_command:
            result = run_command(self.config.poll_command, context)
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
        if reply_path.exists():
            text = reply_path.read_text(encoding="utf-8").strip()
            if text:
                return text
        return ""

    def _should_remind(self, now: float, next_reminder: float | None, reminder_count: int) -> bool:
        if self.config.mode == "command" and not self.config.reminder_command:
            return False
        if self.config.mode not in {"command", "openclaw_weixin"}:
            return False
        if next_reminder is None or now < next_reminder:
            return False
        return reminder_count < self.config.max_reminders

    def _send_reminder(
        self,
        draft: str,
        request_path: Path,
        reply_path: Path,
        reminder_count: int,
        started_at: float,
        weixin: OpenClawWeixinClient | None,
        request_id: str,
    ) -> None:
        reminder_text = f"日报初稿仍在等待确认。确认当前版本请回复：确认 {request_id}；也可以直接提出修改意见。"
        if weixin:
            weixin.send_text(reminder_text)
            return
        context = {
            "draft": draft,
            "draft_file": request_path,
            "reply_file": reply_path,
            "reminder_count": reminder_count,
            "elapsed_minutes": int((time.time() - started_at) // 60),
        }
        result = run_command(self.config.reminder_command, context)
        if result.returncode != 0:
            logging.warning("review reminder_command failed: %s", result.stderr.strip() or result.stdout.strip())

    def _weixin_client(self) -> OpenClawWeixinClient | None:
        if self.config.mode != "openclaw_weixin":
            return None
        return OpenClawWeixinClient(
            state_dir=self.config.openclaw_state_dir,
            account_id=self.config.openclaw_account_id,
            target_user_id=self.config.openclaw_target_user_id,
            context_token=self.config.openclaw_context_token,
            base_url=self.config.openclaw_base_url,
            token=self.config.openclaw_token,
            bot_agent=self.config.openclaw_bot_agent,
            timeout_seconds=self.config.poll_interval_seconds,
        )


def _next_reminder_time(now: float, interval_minutes: int) -> float | None:
    if interval_minutes <= 0:
        return None
    return now + interval_minutes * 60
