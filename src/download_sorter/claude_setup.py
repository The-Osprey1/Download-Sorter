"""Adding Download Sorter to the Claude app on this PC (no Qt).

The Claude desktop app keeps the programs it may start in
``claude_desktop_config.json`` under ``mcpServers``. "Add to Claude" writes one
entry there that starts ``DownloadSorter-cli.exe --claude``. Everything else in
that file is kept as it is, a copy of the old file is saved next to it first, and
a file that can't be read is never overwritten.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import sys

from download_sorter.store_edition import path_for_other_programs

ENTRY_NAME = "download-sorter"
CONFIG_NAME = "claude_desktop_config.json"


@dataclass
class SetupOutcome:
    ok: bool
    message: str
    written: list[Path] = field(default_factory=list)


def launch_command(data_dir: Path) -> tuple[str, list[str], dict[str, str]]:
    """What the Claude app runs: the installed CLI, or this checkout's Python in development."""
    exe_dir = Path(sys.executable).resolve().parent
    frozen_cli = exe_dir / "DownloadSorter-cli.exe"
    if getattr(sys, "frozen", False) and frozen_cli.is_file():
        return str(path_for_other_programs(frozen_cli)), ["--claude"], {}
    src_root = Path(__file__).resolve().parents[1]
    return str(Path(sys.executable).resolve()), ["-m", "download_sorter", "--claude"], {"PYTHONPATH": str(src_root)}


def config_files(env: dict[str, str] | None = None) -> list[Path]:
    """Where the Claude app keeps its settings: the usual place and the Microsoft Store copy.

    Only folders that exist are returned, except the usual place, which is
    returned when no Claude folder exists at all (Claude makes it on first start).
    """
    env = dict(os.environ if env is None else env)
    found: list[Path] = []
    appdata = env.get("APPDATA", "")
    usual = Path(appdata) / "Claude" / CONFIG_NAME if appdata else None
    if usual is not None and usual.parent.is_dir():
        found.append(usual)
    local = env.get("LOCALAPPDATA", "")
    if local:
        packages = Path(local) / "Packages"
        try:
            for pkg in sorted(packages.glob("Claude_*")):
                folder = pkg / "LocalCache" / "Roaming" / "Claude"
                if folder.is_dir():
                    found.append(folder / CONFIG_NAME)
        except OSError:
            pass
    if not found and usual is not None:
        found.append(usual)
    return found


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".before-download-sorter.bak"))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def is_added(env: dict[str, str] | None = None) -> bool:
    for path in config_files(env):
        try:
            servers = _read(path).get("mcpServers")
        except (OSError, ValueError):
            continue
        if isinstance(servers, dict) and ENTRY_NAME in servers:
            return True
    return False


def add_to_claude(data_dir: Path, env: dict[str, str] | None = None) -> SetupOutcome:
    command, args, extra_env = launch_command(data_dir)
    entry: dict = {"command": command, "args": args}
    if extra_env:
        entry["env"] = extra_env
    written: list[Path] = []
    problems: list[str] = []
    for path in config_files(env):
        try:
            data = _read(path)
        except (OSError, ValueError):
            problems.append(f"{path} could not be read, so it was left alone")
            continue
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
        servers[ENTRY_NAME] = entry
        data["mcpServers"] = servers
        try:
            _write(path, data)
        except OSError as exc:
            problems.append(f"{path} could not be saved ({exc})")
            continue
        written.append(path)
    if written:
        msg = "Added. Quit Claude fully (right-click its tray icon, Quit) and open it again to connect."
        if problems:
            msg += " " + "; ".join(problems) + "."
        return SetupOutcome(True, msg, written)
    return SetupOutcome(False, "; ".join(problems) or "The Claude app's settings folder was not found.")


def remove_from_claude(env: dict[str, str] | None = None) -> SetupOutcome:
    written: list[Path] = []
    for path in config_files(env):
        try:
            data = _read(path)
        except (OSError, ValueError):
            continue
        servers = data.get("mcpServers")
        if isinstance(servers, dict) and ENTRY_NAME in servers:
            del servers[ENTRY_NAME]
            try:
                _write(path, data)
            except OSError:
                continue
            written.append(path)
    if written:
        return SetupOutcome(True, "Removed from the Claude app.", written)
    return SetupOutcome(True, "It wasn't added to the Claude app.")


def claude_code_command(data_dir: Path) -> str:
    """The line that adds Download Sorter to Claude Code, for people who use it."""
    command, args, _env = launch_command(data_dir)
    quoted = f'"{command}"' if " " in command else command
    return f"claude mcp add {ENTRY_NAME} -- {quoted} {' '.join(args)}"


__all__ = [
    "ENTRY_NAME",
    "SetupOutcome",
    "add_to_claude",
    "claude_code_command",
    "config_files",
    "is_added",
    "launch_command",
    "remove_from_claude",
]
