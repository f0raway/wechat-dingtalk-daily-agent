from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any


def render_template(value: str, context: dict[str, Any]) -> str:
    rendered = value
    for key, item in context.items():
        rendered = rendered.replace("{" + key + "}", str(item))
    return rendered


def render_command(command: list[str] | str, context: dict[str, Any]) -> list[str] | str:
    if isinstance(command, str):
        return render_template(command, context)
    return [render_template(part, context) for part in command]


def run_command(command: list[str] | str, context: dict[str, Any], *, timeout: int = 120) -> subprocess.CompletedProcess:
    rendered = render_command(command, context)
    return subprocess.run(
        rendered,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=isinstance(rendered, str),
        timeout=timeout,
    )


def write_text(path: str | Path, text: str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return target
