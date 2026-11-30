from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .commands import run_command, write_text
from .config import DingTalkConfig


class DingTalkSender:
    def __init__(self, config: DingTalkConfig):
        self.config = config

    def send(self, report: str, report_file: Path, *, approved: bool = False) -> None:
        if self.config.mode == "disabled":
            return
        if self.config.dry_run:
            return
        if not approved:
            raise RuntimeError("Real DingTalk submission requires explicit approval of the exact draft")
        if self.config.mode == "macos_gui":
            from .dingtalk_gui import MacOSDingTalkGUI

            MacOSDingTalkGUI(self.config).submit(report, report_file, approved=approved)
            return
        if self.config.mode == "dws_report":
            self._send_dws_report(report, report_file)
            return
        if not self.config.send_command:
            raise RuntimeError("dingtalk.send_command is required when dry_run=false")
        context = {
            "report": report,
            "report_file": report_file,
            "report_sha256": hashlib.sha256(report.encode("utf-8")).hexdigest(),
            "date": datetime.now().date().isoformat(),
        }
        result = run_command(self.config.send_command, context, timeout=self.config.timeout_seconds)
        if result.returncode != 0:
            raise RuntimeError(f"dingtalk send_command failed: {result.stderr.strip()}")

    def _send_dws_report(self, report: str, report_file: Path) -> None:
        template = self._load_dws_template()
        template_id = self.config.dws_template_id or _template_id(template)
        if not template_id:
            raise RuntimeError("dws report template id not found; set dingtalk.dws_template_id")
        contents = self._build_dws_contents(template, report, report_file)
        if not contents:
            raise RuntimeError("dws report contents is empty; set dingtalk.dws_field_values or dws_report_field_name")
        contents_path = self._write_contents_file(contents)
        command = [
            self.config.dws_path,
            "report",
            "entry",
            "submit",
            "--template-id",
            template_id,
            "--contents-file",
            str(contents_path),
            "--dd-from",
            self.config.dws_dd_from,
            "--format",
            "json",
            "--yes",
        ]
        if self.config.dws_to_user_ids:
            command.extend(["--to-user-ids", ",".join(self.config.dws_to_user_ids)])
        if self.config.dws_to_chat:
            command.append("--to-chat")
        result = run_command(command, {}, timeout=self.config.timeout_seconds)
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"dws report submit failed: {detail}")

    def _load_dws_template(self) -> dict[str, Any]:
        if not self.config.dws_template_name:
            return {"template_id": self.config.dws_template_id, "fields": []}
        template = self._run_dws_json(
            [
                self.config.dws_path,
                "report",
                "template",
                "get",
                "--name",
                self.config.dws_template_name,
                "--format",
                "json",
                "--yes",
            ],
            "dws report template get failed",
        )
        if self.config.dws_template_id or _template_id(template):
            return template
        if self.config.dws_template_id:
            return {"template_id": self.config.dws_template_id, "fields": _template_fields(template)}
        candidates = self._run_dws_json(
            [self.config.dws_path, "report", "template", "list", "--format", "json", "--yes"],
            "dws report template list failed",
        )
        for item in _walk_dicts(candidates):
            if _template_name(item) == self.config.dws_template_name:
                merged = dict(template)
                merged.setdefault("template_id", _template_id(item))
                return merged
        if _template_fields(template):
            return template
        raise RuntimeError(f"dws report template not found: {self.config.dws_template_name}")

    def _build_dws_contents(self, template: dict[str, Any], report: str, report_file: Path) -> list[dict[str, str]]:
        context = {
            "report": report,
            "report_file": report_file,
            "date": datetime.now().date().isoformat(),
        }
        fields = _template_fields(template)
        by_name = {_field_name(field): field for field in fields if _field_name(field)}
        contents: list[dict[str, str]] = []
        for field_name, value_template in self.config.dws_field_values.items():
            field = by_name.get(field_name, {"field_name": field_name, "type": "1"})
            contents.append(_content_item(field, _render_value(value_template, context)))
        if contents:
            return contents
        target_field = None
        if self.config.dws_report_field_name:
            target_field = by_name.get(self.config.dws_report_field_name)
            if target_field is None:
                raise RuntimeError(f"dws report field not found: {self.config.dws_report_field_name}")
        if target_field is None:
            target_field = next((field for field in fields if _field_type(field) == "1"), None)
        if target_field is None:
            raise RuntimeError("dws report template has no text field; set dingtalk.dws_field_values")
        return [_content_item(target_field, report)]

    def _write_contents_file(self, contents: list[dict[str, str]]) -> Path:
        today = datetime.now().strftime("%Y-%m-%d")
        target = Path(self.config.dws_contents_dir) / f"{today}-contents.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(contents, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    def _run_dws_json(self, command: list[str], error_prefix: str) -> dict[str, Any]:
        result = run_command(command, {}, timeout=self.config.timeout_seconds)
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise RuntimeError(f"{error_prefix}: {detail}")
        try:
            data = json.loads(result.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{error_prefix}: invalid JSON output") from exc
        return data if isinstance(data, dict) else {"items": data}


def save_report(drafts_dir: str, report: str, suffix: str = "final", *, report_date: date | None = None) -> Path:
    day = report_date or datetime.now().date()
    target = Path(drafts_dir) / f"{day.isoformat()}-{suffix}.md"
    return write_text(target, report)


def _template_id(template: dict[str, Any]) -> str:
    for item in _walk_dicts(template):
        for key in ("template_id", "templateId", "report_template_id", "reportTemplateId", "id"):
            value = item.get(key)
            if value:
                return str(value)
    return ""


def _template_name(template: dict[str, Any]) -> str:
    for key in ("template_name", "templateName", "name"):
        value = template.get(key)
        if value:
            return str(value)
    return ""


def _template_fields(template: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("fields", "contents", "report_template_fields", "reportTemplateFields", "template_fields", "templateFields"):
        value = template.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    for item in _walk_dicts(template):
        if item is template:
            continue
        fields = _template_fields(item)
        if fields:
            return fields
    return []


def _field_name(field: dict[str, Any]) -> str:
    for key in ("field_name", "fieldName", "label", "name", "title"):
        value = field.get(key)
        if value:
            return str(value)
    return ""


def _field_id(field: dict[str, Any]) -> str:
    for key in ("field_id", "fieldId", "id", "key"):
        value = field.get(key)
        if value:
            return str(value)
    return _field_name(field)


def _field_type(field: dict[str, Any]) -> str:
    for key in ("field_type", "fieldType", "type", "contentType"):
        value = field.get(key)
        if value is not None:
            return str(value)
    return "1"


def _field_sort(field: dict[str, Any]) -> str:
    for key in ("field_sort", "fieldSort", "sort"):
        value = field.get(key)
        if value is not None:
            return str(value)
    return "0"


def _content_item(field: dict[str, Any], value: str) -> dict[str, str]:
    return {
        "key": _field_name(field),
        "sort": _field_sort(field),
        "content": value,
        "contentType": "markdown" if _field_type(field) == "1" else "origin",
        "type": _field_type(field),
    }


def _render_value(template: str, context: dict[str, Any]) -> str:
    rendered = template
    for key, value in context.items():
        rendered = rendered.replace("{" + key + "}", str(value))
    return rendered


def _walk_dicts(value: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        found.append(value)
        for item in value.values():
            found.extend(_walk_dicts(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_walk_dicts(item))
    return found
