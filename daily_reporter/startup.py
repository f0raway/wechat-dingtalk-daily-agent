from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path


TASK_NAME = "AutoDingTalkDailyReporter"
STARTUP_FILE = "AutoDingTalkDailyReporter.vbs"
LEGACY_STARTUP_FILE = "AutoDingTalkDailyReporter.cmd"
MAC_LAUNCH_AGENT_LABEL = "com.local.AutoDingTalkDailyReporter"


def _daemon_command(config_path: str, profile_path: str) -> str:
    python = sys.executable
    cwd = Path.cwd()
    return f'cd /d "{cwd}" && "{python}" -m daily_reporter.cli daemon -c "{config_path}" -p "{profile_path}"'


def _hidden_launcher_command(config_path: str, profile_path: str) -> str:
    launcher = _write_hidden_launcher(Path.cwd(), config_path, profile_path)
    return f'wscript.exe "{launcher}"'


def _write_hidden_launcher(folder: Path, config_path: str, profile_path: str, *, name: str = "run_daily_reporter_hidden.vbs") -> Path:
    target = folder / name
    content = (
        'Set shell = CreateObject("WScript.Shell")\n'
        'Set fso = CreateObject("Scripting.FileSystemObject")\n'
        'base = fso.GetParentFolderName(WScript.ScriptFullName)\n'
        'shell.CurrentDirectory = base\n'
        'venvPython = base & "\\.venv\\Scripts\\python.exe"\n'
        'If fso.FileExists(venvPython) Then\n'
        f'  shell.Run """" & venvPython & """ -m daily_reporter.cli daemon -c {_vbs_arg(config_path)} -p {_vbs_arg(profile_path)}", 0, False\n'
        'Else\n'
        f'  shell.Run "py -m daily_reporter.cli daemon -c {_vbs_arg(config_path)} -p {_vbs_arg(profile_path)}", 0, False\n'
        'End If\n'
    )
    target.write_text(content, encoding="utf-8")
    return target


def _startup_folder() -> Path:
    appdata = os.getenv("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA is not set; cannot locate Windows Startup folder")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def install_startup_file(config_path: str = "config.yaml", profile_path: str = "profile.yaml") -> Path:
    folder = _startup_folder()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / STARTUP_FILE
    command = f'"{sys.executable}" -m daily_reporter.cli daemon -c "{config_path}" -p "{profile_path}"'
    content = (
        'Set shell = CreateObject("WScript.Shell")\n'
        f'shell.CurrentDirectory = "{_vbs_escape(str(Path.cwd()))}"\n'
        f'shell.Run "{_vbs_escape(command)}", 0, False\n'
    )
    target.write_text(content, encoding="utf-8")
    legacy = folder / LEGACY_STARTUP_FILE
    if legacy.exists():
        legacy.unlink()
    return target


def uninstall_startup_file() -> bool:
    removed = False
    for name in (STARTUP_FILE, LEGACY_STARTUP_FILE):
        target = _startup_folder() / name
        if target.exists():
            target.unlink()
            removed = True
    return removed


def _mac_launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_LAUNCH_AGENT_LABEL}.plist"


def _mac_launch_target() -> str:
    return f"gui/{os.getuid()}/{MAC_LAUNCH_AGENT_LABEL}"


