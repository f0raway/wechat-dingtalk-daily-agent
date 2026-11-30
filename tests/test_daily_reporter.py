import tempfile
import threading
import time
import unittest
import hashlib
import sqlite3
import os
import json
import re
from datetime import date, datetime, timedelta
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from daily_reporter.classification import SessionLabel, classify_sessions, filter_messages_by_labels, load_labels, save_labels
from daily_reporter.commands import render_command
from daily_reporter.context import format_messages_markdown, save_context
from daily_reporter.dingtalk import DingTalkSender
from daily_reporter.doctor import run_doctor
from daily_reporter.calendar import is_workday, save_calendar_file
from daily_reporter.cli import _update_weixin_review_config
from daily_reporter.config import AppConfig, CalendarConfig, DingTalkConfig, ReviewConfig, load_config, load_env_file, write_default_files
from daily_reporter.pipeline import PipelineTracker, load_pipeline_status, pipeline_plan
from daily_reporter.openclaw_weixin import OpenClawWeixinClient
from daily_reporter.review import Reviewer, approval_text_for_current_request
from daily_reporter.recipes import recipe_text
from daily_reporter.service import next_run_time, should_run_now
from daily_reporter.selftest import run_self_test
from daily_reporter.startup import STARTUP_FILE, install_startup_task
from daily_reporter.wechat_source import active_sessions_from_messages, limit_messages_for_ai, list_sessions, locate_db_storage, prepare_decrypted_databases
from daily_reporter.wechat_source import ChatMessage, ChatSession


