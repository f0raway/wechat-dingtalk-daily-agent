import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from daily_reporter.agent import (
    AgentScanResult,
    AgentScanner,
    AmbiguousWork,
    ScanProgress,
    WorkTask,
    build_review_packet,
    fallback_agent_report,
    load_work_ledger,
    save_work_ledger,
)
from daily_reporter.agent_service import make_agent_draft, run_agent_cycle, scheduled_review_deadline
from daily_reporter.classification import SessionLabel, save_labels
from daily_reporter.config import AppConfig
from daily_reporter.review import ReviewDecision
from daily_reporter.service import should_run_now
from daily_reporter.wechat_source import ChatCandidate, ChatMessage, discover_recent_sessions, read_session_messages


TIMEZONE = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 11, 30, 17, 25, tzinfo=TIMEZONE)


def _table(username: str) -> str:
    import hashlib

    return "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()


def _add_session(root: Path, username: str, title: str, messages: list[tuple[datetime, str]]) -> None:
    with closing(sqlite3.connect(root / "message" / "message_0.db")) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO Name2Id VALUES (?, 1)", (username,))
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {_table(username)}("
            "create_time INTEGER, real_sender_id INTEGER, source TEXT, message_content TEXT, compress_content BLOB)"
        )
        for created, content in messages:
            conn.execute(
                f"INSERT INTO {_table(username)} VALUES (?, 1, 'sender', ?, NULL)",
                (int(created.timestamp()), content),
            )
    with closing(sqlite3.connect(root / "session" / "session.db")) as conn, conn:
        conn.execute("INSERT INTO SessionTable VALUES (?, ?)", (username, title))


def _fixture(tmp: str) -> AppConfig:
    root = Path(tmp) / "db_storage"
    for name in ("message", "session", "contact"):
        (root / name).mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "message" / "message_0.db")) as conn, conn:
        conn.execute("CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY, is_session INTEGER)")
    with closing(sqlite3.connect(root / "session" / "session.db")) as conn, conn:
        conn.execute("CREATE TABLE SessionTable(username TEXT, summary TEXT)")

    work_id = "project@chatroom"
    friend_id = "friend"
    unknown_id = "unknown"
    _add_session(
        root,
        work_id,
        "客户项目群",
        [
            (NOW - timedelta(days=1), "客户第二版合同资料准备"),
            (NOW - timedelta(hours=1), "客户确认了第二版，明早发合同"),
        ],
    )
    _add_session(root, friend_id, "朋友", [(NOW - timedelta(hours=2), "客户说要家庭聚餐")])
    _add_session(root, unknown_id, "球友", [(NOW - timedelta(hours=3), "周末打球")])

    config = AppConfig()
    config.wechat.decrypted_db_dir = str(root)
    config.wechat.decrypt_before_read = False
    config.calendar.provider = "manual"
    config.agent.enabled = True
    config.agent.ledger_file = str(Path(tmp) / "agent" / "ledger.json")
    config.agent.progress_file = str(Path(tmp) / "agent" / "progress.json")
    config.agent.review_file = str(Path(tmp) / "agent" / "review.md")
    config.agent.familiar_sessions = [work_id]
    config.runtime.drafts_dir = str(Path(tmp) / "drafts")
    config.runtime.logs_dir = str(Path(tmp) / "logs")
    config.runtime.lock_file = str(Path(tmp) / "run.lock")
    config.runtime.status_file = str(Path(tmp) / "status.json")
    config.review.review_request_file = str(Path(tmp) / "review-request.md")
    config.review.review_reply_file = str(Path(tmp) / "review-reply.txt")
    config.classification.labels_file = str(Path(tmp) / "labels.yaml")
    save_labels(
        config.classification.labels_file,
        {
            work_id: SessionLabel(work_id, "客户项目群", "work_group", 1.0, "test", NOW.isoformat()),
            friend_id: SessionLabel(friend_id, "朋友", "friend", 1.0, "test", NOW.isoformat()),
        },
    )
    return config


