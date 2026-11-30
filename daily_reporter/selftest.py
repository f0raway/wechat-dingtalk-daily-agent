from __future__ import annotations

import logging
import tempfile
import time
from pathlib import Path
from threading import Thread

from .config import AppConfig
from .review import approval_text_for_current_request
from .service import run_once


def run_self_test(config: AppConfig, profile_path: str = "profile.yaml") -> Path:
    """Run the full report loop without real AI credentials or DingTalk sending."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        config.ai.api_key = ""
        config.ai.api_key_env = "DAILY_REPORTER_SELF_TEST_NO_KEY"
        config.wechat.decrypt_before_read = False
        config.wechat.refresh_keys_before_decrypt = False
        config.review.mode = "file"
        config.review.review_request_file = str(tmp_path / "review_request.md")
        config.review.review_reply_file = str(tmp_path / "review_reply.txt")
        config.review.poll_interval_seconds = 1
        config.review.timeout_minutes = 1
        config.dingtalk.dry_run = True
        config.classification.labels_file = str(tmp_path / "classification" / "session_labels.yaml")
        config.runtime.drafts_dir = str(tmp_path / "drafts")
        config.runtime.logs_dir = str(tmp_path / "logs")
        config.runtime.lock_file = str(tmp_path / "run.lock")
        config.runtime.status_file = str(tmp_path / "status.json")
        config.runtime.context_dir = str(tmp_path / "context")

        def approve_later() -> None:
            request_path = Path(config.review.review_request_file)
            while not request_path.exists():
                time.sleep(0.1)
            time.sleep(0.2)
            approval = approval_text_for_current_request(config.review.review_request_file)
            Path(config.review.review_reply_file).write_text(approval, encoding="utf-8")

        thread = Thread(target=approve_later, daemon=True)
        thread.start()
        try:
            final_path = run_once(config, profile_path)
            thread.join()
            report_text = Path(final_path).read_text(encoding="utf-8")
        finally:
            logging.shutdown()

    output_dir = Path("runtime") / "self-test"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / final_path.name
    output_path.write_text(report_text, encoding="utf-8")
    return output_path
