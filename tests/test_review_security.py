import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from daily_reporter.review import Reviewer, _is_approved, approval_text_for_current_request


class ReviewSecurityTests(unittest.TestCase):
    def test_approval_requires_current_request_id(self):
        self.assertTrue(_is_approved("确认 DR-0123456789ab", ["确认"], "DR-0123456789ab"))
        self.assertFalse(_is_approved("确认", ["确认"], "DR-0123456789ab"))
        self.assertFalse(_is_approved("确认 DR-ffffffffffff", ["确认"], "DR-0123456789ab"))

    def test_delayed_approval_from_previous_draft_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            from daily_reporter.config import ReviewConfig

            config = ReviewConfig(
                mode="file",
                review_request_file=str(Path(tmp) / "request.md"),
                review_reply_file=str(Path(tmp) / "reply.txt"),
                poll_interval_seconds=0.01,
                timeout_minutes=1,
            )
            reviewer = Reviewer(config)

            first = threading.Thread(target=lambda: reviewer.request_review("第一版草稿"))
            first.start()
            self._wait_for_metadata(config.review_request_file)
            old_approval = approval_text_for_current_request(config.review_request_file)
            Path(config.review_reply_file).write_text(old_approval, encoding="utf-8")
            first.join(timeout=2)
            self.assertFalse(first.is_alive())
            old_metadata = json.loads(Path(config.review_request_file + ".json").read_text(encoding="utf-8"))

            result = []

            def second_review():
                with patch("daily_reporter.review.logging.warning"):
                    result.append(reviewer.request_review("第二版不同草稿"))

            second = threading.Thread(target=second_review)
            second.start()
            self._wait_for_new_request(config.review_request_file, old_metadata["request_id"])
            Path(config.review_reply_file).write_text(old_approval, encoding="utf-8")
            time.sleep(0.1)
            self.assertTrue(second.is_alive(), "stale approval must not complete the new review")
            self.assertEqual(result, [])
            Path(config.review_reply_file).write_text(
                approval_text_for_current_request(config.review_request_file), encoding="utf-8"
            )
            second.join(timeout=2)
            self.assertFalse(second.is_alive())
            self.assertTrue(result[0].approved)
            new_metadata = json.loads(Path(config.review_request_file + ".json").read_text(encoding="utf-8"))
            self.assertNotEqual(old_metadata["request_id"], new_metadata["request_id"])
            self.assertNotEqual(old_metadata["draft_sha256"], new_metadata["draft_sha256"])

    @staticmethod
    def _wait_for_metadata(request_file: str) -> None:
        path = Path(request_file + ".json")
        deadline = time.time() + 2
        while not path.exists() and time.time() < deadline:
            time.sleep(0.01)
        if not path.exists():
            raise AssertionError("review metadata was not created")

    @staticmethod
    def _wait_for_new_request(request_file: str, old_id: str) -> None:
        path = Path(request_file + ".json")
        deadline = time.time() + 2
        while time.time() < deadline:
            if path.exists() and json.loads(path.read_text(encoding="utf-8")).get("request_id") != old_id:
                return
            time.sleep(0.01)
        raise AssertionError("new review request was not created")


if __name__ == "__main__":
    unittest.main()