def _install_mac_launch_agent(config_path: str, profile_path: str, trigger: str) -> None:
    if trigger.lower() != "onlogon":
        raise ValueError("macOS launchd startup supports trigger=onlogon only")
    target = _mac_launch_agent_path()
    logs_dir = Path.cwd() / "runtime" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": MAC_LAUNCH_AGENT_LABEL,
        "ProgramArguments": [
            sys.executable,
            "-m",
            "daily_reporter.cli",
            "daemon",
            "-c",
            str(Path(config_path).expanduser().resolve()),
            "-p",
            str(Path(profile_path).expanduser().resolve()),
        ],
        "WorkingDirectory": str(Path.cwd().resolve()),
        "RunAtLoad": True,
        "KeepAlive": False,
        "ProcessType": "Background",
        "StandardOutPath": str(logs_dir / "launchd.out.log"),
        "StandardErrorPath": str(logs_dir / "launchd.err.log"),
    }
    sqlcipher_library = os.getenv("SQLCIPHER_LIBRARY", "").strip()
    if sqlcipher_library:
        payload["EnvironmentVariables"] = {"SQLCIPHER_LIBRARY": sqlcipher_library}
    temporary = target.with_suffix(".tmp")
    with temporary.open("wb") as handle:
        plistlib.dump(payload, handle, sort_keys=True)
    os.chmod(temporary, 0o644)
    os.replace(temporary, target)

    domain = f"gui/{os.getuid()}"
    # Replace an older installation without using sudo or a shell command string.
    subprocess.run(
        ["launchctl", "bootout", domain, str(target)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    result = subprocess.run(
        ["launchctl", "bootstrap", domain, str(target)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "launchctl bootstrap failed")


def _uninstall_mac_launch_agent() -> None:
    target = _mac_launch_agent_path()
    result = subprocess.run(
        ["launchctl", "bootout", _mac_launch_target()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        detail = (result.stderr + result.stdout).strip()
        not_loaded = any(
            marker in detail.lower()
            for marker in ("could not find service", "no such process", "not found", "does not exist")
        )
        if not not_loaded:
            raise RuntimeError(detail or "launchctl bootout failed; LaunchAgent was not removed")
    if target.exists():
        target.unlink()


def install_startup_task(
    config_path: str = "config.yaml",
    profile_path: str = "profile.yaml",
    *,
    trigger: str = "onlogon",
) -> None:
    if sys.platform == "darwin":
        _install_mac_launch_agent(config_path, profile_path, trigger)
        return
    if sys.platform != "win32":
        raise RuntimeError("startup registration is supported on Windows and macOS only")
    command = _hidden_launcher_command(config_path, profile_path)
    schedule = {"onlogon": "ONLOGON", "onstart": "ONSTART"}.get(trigger.lower())
    if schedule is None:
        raise ValueError("trigger must be 'onlogon' or 'onstart'")
    base_args = [
            "schtasks",
            "/Create",
            "/TN",
            TASK_NAME,
            "/SC",
            schedule,
            "/TR",
            command,
    ]
    elevated_args = [
            *base_args,
            "/RL",
            "HIGHEST",
            "/F",
    ]
    result = subprocess.run(
        elevated_args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 and "access is denied" in (result.stderr + result.stdout).lower():
        result = subprocess.run(
            [*base_args, "/F"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    if result.returncode != 0 and "access is denied" in (result.stderr + result.stdout).lower():
        install_startup_file(config_path, profile_path)
        return
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())


def uninstall_startup_task() -> None:
    if sys.platform == "darwin":
        _uninstall_mac_launch_agent()
        return
    if sys.platform != "win32":
        raise RuntimeError("startup registration is supported on Windows and macOS only")
    result = subprocess.run(
        ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    removed_file = uninstall_startup_file()
    if result.returncode != 0 and not removed_file:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())


def startup_entry_status() -> tuple[bool, str]:
    if sys.platform == "darwin":
        target = _mac_launch_agent_path()
        if not target.exists():
            return False, f"LaunchAgent not installed: {target}"
        result = subprocess.run(
            ["launchctl", "print", _mac_launch_target()],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if result.returncode == 0:
            return True, f"LaunchAgent loaded: {MAC_LAUNCH_AGENT_LABEL}"
        return False, f"LaunchAgent plist exists but is not loaded: {target}"
    if sys.platform != "win32":
        return False, "startup registration is supported on Windows and macOS only"
    task = subprocess.run(
        ["schtasks", "/Query", "/TN", TASK_NAME],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if task.returncode == 0:
        return True, f"scheduled task: {TASK_NAME}"
    startup_file = _startup_folder() / STARTUP_FILE
    if startup_file.exists():
        return True, f"startup folder: {startup_file}"
    legacy_file = _startup_folder() / LEGACY_STARTUP_FILE
    if legacy_file.exists():
        return True, f"startup folder legacy cmd: {legacy_file}"
    return False, "not installed"


def _vbs_escape(value: str) -> str:
    return value.replace('"', '""')


def _vbs_arg(value: str) -> str:
    escaped = _vbs_escape(value)
    return f'""{escaped}""' if any(char.isspace() for char in value) else escaped
