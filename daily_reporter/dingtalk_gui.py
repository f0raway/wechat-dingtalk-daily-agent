from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .config import DingTalkConfig


class DingTalkGUIError(RuntimeError):
    pass


def _save_operations(path: Path, operations: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=".gui-operation-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(operations, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _load_operations(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "operations": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("operations"), dict):
        raise DingTalkGUIError(f"Invalid GUI operation log: {path}")
    return data


class MacOSDingTalkGUI:
    """Conservative Accessibility driver for a single, already focused report editor."""

    def __init__(self, config: DingTalkConfig) -> None:
        self.config = config
        self.operation_path = Path(config.gui_operation_file)

    def submit(self, report: str, report_file: Path, *, approved: bool = False) -> str:
        if not approved:
            raise DingTalkGUIError("DingTalk GUI submission requires explicit approval of this exact draft")
        if sys.platform != "darwin":
            raise DingTalkGUIError("macos_gui mode requires macOS; use command mode for another computer-use provider")
        if not report.strip():
            raise DingTalkGUIError("Refusing to submit an empty report")
        for field_name in (
            "gui_window_title_contains",
            "gui_organization_name",
            "gui_template_name",
            "gui_editor_identifier",
        ):
            if not getattr(self.config, field_name).strip():
                raise DingTalkGUIError(f"dingtalk.{field_name} is required before real GUI submission")
        with self._submission_lock():
            return self._submit_locked(report, report_file)

    @contextmanager
    def _submission_lock(self):
        self.operation_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.operation_path.with_suffix(".lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise DingTalkGUIError("Another DingTalk GUI submission is already in progress") from exc
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode("ascii"))
            yield
        finally:
            try:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _submit_locked(self, report: str, report_file: Path) -> str:
        operation_identity = "\0".join(
            [
                self.config.gui_app_name,
                self.config.gui_report_url,
                self.config.gui_organization_name,
                self.config.gui_template_name,
                self.config.gui_editor_identifier,
                report_file.name,
                report,
            ]
        )
        digest = hashlib.sha256(operation_identity.encode("utf-8")).hexdigest()
        operations = _load_operations(self.operation_path)
        previous = operations["operations"].get(digest)
        if previous:
            status = previous.get("status", "unknown")
            if status == "submit_clicked_unverified":
                return "already_submitted_ui_unverified"
            raise DingTalkGUIError(
                f"Report {digest[:12]} already has GUI status {status}; inspect DingTalk manually instead of retrying"
            )

        self._preflight()
        self._open_report_form()
        self._verify_form_identity()
        try:
            self._fill_and_verify(report)
        except Exception:
            self._record(digest, operations, "fill_uncertain", report_file)
            raise
        self._record(digest, operations, "filled_verified", report_file)
        self._verify_form_identity()
        clicked = self._click_submit()
        if not clicked:
            self._record(digest, operations, "awaiting_manual_submit", report_file)
            raise DingTalkGUIError(
                "Draft was filled and verified, but no submit button was clicked. "
                "Inspect and submit manually; do not rerun the automation blindly."
            )
        # A click is not a server acknowledgement. Persist it to prevent accidental duplicates.
        self._record(digest, operations, "submit_clicked_unverified", report_file, button=clicked)
        return "submit_clicked_unverified"

    def _record(
        self,
        digest: str,
        operations: dict[str, Any],
        status: str,
        report_file: Path,
        **extra: Any,
    ) -> None:
        operations["operations"][digest] = {
            "status": status,
            "report_file": str(report_file),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            **extra,
        }
        _save_operations(self.operation_path, operations)

    def _preflight(self) -> None:
        result = self._run(
            ["osascript", "-e", 'tell application "System Events" to return UI elements enabled'],
            timeout=15,
        )
        if result.returncode != 0:
            raise DingTalkGUIError(result.stderr.strip() or "Cannot inspect macOS Accessibility permission")
        if result.stdout.strip().lower() != "true":
            raise DingTalkGUIError(
                "Accessibility is disabled. Grant it to the terminal/agent host in macOS Privacy & Security settings."
            )

    def _open_report_form(self) -> None:
        result = self._run(["open", "-a", self.config.gui_app_name], timeout=20)
        if result.returncode != 0:
            raise DingTalkGUIError(result.stderr.strip() or "Cannot open DingTalk")
        if self.config.gui_report_url:
            result = self._run(["open", "-a", self.config.gui_app_name, self.config.gui_report_url], timeout=20)
            if result.returncode != 0:
                raise DingTalkGUIError(result.stderr.strip() or "Cannot open the configured DingTalk report URL")
        time.sleep(2)

    def inspect_form(self) -> str:
        """Return non-content AX metadata to help configure the guarded driver."""

        if sys.platform != "darwin":
            raise DingTalkGUIError("dingtalk-gui-inspect requires macOS")
        self._preflight()
        self._open_report_form()
        script = r'''
on run argv
    set appName to item 1 of argv
    tell application "System Events"
        tell process appName
            if not (exists window 1) then error "report_window_not_found" number 1201
            set outputLines to {"window_title=" & (name of window 1 as text)}
            try
                set editor to value of attribute "AXFocusedUIElement"
                repeat with attributeName in {"AXRole", "AXIdentifier", "AXLabel", "AXTitle", "AXDescription"}
                    try
                        set end of outputLines to (attributeName & "=" & (value of attribute attributeName of editor as text))
                    end try
                end repeat
            on error
                set end of outputLines to "editor=not_focused"
            end try
            set AppleScript's text item delimiters to linefeed
            return outputLines as text
        end tell
    end tell
end run
'''
        result = self._run(["osascript", "-", self.config.gui_app_name], input_text=script, timeout=30)
        if result.returncode != 0:
            raise DingTalkGUIError(result.stderr.strip() or "Cannot inspect DingTalk Accessibility metadata")
        return result.stdout.strip()

    def _verify_form_identity(self) -> None:
        script = r'''
on run argv
    set appName to item 1 of argv
    set titleMarker to item 2 of argv
    set organizationMarker to item 3 of argv
    set templateMarker to item 4 of argv
    tell application "System Events"
        tell process appName
            if not (exists window 1) then error "report_window_not_found" number 1101
            set windowTitle to name of window 1 as text
            if windowTitle does not contain titleMarker then error "unexpected_window_title" number 1102
            set foundOrganization to false
            set foundTemplate to false
            try
                set elementsList to entire contents of window 1
            on error
                error "form_contents_unreadable" number 1103
            end try
            repeat with elementItem in elementsList
                try
                    set elementRole to value of attribute "AXRole" of elementItem as text
                    if elementRole is not "AXTextArea" and elementRole is not "AXTextField" then
                        repeat with attributeName in {"AXValue", "AXTitle", "AXDescription", "AXLabel"}
                            try
                                set visibleText to value of attribute attributeName of elementItem as text
                                if visibleText contains organizationMarker then set foundOrganization to true
                                if visibleText contains templateMarker then set foundTemplate to true
                            end try
                        end repeat
                    end if
                end try
            end repeat
            if not foundOrganization then error "organization_marker_not_verified" number 1104
            if not foundTemplate then error "template_marker_not_verified" number 1105
            return "verified"
        end tell
    end tell
end run
'''
        result = self._run(
            [
                "osascript",
                "-",
                self.config.gui_app_name,
                self.config.gui_window_title_contains,
                self.config.gui_organization_name,
                self.config.gui_template_name,
            ],
            input_text=script,
            timeout=30,
        )
        if result.returncode != 0 or result.stdout.strip() != "verified":
            raise DingTalkGUIError(result.stderr.strip() or "DingTalk form identity verification failed")

    def _fill_and_verify(self, report: str) -> None:
        script = r'''
on run argv
    set appName to item 1 of argv
    set reportPath to item 2 of argv
    set expectedEditor to item 3 of argv
    set reportText to read POSIX file reportPath as «class utf8»
    tell application "System Events"
        tell process appName
            set frontmost to true
            delay 0.5
            set editor to missing value
            try
                set editor to value of attribute "AXFocusedUIElement"
            on error
                error "editor_not_focused" number 1001
            end try
            try
                set roleName to value of attribute "AXRole" of editor
            on error
                error "editor_role_unreadable" number 1002
            end try
            if roleName is not "AXTextArea" and roleName is not "AXTextField" then
                error "focused_element_is_not_report_editor" number 1003
            end if
            set identityMatches to false
            repeat with attributeName in {"AXIdentifier", "AXLabel", "AXTitle", "AXDescription"}
                try
                    if value of attribute attributeName of editor as text is expectedEditor then set identityMatches to true
                end try
            end repeat
            if not identityMatches then error "editor_identity_mismatch" number 1007
            try
                set oldText to value of attribute "AXValue" of editor as text
            on error
                error "existing_editor_value_unreadable" number 1008
            end try
            if oldText is not "" and oldText is not reportText then
                error "editor_contains_existing_draft" number 1004
            end if
            try
                set value of attribute "AXValue" of editor to reportText
            on error
                set the clipboard to reportText
                keystroke "a" using command down
                key code 51
                keystroke "v" using command down
            end try
            delay 0.8
            try
                set actualText to value of attribute "AXValue" of editor as text
            on error
                error "filled_text_not_verifiable" number 1005
            end try
            if actualText is not reportText then
                error "filled_text_mismatch" number 1006
            end if
            return "verified"
        end tell
    end tell
end run
'''
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as handle:
            handle.write(report)
            report_path = Path(handle.name)
        try:
            os.chmod(report_path, 0o600)
            result = self._run(
                ["osascript", "-", self.config.gui_app_name, str(report_path), self.config.gui_editor_identifier],
                input_text=script,
                timeout=30,
            )
        finally:
            report_path.unlink(missing_ok=True)
        if result.returncode != 0 or result.stdout.strip() != "verified":
            raise DingTalkGUIError(result.stderr.strip() or "DingTalk editor verification failed")

    def _click_submit(self) -> str:
        script = r'''
on run argv
    set appName to item 1 of argv
    set buttonNames to rest of argv
    tell application "System Events"
        tell process appName
            set frontmost to true
            try
                set elementsList to entire contents of window 1
            on error
                return ""
            end try
            repeat with elementItem in elementsList
                try
                    if value of attribute "AXRole" of elementItem is "AXButton" then
                        set buttonName to value of attribute "AXTitle" of elementItem as text
                        if buttonNames contains buttonName then
                            click elementItem
                            return buttonName
                        end if
                    end if
                end try
            end repeat
            return ""
        end tell
    end tell
end run
'''
        result = self._run(
            ["osascript", "-", self.config.gui_app_name, *self.config.gui_submit_button_names],
            input_text=script,
            timeout=30,
        )
        if result.returncode != 0:
            raise DingTalkGUIError(result.stderr.strip() or "DingTalk submit-button inspection failed")
        return result.stdout.strip()

    def _run(self, command: list[str], *, input_text: str | None = None, timeout: int) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(
                command,
                input=input_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DingTalkGUIError(f"GUI command failed: {Path(command[0]).name}: {exc}") from exc
