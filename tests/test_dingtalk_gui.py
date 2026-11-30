import fcntl
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from daily_reporter.config import DingTalkConfig
from daily_reporter.dingtalk import DingTalkSender
from daily_reporter.dingtalk_gui import DingTalkGUIError, MacOSDingTalkGUI


class DingTalkGUITests(unittest.TestCase):
    def _config(self, tmp: str, *, dry_run: bool = False) -> DingTalkConfig:
        return DingTalkConfig(
            mode="macos_gui",
            dry_run=dry_run,
            gui_operation_file=str(Path(tmp) / "gui-operations.json"),
            gui_window_title_contains="测试窗口",
            gui_organization_name="测试组织",
            gui_template_name="测试日报",
            gui_editor_identifier="report-editor",
        )

    def test_requires_explicit_approval_before_any_gui_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            gui = MacOSDingTalkGUI(self._config(tmp))
            with patch("daily_reporter.dingtalk_gui.subprocess.run") as run:
                with self.assertRaisesRegex(DingTalkGUIError, "explicit approval"):
                    gui.submit("日报", Path(tmp) / "final.md", approved=False)
            run.assert_not_called()

    def test_successful_click_is_logged_and_never_repeated(self):
        with tempfile.TemporaryDirectory() as tmp:
            gui = MacOSDingTalkGUI(self._config(tmp))
            with (
                patch("daily_reporter.dingtalk_gui.sys.platform", "darwin"),
                patch.object(gui, "_preflight"),
                patch.object(gui, "_open_report_form"),
                patch.object(gui, "_verify_form_identity"),
                patch.object(gui, "_fill_and_verify") as fill,
                patch.object(gui, "_click_submit", return_value="提交") as click,
            ):
                self.assertEqual(gui.submit("日报", Path(tmp) / "final.md", approved=True), "submit_clicked_unverified")
                self.assertEqual(gui.submit("日报", Path(tmp) / "final.md", approved=True), "already_submitted_ui_unverified")
            self.assertEqual(fill.call_count, 1)
            self.assertEqual(click.call_count, 1)
            operations = json.loads(Path(tmp, "gui-operations.json").read_text(encoding="utf-8"))
            self.assertEqual(list(operations["operations"].values())[0]["status"], "submit_clicked_unverified")

    def test_missing_button_stops_and_blocks_blind_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            gui = MacOSDingTalkGUI(self._config(tmp))
            with (
                patch("daily_reporter.dingtalk_gui.sys.platform", "darwin"),
                patch.object(gui, "_preflight"),
                patch.object(gui, "_open_report_form"),
                patch.object(gui, "_verify_form_identity"),
                patch.object(gui, "_fill_and_verify") as fill,
                patch.object(gui, "_click_submit", return_value=""),
            ):
                with self.assertRaisesRegex(DingTalkGUIError, "no submit button"):
                    gui.submit("日报", Path(tmp) / "final.md", approved=True)
                with self.assertRaisesRegex(DingTalkGUIError, "awaiting_manual_submit"):
                    gui.submit("日报", Path(tmp) / "final.md", approved=True)
            self.assertEqual(fill.call_count, 1)

    def test_concurrent_submission_is_rejected_before_gui_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            gui = MacOSDingTalkGUI(self._config(tmp))
            lock_path = Path(tmp, "gui-operations.lock")
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with (
                    patch("daily_reporter.dingtalk_gui.sys.platform", "darwin"),
                    patch.object(gui, "_preflight") as preflight,
                ):
                    with self.assertRaisesRegex(DingTalkGUIError, "already in progress"):
                        gui.submit("日报", Path(tmp) / "final.md", approved=True)
                preflight.assert_not_called()
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def test_real_command_backend_also_requires_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = DingTalkConfig(mode="command", dry_run=False, send_command=["noop"])
            with patch("daily_reporter.dingtalk.run_command") as run:
                with self.assertRaisesRegex(RuntimeError, "explicit approval"):
                    DingTalkSender(config).send("日报", Path(tmp) / "final.md")
            run.assert_not_called()

    def test_sender_dry_run_does_not_touch_gui(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("daily_reporter.dingtalk_gui.MacOSDingTalkGUI.submit") as submit:
                DingTalkSender(self._config(tmp, dry_run=True)).send("日报", Path(tmp) / "final.md")
            submit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
