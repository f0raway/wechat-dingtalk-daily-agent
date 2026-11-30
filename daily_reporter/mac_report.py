from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .calendar import is_workday
from .config import AppConfig

SECTIONS = ("今日完成工作", "明日计划", "工作心得体会")
TIMEZONE = ZoneInfo("Asia/Shanghai")


def is_scheduled_workday(config: AppConfig, report_date: date) -> bool:
    if config.calendar.provider != "chinesecalendar":
        raise ValueError("scheduled Mac reports require the Chinese workday calendar")
    return is_workday(report_date, config.calendar)


def prepare_mac_report(
    config: AppConfig,
    notes_path: Path,
    report_date: date,
    *,
    scheduled: bool = False,
) -> Path | None:
    if report_date > datetime.now(TIMEZONE).date():
        raise ValueError("the report date cannot be in the future")
    if scheduled and not is_scheduled_workday(config, report_date):
        return None

    notes = json.loads(notes_path.read_text(encoding="utf-8-sig"))
    if not isinstance(notes, dict) or set(notes) != set(SECTIONS):
        raise ValueError(f"work notes must contain exactly: {', '.join(SECTIONS)}")
    if not all(isinstance(note, str) for note in notes.values()):
        raise ValueError("each work note must be a string")
    fields = {label: notes[label].strip() for label in SECTIONS}
    if not fields[SECTIONS[0]]:
        raise ValueError("the report requires verified work in 今日完成工作")
    fields[SECTIONS[0]] = f"日报日期：{report_date.isoformat()}\n{fields[SECTIONS[0]]}"

    payload = {"report_date": report_date.isoformat(), "template": "日报", "fields": fields}
    version = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    record = {**payload, "version": version}
    directory = Path(config.runtime.drafts_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{report_date.isoformat()}-mac-{version}.json"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return path