class AgentTests(unittest.TestCase):
    def test_candidate_discovery_includes_read_sessions_and_only_latest_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            candidates = discover_recent_sessions(config.wechat, NOW)
            self.assertEqual(len(candidates), 3)
            work = next(item for item in candidates if item.session_id == "project@chatroom")
            self.assertEqual(work.preview, "客户确认了第二版，明早发合同")

    def test_scan_builds_work_only_ledger_and_cross_day_association(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            existing = WorkTask(
                task_id="task_contract",
                session_name="客户项目群",
                summary="客户第二版合同准备",
                source_time=(NOW - timedelta(days=2)).isoformat(),
                first_source_time=(NOW - timedelta(days=2)).isoformat(),
            )
            save_work_ledger(config.agent.ledger_file, [existing])
            result = AgentScanner(config, {}).scan(NOW, NOW + timedelta(minutes=5))
            self.assertEqual(result.progress.status, "completed")
            self.assertEqual(result.progress.scanned, 3)
            self.assertEqual(result.progress.covered_sessions[0], "客户项目群")
            self.assertNotIn("客户第二版合同资料准备", {task.summary for task in result.tasks})
            contract = next(task for task in load_work_ledger(config.agent.ledger_file) if task.task_id == "task_contract")
            self.assertEqual(contract.summary, "客户确认了第二版，明早发合同")
            self.assertNotIn("task_contract", {task.task_id for task in result.tasks if task.summary.startswith("客户说要")})
            ledger_text = Path(config.agent.ledger_file).read_text(encoding="utf-8")
            self.assertNotIn("家庭聚餐", ledger_text)
            self.assertIn("家庭聚餐", Path(config.agent.review_file).read_text(encoding="utf-8"))
            draft = fallback_agent_report(result.tasks)
            packet = build_review_packet(draft, result)
            self.assertNotIn("家庭聚餐", draft)
            self.assertIn("家庭聚餐", packet)

    def test_failed_session_is_not_reported_as_covered(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            real_reader = read_session_messages

            def flaky_reader(wechat_config, session_id, **kwargs):
                if session_id == "friend":
                    raise RuntimeError("artificial read failure")
                return real_reader(wechat_config, session_id, **kwargs)

            with patch("daily_reporter.agent.read_session_messages", side_effect=flaky_reader):
                result = AgentScanner(config, {}).scan(NOW, NOW + timedelta(minutes=5))
            self.assertEqual(result.progress.scanned, 2)
            self.assertTrue(result.progress.partial)
            self.assertNotIn("朋友", result.progress.covered_sessions)
            self.assertIn("朋友", result.progress.uncovered_sessions)

    def test_excluded_private_session_never_reaches_external_ai(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            config.agent.use_ai_analysis = True
            scanner = AgentScanner(config, {})
            candidate = ChatCandidate("friend", "朋友", False, NOW, "客户聚餐")
            message = ChatMessage("friend", "朋友", False, "sender", NOW, "客户说要家庭聚餐")

            class FailIfCalled:
                def analyze_session(self, *args):
                    raise AssertionError("excluded private messages must not reach AI")

            scanner.ai = FailIfCalled()
            tasks, ambiguous = scanner._analyze(candidate, [message], [], ScanProgress(), 1000)
            self.assertEqual(tasks, [])
            self.assertEqual(len(ambiguous), 1)

    def test_session_reader_applies_limit_to_latest_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            messages = read_session_messages(
                config.wechat,
                "project@chatroom",
                since=NOW - timedelta(days=7),
                end=NOW,
                limit=1,
            )
            self.assertEqual([item.content for item in messages], ["客户确认了第二版，明早发合同"])

    def test_deadline_produces_partial_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            result = AgentScanner(config, {}).scan(NOW, NOW)
            self.assertTrue(result.progress.partial)
            self.assertEqual(result.progress.scanned, 0)
            self.assertIn("未全部覆盖", result.progress.coverage_note)

    def test_agent_schedule_starts_at_1725_and_reviews_at_1730(self):
        config = AppConfig()
        config.calendar.provider = "manual"
        config.agent.enabled = True
        self.assertTrue(should_run_now(config, NOW))
        self.assertFalse(should_run_now(config, NOW.replace(hour=17, minute=29)))
        deadline = scheduled_review_deadline(config, NOW)
        self.assertEqual((deadline.hour, deadline.minute), (17, 30))

    def test_new_private_chat_requires_ownership_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            scanner = AgentScanner(_fixture(tmp), {})
            candidate = ChatCandidate("new-private", "新私聊", False, NOW, "客户确认")
            message = ChatMessage("new-private", "新私聊", False, "sender", NOW, "客户确认了第二版，明早发合同")
            tasks, ambiguous = scanner._analyze_locally(candidate, [message])
            self.assertEqual(tasks, [])
            self.assertEqual(len(ambiguous), 1)
            self.assertIn("归属", ambiguous[0].reason)

    def test_ai_cannot_invent_source_time_or_existing_task_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            scanner = AgentScanner(config, {})
            candidate = ChatCandidate("project@chatroom", "客户项目群", True, NOW, "客户确认")
            message = ChatMessage(
                session_id=candidate.session_id,
                session_name=candidate.session_name,
                is_group=True,
                sender="sender",
                create_time=NOW,
                content="客户确认了第二版",
            )
            existing = WorkTask("task_real", candidate.session_name, "第二版合同", (NOW - timedelta(days=1)).isoformat())

            class FakeAI:
                def analyze_session(self, *args):
                    return {
                        "tasks": [
                            {"summary": "客户确认了第二版", "source_time": NOW.isoformat(), "related_task_id": "invented"},
                            {"summary": "编造事项", "source_time": "2099-01-01T00:00:00+08:00"},
                        ],
                        "ambiguous": [{"summary": "无来源", "source_time": "invalid", "reason": "test"}],
                    }

            scanner.ai = FakeAI()
            tasks, ambiguous = scanner._analyze_with_ai(candidate, [message], [existing])
            self.assertEqual(len(tasks), 1)
            self.assertNotEqual(tasks[0].task_id, "invented")
            self.assertEqual(ambiguous, [])

    def test_agent_draft_and_approval_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = _fixture(tmp)
            task = WorkTask("task_1", "客户项目群", "客户确认第二版", NOW.isoformat(), NOW.isoformat())
            progress = ScanProgress(status="partial", scanned=1, selected=2, coverage_note="覆盖 1/2")
            result = AgentScanResult([task], [AmbiguousWork("待确认群", "有工作线索", NOW.isoformat(), "归属不明")], progress)
            with patch("daily_reporter.agent_service.AgentScanner.scan", return_value=result):
                prepared = make_agent_draft(config, now=NOW)
                self.assertIn("客户确认第二版", prepared.text)
                self.assertIn("覆盖 1/2", prepared.review_text)
                with patch("daily_reporter.agent_service._wait_for_scheduled_review") as wait:
                    with patch("daily_reporter.agent_service.Reviewer.request_review", return_value=ReviewDecision(True)) as review:
                        with patch("daily_reporter.agent_service.DingTalkSender.send") as send:
                            final = run_agent_cycle(config, now=NOW, scheduled=True)
            self.assertTrue(final.exists())
            wait.assert_called_once()
            review.assert_called_once()
            self.assertIn("不会提交", review.call_args.kwargs["display_text"])
            self.assertTrue(send.call_args.kwargs["approved"])


if __name__ == "__main__":
    unittest.main()
