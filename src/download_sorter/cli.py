"""CLI entry point for Download Sorter (--status, --explain, --simulate, --sort-now, --undo, --home, --tray, --quit)."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
import sys
from typing import Any

from download_sorter import __version__
from download_sorter.config import load_config
from download_sorter.db import StateDB
from download_sorter.ipc import DEFAULT_IPC_NAME, send_ipc_command
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, candidate_from_path, evaluate
from download_sorter.service import SorterService

# The running app answers these once the files have actually been moved.
_WORK_REPLY_TIMEOUT_MS = 120_000


def _ask_running_app(cmd: str) -> dict[str, Any] | None:
    """The running app's answer, or None when it isn't running and the work should be done here.

    An app that has the command but stays silent is still doing it, so nothing is done twice.
    """
    resp = send_ipc_command(cmd, reply_timeout_ms=_WORK_REPLY_TIMEOUT_MS, if_silent={"ok": False, "working": True})
    if resp is not None and resp.get("working"):
        print("Download Sorter is still working on it. Activity in the app shows when it is done.")
        raise SystemExit(0)
    return resp


def _explain_candidate(filename: str, url: str) -> FileCandidate:
    """The file to explain: the real one when ``filename`` names a file on disk.

    A real file brings what a bare name cannot: the website Windows recorded it
    came from, its size and age, its contents (for a ``.bin`` or ``.zip`` that is
    really something else) and the words inside a PDF.
    """
    path = Path(filename).expanduser()
    try:
        is_file = path.is_file()
    except OSError:
        is_file = False
    if not is_file:
        return FileCandidate(filename=filename, source_url=url)
    cand = candidate_from_path(path.resolve())
    return replace(cand, source_url=url) if url else cand


def _print_explain(filename: str, url: str, paths: AppPaths) -> int:
    cfg = load_config(paths)
    cand = _explain_candidate(filename, url)
    dec = evaluate(cand, cfg)
    print(f"File:     {filename}")
    if cand.path is not None and not url and cand.source_url:
        print(f"From:     {cand.source_url}")
    if url:
        print(f"URL:      {url}")
    print(f"Action:   {dec.action.upper()}")
    print(f"Dest:     {dec.relative_dest.parent if dec.relative_dest else '(stays in Downloads)'}")
    if dec.relative_dest is not None and dec.relative_dest.name != cand.filename:
        print(f"New name: {dec.relative_dest.name}")
    print(f"Why:      {dec.reason}")
    print("Trace:")
    for step in dec.trace:
        tag = "MATCH" if step.matched else "SKIP "
        print(f"  [{tag}] {step.stage} | {step.label}: {step.detail}")
    return 0


def _print_simulate(paths: AppPaths) -> int:
    svc = SorterService(paths)
    results = svc.simulate_top_level()
    print(f"Read-only top-level simulation on: {svc.watch_root}")
    print(f"Top-level files inspected: {len(results)} (subfolders untouched)")
    for path, dec in results:
        dest = str(dec.relative_dest.parent) if dec.relative_dest else "(stay)"
        print(f"  - {path.name:<48} -> {dec.action:<6} {dest:<24} | {dec.reason}")
    return 0


def _print_checkup(paths: AppPaths) -> int:
    """Run the folder checkup read-only and print every finding. Moves nothing."""
    from download_sorter import checkup

    svc = SorterService(paths)
    root = svc.watch_root
    result = checkup.run_checkup(root, svc.config, loose=svc.simulate_top_level())
    print(f"Read-only folder checkup on: {root}")
    print(f"{checkup.summary_line(result)} Took {result.seconds:.2f} seconds. Nothing was moved.")
    titles = {checkup.SURE: "Sure (the app may tick these)", checkup.UNSURE: "Not sure (for Claude)", checkup.INFO: "Worth a look"}
    for level in (checkup.SURE, checkup.UNSURE, checkup.INFO):
        found = result.by_level(level)
        print(f"\n{titles[level]}: {len(found)}")
        for f in found:
            count = f.count_text()
            print(f"  - {f.title}" + (f" [{count}]" if count else ""))
            print(f"      {f.why}")
            for i, rel in enumerate(f.files[:8]):
                dest = f.dests[i] if i < len(f.dests) else ""
                print(f"      {rel}" + (f"  ->  {dest}" if dest else ""))
            if len(f.files) > 8:
                print(f"      ... and {len(f.files) - 8} more")
    request = checkup.claude_request(result)
    if request:
        print("\nWhat Ask Claude would send:\n" + request)
    return 0


def _print_status(paths: AppPaths, ipc_name: str = DEFAULT_IPC_NAME) -> int:
    cfg = load_config(paths)
    db = StateDB(paths.db_file)
    stats = db.stats()
    pong = send_ipc_command("ping", server_name=ipc_name, timeout_ms=400)
    print(f"Download Sorter v{__version__}")
    print(f"Daemon:        {'RUNNING' if pong else 'STOPPED'}")
    print(f"Mode:          {'PAUSED' if cfg.paused else 'ACTIVE'}")
    print(f"Watch Root:    {cfg.resolved_watch_folder(paths)} (top-level only)")
    print(f"Rules:         {len(cfg.rules)} ordered rule(s)")
    print(f"Active Moves:  {stats['active_moves']} (undone: {stats['undone_moves']})")
    print(f"Data Dir:      {paths.data_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="DownloadSorter-cli", description="Download Sorter command line")
    parser.add_argument("--version", "-v", action="store_true", help="Print version and exit")
    parser.add_argument("--status", action="store_true", help="Show configuration and DB status")
    parser.add_argument("--explain", metavar="FILENAME", help="Trace why a filename routes to its destination")
    parser.add_argument("--url", default="", help="Optional source URL/domain for --explain")
    parser.add_argument("--simulate", action="store_true", help="Read-only preview of top-level watched folder")
    parser.add_argument(
        "--checkup", action="store_true", help="Read-only folder checkup: list changes that would make Downloads easier to use"
    )
    parser.add_argument("--sort-now", "--sort", "--once", "-s", action="store_true", help="Sort top-level watched files once")
    parser.add_argument("--file-held", action="store_true", help="File held .3MF files into their destinations now")
    parser.add_argument("--undo", "-u", action="store_true", help="Undo the latest active batch")
    parser.add_argument("--home", action="store_true", help="Open single-process UI window + tray")
    parser.add_argument("--tray", "-t", action="store_true", help="Start single-process tray in background")
    parser.add_argument("--dialog", type=int, help="Target dialog HWND to dock Quick Switcher against")
    parser.add_argument("--native-host", action="store_true", help="Run Chrome Native Messaging host over stdio")
    parser.add_argument("--claude", action="store_true", help="Talk to the Claude app over stdio (Claude connection)")
    parser.add_argument(
        "--setup-chrome",
        action="store_true",
        help="Open the app and start the one-click Chrome extension setup",
    )
    parser.add_argument("--quit", action="store_true", help="Stop the running Download Sorter")
    parser.add_argument("--data-dir", type=Path, help="Override state directory")
    parser.add_argument("--watch-dir", type=Path, help="Override watched Downloads directory")
    parser.add_argument("folder", nargs="?", type=Path, help="Optional folder to sort once via Explorer context menu")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except Exception:
                pass
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    # Chrome launches the native host binary with 'chrome-extension://<id>/' on argv.
    if "--native-host" in raw_argv or any(
        str(tok).startswith(("chrome-extension://", "extension://")) for tok in raw_argv
    ):
        from download_sorter.chrome_bridge import run_native_host

        return run_native_host(AppPaths.default())
    # The Claude app starts this to talk to Download Sorter (see claude_connection.py).
    # Standard output carries the conversation, so nothing else may print to it.
    if "--claude" in raw_argv:
        from download_sorter.claude_connection import run_claude_server

        return run_claude_server(AppPaths.default())

    args = build_parser().parse_args(raw_argv)
    if args.version:
        print(f"Download Sorter {__version__}")
        return 0

    default = AppPaths.default()
    paths = AppPaths(
        data_dir=args.data_dir or default.data_dir,
        downloads_dir=args.watch_dir,
    )
    # The running app sorts its own Downloads with its own history. When another
    # folder or data folder is named, do the work here instead of handing it over,
    # or "--sort-now --watch-dir D:\\Scans" would tidy Downloads.
    use_running_app = args.watch_dir is None and args.data_dir is None

    if args.explain:
        return _print_explain(args.explain, args.url, paths)
    if args.simulate:
        return _print_simulate(paths)
    if args.checkup:
        return _print_checkup(paths)
    if args.status:
        return _print_status(paths)
    if args.dialog:
        from download_sorter.quick_switcher import get_recent_file
        from download_sorter.ui.quick_switcher_pill import QuickSwitcherPill

        recent = get_recent_file(data_dir=paths.data_dir)
        if not recent:
            return 1
        cfg = load_config(paths)
        pill = QuickSwitcherPill(
            args.dialog,
            recent,
            hotkey_select=cfg.quick_switcher_hotkey,
            hotkey_all=cfg.quick_switcher_hotkey_all,
            hotkey_copy=cfg.quick_switcher_hotkey_copy,
            data_dir=paths.data_dir,
        )
        pill.run()
        return 0
    if args.quit:
        resp = send_ipc_command("quit")
        print("Stopped." if resp else "Not running.")
        return 0
    if args.file_held:
        resp = _ask_running_app("file_held") if use_running_app else None
        if resp is not None:
            print(f"Filed {resp.get('moved', 0)} held .3MF file(s).")
            return 0
        res = SorterService(paths).file_held_3mf_now()
        print(f"Filed {len(res['moved'])} held .3MF file(s).")
        return 0
    if args.sort_now:
        resp = _ask_running_app("sort_now") if use_running_app else None
        if resp is not None:
            print(f"Moved {resp.get('moved', 0)} file(s).")
            return 0
        res = SorterService(paths).scan_top_level_now()
        print(f"Moved {len(res['moved'])} file(s).")
        return 0
    if args.undo:
        # Undo works from the history, so only another data folder needs doing here.
        resp = _ask_running_app("undo") if args.data_dir is None else None
        if resp is not None:
            if resp.get("error"):
                print(resp["error"])
                return 1
            print(f"Restored {resp.get('restored', 0)} file(s).")
            return 0
        res = SorterService(paths).undo_last_batch()
        if res.get("error"):
            print(res["error"])
            return 1
        print(f"Restored {res['restored']} file(s).")
        return 0
    if args.folder is not None:
        target = args.folder.resolve()
        if not target.is_dir():
            print(f"Not a directory: {args.folder}")
            return 1
        folder_paths = AppPaths(data_dir=paths.data_dir, downloads_dir=target)
        svc = SorterService(folder_paths)
        svc.config.paused = False
        res = svc.scan_top_level_now(settle_seconds=0.0)
        print(f"Sorted {target}: moved {len(res['moved'])} file(s).")
        return 0

    from download_sorter.ui.tray_app import run_app

    return run_app(
        paths,
        show_window=(not args.tray or bool(args.home) or bool(args.setup_chrome)),
        setup_chrome=bool(args.setup_chrome),
    )


if __name__ == "__main__":
    raise SystemExit(main())
