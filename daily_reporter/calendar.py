from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import requests
import yaml

from .config import CalendarConfig


def is_workday(day: date, config: CalendarConfig) -> bool:
    overrides = load_calendar_file(config.calendar_file)
    workdays = set(config.workday_overrides) | set(overrides.get("workdays", []))
    holidays = set(config.holiday_overrides) | set(overrides.get("holidays", []))
    iso = day.isoformat()
    if iso in holidays:
        return False
    if iso in workdays:
        return True
    if config.provider == "chinesecalendar":
        return _is_chinese_workday(day)
    if config.weekend_is_rest and day.weekday() >= 5:
        return False
    return True


def _is_chinese_workday(day: date) -> bool:
    try:
        from chinese_calendar import is_workday as chinese_is_workday
    except ImportError as exc:
        raise RuntimeError("calendar.provider=chinesecalendar requires package chinesecalendar") from exc
    return bool(chinese_is_workday(day))


def load_calendar_file(path: str) -> dict[str, list[str]]:
    target = Path(path)
    if not target.exists():
        return {"workdays": [], "holidays": []}
    with target.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {
        "workdays": list(data.get("workdays", []) or []),
        "holidays": list(data.get("holidays", []) or []),
    }


def save_calendar_file(path: str, workdays: list[str], holidays: list[str]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "workdays": sorted(set(workdays)),
        "holidays": sorted(set(holidays)),
    }
    target.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return target


def refresh_cn_calendar(year: int, config: CalendarConfig) -> Path:
    url = config.cn_holiday_api_url.format(year=year)
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    data = response.json()
    holiday_data: dict[str, Any] = data.get("holiday") or {}
    workdays: list[str] = []
    holidays: list[str] = []
    for key, item in holiday_data.items():
        iso = item.get("date") or f"{year}-{key}"
        if item.get("holiday"):
            holidays.append(iso)
        else:
            workdays.append(iso)
    return save_calendar_file(config.calendar_file, workdays, holidays)


def ensure_calendar_for_year(year: int, config: CalendarConfig) -> None:
    if not config.auto_fetch_cn_holidays:
        return
    data = load_calendar_file(config.calendar_file)
    if any(item.startswith(f"{year}-") for item in data["workdays"] + data["holidays"]):
        return
    refresh_cn_calendar(year, config)