class DailyReporterTests(unittest.TestCase):
    def test_default_files_and_config_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            profile_path = Path(tmp) / "profile.yaml"
            write_default_files(config_path, profile_path)

            self.assertTrue(config_path.exists())
            self.assertTrue(profile_path.exists())
            config = load_config(config_path)
            self.assertEqual(config.schedule.run_time, "17:29")

    def test_workday_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = CalendarConfig(
                holiday_overrides=["2026-06-03"],
                workday_overrides=["2026-06-06"],
                calendar_file=str(Path(tmp) / "calendar.yaml"),
            )
            self.assertFalse(is_workday(date(2026, 6, 3), config))
            self.assertTrue(is_workday(date(2026, 6, 6), config))

    def test_calendar_file_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            calendar_file = Path(tmp) / "calendar.yaml"
            save_calendar_file(str(calendar_file), ["2026-06-06"], ["2026-06-03"])
            config = CalendarConfig(calendar_file=str(calendar_file))
            self.assertFalse(is_workday(date(2026, 6, 3), config))
            self.assertTrue(is_workday(date(2026, 6, 6), config))

    def test_chinesecalendar_provider_workday(self):
        config = CalendarConfig(provider="chinesecalendar", calendar_file=str(Path(tempfile.gettempdir()) / "missing-calendar.yaml"))
        self.assertTrue(is_workday(date(2026, 6, 3), config))

    def test_should_run_now(self):
        config = load_config()
        config.schedule.run_time = "17:29"
        config.calendar.holiday_overrides = []
        config.calendar.calendar_file = str(Path(tempfile.gettempdir()) / "missing-calendar.yaml")
        self.assertTrue(should_run_now(config, datetime(2026, 6, 3, 17, 29)))
        self.assertFalse(should_run_now(config, datetime(2026, 6, 3, 17, 28)))
        self.assertFalse(should_run_now(config, datetime(2026, 6, 3, 17, 30)))

    def test_next_run_time_skips_weekend(self):
        config = load_config()
        config.schedule.run_time = "17:29"
        config.calendar.workday_overrides = []
        config.calendar.holiday_overrides = []
        config.calendar.calendar_file = str(Path(tempfile.gettempdir()) / "missing-calendar.yaml")
        self.assertEqual(
            next_run_time(config, datetime(2026, 6, 5, 18, 0)).date(),
            date(2026, 6, 8),
        )

    def test_invalid_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("schedule:\n  run_time: '29:99'\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(config_path)

    def test_invalid_classification_interval_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("classification:\n  background_interval_minutes: 0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(config_path)

    def test_invalid_review_timeout_action_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("review:\n  timeout_action: 'send_anyway'\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(config_path)

    def test_openclaw_weixin_review_requires_target_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("review:\n  mode: openclaw_weixin\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(config_path)

    def test_prepare_decrypted_databases_can_refresh_keys_before_decrypt(self):
        config = load_config()
        config.wechat.decrypt_before_read = True
        config.wechat.refresh_keys_before_decrypt = True
        config.wechat.source_db_dir = "source"
        config.wechat.decrypted_db_dir = "out"
        config.wechat.keys_file = "keys.json"
        config.wechat.wechat_process_name = "Weixin.exe"
        keys = {"message/message_0.db": {"enc_key": "abc"}}
        with patch("daily_reporter.wechat_source.extract_keys", return_value=keys) as extract, patch("daily_reporter.wechat_source.sys.platform", "win32"):
            with patch("daily_reporter.wechat_source.decrypt_databases") as decrypt:
                with patch("daily_reporter.wechat_source.load_keys") as load:
                    prepare_decrypted_databases(config.wechat)
        extract.assert_called_once_with("source", output="keys.json", process_name="Weixin.exe")
        decrypt.assert_called_once_with("source", "out", keys, incremental=True)
        load.assert_not_called()

    def test_env_file_loads_without_overriding_existing_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / "secrets.env"
            env_path.write_text("DAILY_REPORTER_TEST_KEY=file-value\n", encoding="utf-8")
            with patch.dict(os.environ, {"DAILY_REPORTER_TEST_KEY": "existing"}):
                load_env_file(env_path)
                self.assertEqual(os.environ["DAILY_REPORTER_TEST_KEY"], "existing")
            with patch.dict(os.environ, {}, clear=True):
                load_env_file(env_path)
                self.assertEqual(os.environ["DAILY_REPORTER_TEST_KEY"], "file-value")

    def test_command_template_rendering(self):
        self.assertEqual(
            render_command(["dingding", "--text", "{report}"], {"report": "日报"}),
            ["dingding", "--text", "日报"],
        )

    def test_recipe_text_contains_dingtalk_command(self):
        self.assertIn("dws_report", recipe_text("dingtalk"))
        self.assertIn("定时日报", recipe_text("dingtalk"))

    def test_pipeline_plan_explains_core_steps(self):
        keys = [item["key"] for item in pipeline_plan()]
        self.assertIn("read_wechat_messages", keys)
        self.assertIn("generate_draft", keys)
        self.assertIn("send_dingtalk", keys)

    def test_pipeline_tracker_writes_status_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "status.json"
            tracker = PipelineTracker(status_file, mode="test")
            tracker.start("read_wechat_messages", "读取消息")
            tracker.complete("read_wechat_messages", "读取完成", raw_context_md=Path(tmp) / "raw.md")
            status = load_pipeline_status(status_file)
            self.assertEqual(status["status"], "running")
            step = next(item for item in status["steps"] if item["key"] == "read_wechat_messages")
            self.assertEqual(step["status"], "completed")
            self.assertEqual(status["artifacts"]["raw_context_md"], str(Path(tmp) / "raw.md"))

    def test_context_export_formats_plaintext_messages(self):
        messages = [
            ChatMessage(
                session_id="s1",
                session_name="项目群",
                is_group=True,
                sender="alice",
                create_time=datetime(2026, 6, 3, 9, 0),
                content="今天完成接口联调",
            )
        ]
        text = format_messages_markdown(messages)
        self.assertIn("项目群", text)
        self.assertIn("今天完成接口联调", text)
        with tempfile.TemporaryDirectory() as tmp:
            md_path, json_path = save_context(messages, tmp, datetime(2026, 6, 3, 10, 0), kind="raw")
            self.assertTrue(md_path.exists())
            self.assertTrue(json_path.exists())
            self.assertIn("raw", md_path.name)

    def test_context_does_not_render_binary_sender(self):
        messages = [
            ChatMessage(
                session_id="s1",
                session_name="项目群",
                is_group=True,
                sender="",
                create_time=datetime(2026, 6, 3, 9, 0),
                content="正常文本",
            )
        ]
        text = format_messages_markdown(messages)
        self.assertNotIn("b'", text)

    def test_ai_message_limit_is_global_and_optional(self):
        messages = [
            ChatMessage("s1", "项目群", True, "a", datetime(2026, 6, 3, 9, index), f"消息{index}")
            for index in range(5)
        ]
        limited = limit_messages_for_ai(messages, 2)
        self.assertEqual([item.content for item in limited], ["消息3", "消息4"])
        self.assertEqual(limit_messages_for_ai(messages, 0), messages)

    def test_active_sessions_are_derived_from_messages(self):
        messages = [
            ChatMessage("work", "项目群", True, "a", datetime(2026, 6, 3, 9, 0), "消息1"),
            ChatMessage("work", "项目群", True, "b", datetime(2026, 6, 3, 9, 1), "消息2"),
            ChatMessage("friend", "朋友", False, "c", datetime(2026, 6, 3, 9, 2), "消息3"),
        ]
        sessions = active_sessions_from_messages(messages)
        self.assertEqual([item.session_id for item in sessions], ["work", "friend"])
        self.assertEqual(sessions[0].message_count, 2)

    def test_classification_filters_private_messages(self):
        messages = [
            ChatMessage("work", "项目群", True, "a", datetime(2026, 6, 3, 9, 0), "工作消息"),
            ChatMessage("home", "家人群", True, "b", datetime(2026, 6, 3, 9, 1), "私人消息"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            labels_file = str(Path(tmp) / "labels.yaml")
            save_labels(
                labels_file,
                {
                    "work": SessionLabel("work", "项目群", "work_group", 0.9, "test", "now"),
                    "home": SessionLabel("home", "家人群", "private_group", 0.9, "test", "now"),
                },
            )
            config = load_config()
            config.classification.labels_file = labels_file
            filtered = filter_messages_by_labels(messages, config.classification)
            self.assertEqual([item.session_id for item in filtered], ["work"])

    def test_classification_preserves_existing_manual_labels(self):
        messages = [
            ChatMessage("work", "项目群", True, "a", datetime(2026, 6, 3, 9, 0), "工作消息"),
            ChatMessage("home", "家人群", True, "b", datetime(2026, 6, 3, 9, 1), "私人消息"),
        ]
        sessions = [
            ChatSession("work", "项目群新名字", True, 1),
            ChatSession("home", "家人群", True, 1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            labels_file = str(Path(tmp) / "labels.yaml")
            save_labels(
                labels_file,
                {
                    "work": SessionLabel("work", "项目群", "customer", 1.0, "manual", "old"),
                },
            )
            config = load_config()
            config.ai.api_key = ""
            config.ai.api_key_env = "DAILY_REPORTER_TEST_NO_KEY"
            config.classification.labels_file = labels_file
            classify_sessions(sessions, messages, config.classification, config.ai, {})
            labels = load_labels(labels_file)
            self.assertEqual(labels["work"].category, "customer")
            self.assertEqual(labels["work"].reason, "manual")
            self.assertEqual(labels["work"].session_name, "项目群新名字")
            self.assertEqual(labels["home"].category, "private_group")

    def test_empty_existing_category_is_classified_again(self):
        sessions = [
            ChatSession("work", "客户项目群", True, 1),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            labels_file = Path(tmp) / "labels.yaml"
            labels_file.write_text(
                """
sessions:
  work:
    session_name: 客户项目群
    category: ""
    confidence: 0
    reason: manual blank
    updated_at: old
    note: extra fields are ignored
""",
                encoding="utf-8",
            )
            config = load_config()
            config.ai.api_key = ""
            config.ai.api_key_env = "DAILY_REPORTER_TEST_NO_KEY"
            config.classification.labels_file = str(labels_file)
            classify_sessions(sessions, [], config.classification, config.ai, {})
            labels = load_labels(str(labels_file))
            self.assertEqual(labels["work"].category, "work_group")

    def test_classification_only_adds_active_sessions_passed_in(self):
        sessions = [
            ChatSession("active", "客户项目群", True, 1),
        ]
        messages = [
            ChatMessage("active", "客户项目群", True, "a", datetime(2026, 6, 3, 9, 0), "工作消息"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            labels_file = str(Path(tmp) / "labels.yaml")
            save_labels(
                labels_file,
                {
                    "old": SessionLabel("old", "很久不用的群", "friend", 1.0, "manual", "2025-01-01 00:00:00"),
                },
            )
            config = load_config()
            config.ai.api_key = ""
            config.ai.api_key_env = "DAILY_REPORTER_TEST_NO_KEY"
            config.classification.labels_file = labels_file
            classify_sessions(sessions, messages, config.classification, config.ai, {})
            labels = load_labels(labels_file)
            self.assertEqual(set(labels), {"active", "old"})
            self.assertEqual(labels["old"].updated_at, "2025-01-01 00:00:00")
            self.assertEqual(labels["active"].category, "work_group")

    def test_file_reviewer_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            reply = Path(tmp) / "reply.txt"
            config = ReviewConfig(
                mode="file",
                review_request_file=str(Path(tmp) / "request.md"),
                review_reply_file=str(reply),
                poll_interval_seconds=1,
                timeout_minutes=1,
            )

            def approve():
                time.sleep(0.1)
                reply.write_text(approval_text_for_current_request(config.review_request_file), encoding="utf-8")

            thread = threading.Thread(target=approve)
            thread.start()
            decision = Reviewer(config).request_review("draft")
            thread.join()
            self.assertTrue(decision.approved)

    def test_file_reviewer_can_keep_waiting_after_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            reply = Path(tmp) / "reply.txt"
            config = ReviewConfig(
                mode="file",
                review_request_file=str(Path(tmp) / "request.md"),
                review_reply_file=str(reply),
                poll_interval_seconds=0.02,
                timeout_minutes=0.001,
                timeout_action="keep_waiting",
            )

            def approve():
                time.sleep(0.12)
                reply.write_text(approval_text_for_current_request(config.review_request_file), encoding="utf-8")

            thread = threading.Thread(target=approve)
            thread.start()
            decision = Reviewer(config).request_review("draft")
            thread.join()
            self.assertTrue(decision.approved)

    def test_openclaw_weixin_client_loads_single_indexed_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            account_dir = state / "openclaw-weixin" / "accounts"
            account_dir.mkdir(parents=True)
            (state / "openclaw-weixin" / "accounts.json").write_text(json.dumps(["acc1"]), encoding="utf-8")
            (account_dir / "acc1.json").write_text(
                json.dumps({"token": "token-1", "baseUrl": "https://example.invalid"}),
                encoding="utf-8",
            )
            client = OpenClawWeixinClient(state_dir=str(state), target_user_id="user@im.wechat")
            self.assertEqual(client.account_id, "acc1")
            self.assertEqual(client.token, "token-1")
            self.assertEqual(client.base_url, "https://example.invalid")

    def test_openclaw_weixin_reviewer_uses_native_client(self):
        class FakeClient:
            def __init__(self, **kwargs):
                self.sent: list[str] = []
                self.request_id = ""

            def send_text(self, text):
                self.sent.append(text)
                match = re.search(r"确认 (DR-[0-9a-f]{12})", text)
                if match:
                    self.request_id = match.group(1)

            def poll_reply(self):
                return type("Reply", (), {"text": f"确认 {self.request_id}"})()

        with tempfile.TemporaryDirectory() as tmp:
            config = ReviewConfig(
                mode="openclaw_weixin",
                openclaw_target_user_id="user@im.wechat",
                review_request_file=str(Path(tmp) / "request.md"),
                review_reply_file=str(Path(tmp) / "reply.txt"),
                poll_interval_seconds=1,
                timeout_minutes=1,
            )
            with patch("daily_reporter.review.OpenClawWeixinClient", FakeClient):
                decision = Reviewer(config).request_review("draft")
            self.assertTrue(decision.approved)

    def test_weixin_login_config_update_preserves_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.yaml"
            config_path.write_text(
                """# keep me
review:
  # review comment
  mode: "file"
  openclaw_account_id: ""
  openclaw_target_user_id: ""
ai:
  api_key: "secret"
""",
                encoding="utf-8",
            )
            _update_weixin_review_config(
                str(config_path),
                "acc1",
                "user@im.wechat",
                "",
                context_token="ctx-1",
            )
            text = config_path.read_text(encoding="utf-8")
            self.assertIn("# keep me", text)
            self.assertIn("# review comment", text)
            self.assertIn('mode: "openclaw_weixin"', text)
            self.assertIn('openclaw_account_id: "acc1"', text)
            self.assertIn('openclaw_target_user_id: "user@im.wechat"', text)
            self.assertIn('openclaw_context_token: "ctx-1"', text)
            self.assertIn('api_key: "secret"', text)

    def test_dingtalk_dry_run_does_not_require_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            DingTalkSender(DingTalkConfig(dry_run=True)).send("report", Path(tmp) / "report.md")

    def test_dingtalk_disabled_does_not_require_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = DingTalkConfig(mode="disabled", dry_run=False)
            with patch("daily_reporter.dingtalk.run_command") as run:
                DingTalkSender(config).send("report", Path(tmp) / "report.md")
            run.assert_not_called()

    def test_dingtalk_sender_invokes_configured_command(self):
        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        config = DingTalkConfig(send_command=["dingding", "--text", "{report}"], dry_run=False)
        with patch("daily_reporter.dingtalk.run_command", return_value=Result()) as run:
            DingTalkSender(config).send("report text", Path("report.md"), approved=True)
            command, context = run.call_args.args
            self.assertEqual(command, ["dingding", "--text", "{report}"])
            self.assertEqual(context["report"], "report text")

    def test_dingtalk_sender_submits_dws_report_contents_file(self):
        class Result:
            returncode = 0
            stderr = ""

            def __init__(self, stdout: str):
                self.stdout = stdout

        with tempfile.TemporaryDirectory() as tmp:
            config = DingTalkConfig(
                mode="dws_report",
                dry_run=False,
                dws_path="dws",
                dws_template_name="定时日报",
                dws_template_id="tpl-1",
                dws_contents_dir=str(Path(tmp) / "dingtalk"),
            )
            template = {
                "result": {
                    "report_template_fields": [
                        {"field_name": "今日完成", "field_sort": "0", "field_type": "1"},
                    ]
                }
            }
            with patch("daily_reporter.dingtalk.run_command", side_effect=[Result(json.dumps(template)), Result("{}")]) as run:
                DingTalkSender(config).send("report text", Path(tmp) / "report.md", approved=True)
            submit_command = run.call_args_list[-1].args[0]
            contents_path = Path(submit_command[submit_command.index("--contents-file") + 1])
            contents = json.loads(contents_path.read_text(encoding="utf-8"))
            self.assertEqual(submit_command[:4], ["dws", "report", "entry", "submit"])
            self.assertEqual(contents[0]["key"], "今日完成")
            self.assertEqual(contents[0]["sort"], "0")
            self.assertEqual(contents[0]["type"], "1")
            self.assertEqual(contents[0]["content"], "report text")

    def test_self_test_generates_report(self):
        config = AppConfig()
        with tempfile.TemporaryDirectory() as tmp:
            storage = Path(tmp) / "db_storage"
            (storage / "message").mkdir(parents=True)
            (storage / "session").mkdir()
            config.wechat.decrypted_db_dir = str(storage)

            username = "example-project@chatroom"
            table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
            sent_at = int((datetime.now() - timedelta(seconds=5)).timestamp())
            with closing(sqlite3.connect(storage / "message" / "message_0.db")) as conn, conn:
                conn.execute("CREATE TABLE Name2Id (user_name TEXT PRIMARY KEY, is_session INTEGER)")
                conn.execute("INSERT INTO Name2Id VALUES (?, 1)", (username,))
                conn.execute(
                    f"CREATE TABLE {table} (create_time INTEGER, real_sender_id INTEGER, source TEXT, "
                    "message_content TEXT, compress_content BLOB)"
                )
                conn.execute(f"INSERT INTO {table} VALUES (?, 1, '', ?, NULL)", (sent_at, "完成接口联调"))
            original_cwd = Path.cwd()
            os.chdir(tmp)
            try:
                path = run_self_test(config)
                self.assertTrue(path.exists())
                self.assertIn("今日工作", path.read_text(encoding="utf-8"))
            finally:
                os.chdir(original_cwd)

    def test_doctor_reports_dry_run_dingtalk(self):
        config = load_config()
        config.wechat.decrypt_before_read = False
        config.wechat.refresh_keys_before_decrypt = False
        config.dingtalk.mode = "command"
        config.dingtalk.dry_run = True
        checks = run_doctor(config)
        item = next(check for check in checks if check.name == "dingtalk command")
        self.assertFalse(item.ok)
        self.assertIn("dry_run=true", item.detail)

    def test_doctor_reports_disabled_dingtalk(self):
        config = load_config()
        config.wechat.decrypt_before_read = False
        config.wechat.refresh_keys_before_decrypt = False
        config.dingtalk.mode = "disabled"
        checks = run_doctor(config)
        item = next(check for check in checks if check.name == "dingtalk command")
        self.assertFalse(item.ok)
        self.assertIn("disabled", item.detail)

    def test_startup_trigger_onstart(self):
        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        with patch("daily_reporter.startup.subprocess.run", return_value=Result()) as run, patch("daily_reporter.startup.sys.platform", "win32"):
            install_startup_task(trigger="onstart")
            args = run.call_args.args[0]
            self.assertIn("ONSTART", args)

    def test_startup_falls_back_without_highest_on_access_denied(self):
        class Denied:
            returncode = 1
            stdout = ""
            stderr = "ERROR: Access is denied."

        class Ok:
            returncode = 0
            stdout = ""
            stderr = ""

        with patch("daily_reporter.startup.subprocess.run", side_effect=[Denied(), Ok()]) as run, patch("daily_reporter.startup.sys.platform", "win32"):
            install_startup_task()
            self.assertEqual(run.call_count, 2)
            fallback_args = run.call_args.args[0]
            self.assertNotIn("HIGHEST", fallback_args)

    def test_startup_falls_back_to_startup_folder_when_tasks_denied(self):
        class Denied:
            returncode = 1
            stdout = ""
            stderr = "ERROR: Access is denied."

        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict("os.environ", {"APPDATA": tmp}):
                with patch("daily_reporter.startup.subprocess.run", side_effect=[Denied(), Denied()]), patch("daily_reporter.startup.sys.platform", "win32"):
                    install_startup_task()
                startup_file = (
                    Path(tmp)
                    / "Microsoft"
                    / "Windows"
                    / "Start Menu"
                    / "Programs"
                    / "Startup"
                    / STARTUP_FILE
                )
                self.assertTrue(startup_file.exists())

    def test_locate_nested_db_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "decrypted" / "wxid_x" / "db_storage"
            (root / "message").mkdir(parents=True)
            (root / "session").mkdir()
            self.assertEqual(locate_db_storage(Path(tmp)), root)

    def test_list_sessions_counts_message_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "db_storage"
            message_dir = root / "message"
            session_dir = root / "session"
            message_dir.mkdir(parents=True)
            session_dir.mkdir()
            username = "project-room@chatroom"
            table = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
            conn = sqlite3.connect(message_dir / "message_0.db")
            try:
                conn.execute("CREATE TABLE Name2Id (user_name TEXT PRIMARY KEY, is_session INTEGER)")
                conn.execute("INSERT INTO Name2Id VALUES (?, 1)", (username,))
                conn.execute(f"CREATE TABLE {table} (local_id INTEGER)")
                conn.execute(f"INSERT INTO {table} VALUES (1)")
                conn.execute(f"INSERT INTO {table} VALUES (2)")
                conn.commit()
            finally:
                conn.close()
            sessions = list_sessions(root)
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0].message_count, 2)
            self.assertTrue(sessions[0].is_group)


if __name__ == "__main__":
    unittest.main()
