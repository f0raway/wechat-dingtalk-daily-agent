import plistlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from daily_reporter.config import AppConfig, validate_config
from daily_reporter.openclaw_weixin import _open_url
from daily_reporter.startup import (
    MAC_LAUNCH_AGENT_LABEL,
    install_startup_task,
    uninstall_startup_task,
)
from daily_reporter.wechat_source import prepare_decrypted_databases


class Result:
    returncode = 0
    stdout = ""
    stderr = ""


class MacOSCompatibilityTests(unittest.TestCase):
    def test_install_startup_writes_and_bootstraps_launch_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            plist = Path(tmp) / "LaunchAgents" / f"{MAC_LAUNCH_AGENT_LABEL}.plist"
            with (
                patch("daily_reporter.startup.sys.platform", "darwin"),
                patch("daily_reporter.startup._mac_launch_agent_path", return_value=plist),
                patch("daily_reporter.startup.subprocess.run", return_value=Result()) as run,
                patch.dict("os.environ", {"SQLCIPHER_LIBRARY": "/custom/libsqlcipher.dylib"}),
            ):
                install_startup_task("config.yaml", "profile.yaml")
            payload = plistlib.loads(plist.read_bytes())
            self.assertEqual(payload["Label"], MAC_LAUNCH_AGENT_LABEL)
            self.assertTrue(payload["RunAtLoad"])
            self.assertFalse(payload["KeepAlive"])
            self.assertEqual(payload["ProgramArguments"][1:5], ["-m", "daily_reporter.cli", "daemon", "-c"])
            self.assertTrue(Path(payload["ProgramArguments"][5]).is_absolute())
            self.assertEqual(payload["EnvironmentVariables"]["SQLCIPHER_LIBRARY"], "/custom/libsqlcipher.dylib")
            self.assertEqual(run.call_args_list[-1].args[0][:2], ["launchctl", "bootstrap"])

    def test_uninstall_startup_removes_launch_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            plist = Path(tmp) / f"{MAC_LAUNCH_AGENT_LABEL}.plist"
            plist.write_bytes(b"fixture")
            with (
                patch("daily_reporter.startup.sys.platform", "darwin"),
                patch("daily_reporter.startup._mac_launch_agent_path", return_value=plist),
                patch("daily_reporter.startup.subprocess.run", return_value=Result()) as run,
            ):
                uninstall_startup_task()
            self.assertFalse(plist.exists())
            self.assertEqual(run.call_args.args[0][:2], ["launchctl", "bootout"])

    def test_uninstall_preserves_plist_on_real_bootout_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            plist = Path(tmp) / f"{MAC_LAUNCH_AGENT_LABEL}.plist"
            plist.write_bytes(b"fixture")
            failure = Result()
            failure.returncode = 1
            failure.stderr = "Permission denied"
            with (
                patch("daily_reporter.startup.sys.platform", "darwin"),
                patch("daily_reporter.startup._mac_launch_agent_path", return_value=plist),
                patch("daily_reporter.startup.subprocess.run", return_value=failure),
            ):
                with self.assertRaisesRegex(RuntimeError, "Permission denied"):
                    uninstall_startup_task()
            self.assertTrue(plist.exists())

    def test_rejects_invalid_database_read_mode(self):
        config = AppConfig()
        config.wechat.read_mode = "invalid"
        with self.assertRaisesRegex(ValueError, "wechat.read_mode"):
            validate_config(config)

    def test_macos_does_not_run_windows_key_refresh(self):
        config = AppConfig()
        config.wechat.source_db_dir = "source"
        config.wechat.decrypt_before_read = True
        config.wechat.refresh_keys_before_decrypt = True
        with patch("daily_reporter.wechat_source.sys.platform", "darwin"):
            with self.assertRaisesRegex(RuntimeError, "bootstrap_keys.py"):
                prepare_decrypted_databases(config.wechat)

    def test_qr_login_opens_cross_platform_browser(self):
        with patch("daily_reporter.openclaw_weixin.webbrowser.open") as open_browser:
            _open_url("https://example.invalid/artificial-qr")
        open_browser.assert_called_once_with("https://example.invalid/artificial-qr")


if __name__ == "__main__":
    unittest.main()
