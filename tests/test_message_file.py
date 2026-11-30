import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from daily_reporter.cli import main
from daily_reporter.config import AppConfig
from daily_reporter.context import messages_to_jsonable
from daily_reporter.message_file import read_message_file


class MessageFileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.input = self.root / "messages.json"
        self.day = date(2026, 11, 27)
        self.timezone = ZoneInfo("Asia/Shanghai")

    def record(self, timestamp, content="完成接口联调"):
        return {
            "session_id": "example",
            "session_name": "示例项目群",
            "is_group": True,
            "sender": "示例成员",
            "create_time": timestamp,
            "content": content,
        }

    def write_records(self, records):
        self.input.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    def read_records(self):
        return read_message_file(self.input, self.day, self.timezone)

    def test_selects_report_date_in_local_timezone_and_removes_duplicates(self):
        self.write_records([
            self.record("2026-11-27T16:00:00Z", "次日进展"),
            self.record("2026-11-27 15:30:00", "确认复测时间"),
            self.record("2026-11-26T16:00:00Z", "整理联调记录"),
            self.record("2026-11-27T00:00:00+08:00", "整理联调记录"),
        ])
        messages = self.read_records()
        self.assertEqual([message.content for message in messages], ["整理联调记录", "确认复测时间"])
        self.write_records(messages_to_jsonable(messages))
        self.assertEqual(self.read_records(), messages)

    def test_rejects_missing_report_day_and_invalid_records(self):
        for records, error in [
            ([self.record("2026-11-26 11:30:00")], "no messages for report date"),
            ({"messages": []}, "must contain a JSON array"),
            ([self.record("2026-11-27")], "invalid message at row 1"),
            ([dict(self.record("2026-11-27T11:30:00"), is_group="true")], "invalid message at row 1"),
        ]:
            with self.subTest(error=error):
                self.write_records(records)
                with self.assertRaisesRegex(ValueError, error):
                    self.read_records()

    def test_file_draft_only_writes_local_report_even_when_ai_is_configured(self):
        self.write_records([self.record("2026-11-27T11:30:00+08:00")])
        config = AppConfig()
        config.ai.api_key = "dummy-key"
        config.runtime.drafts_dir = str(self.root / "drafts")
        with (
            patch("daily_reporter.cli.load_config", return_value=config),
            patch("daily_reporter.message_file.AIClient") as ai,
            patch("daily_reporter.cli.make_draft") as legacy_draft,
            patch("daily_reporter.dingtalk.DingTalkSender.send") as send,
        ):
            code = main(["draft", "--messages-file", str(self.input), "--report-date", "2026-11-27"])
        self.assertEqual(code, 0)
        ai.assert_not_called()
        legacy_draft.assert_not_called()
        send.assert_not_called()
        report = self.root / "drafts" / "2026-11-27-file-draft.md"
        self.assertIn("日报日期：2026-11-27", report.read_text(encoding="utf-8"))
        self.assertIn("完成接口联调", report.read_text(encoding="utf-8"))
        self.assertEqual(list(report.parent.iterdir()), [report])
