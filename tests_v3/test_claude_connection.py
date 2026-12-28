"""The Claude connection: the helper the Claude app talks to, and the approval card in the app.

Claude may look freely, but every move or folder change waits for the person's
approval in Download Sorter, nothing is ever deleted or replaced, and the whole
thing does nothing until it is turned on.
"""

from __future__ import annotations

import copy
import io
import json
from pathlib import Path
from typing import Any

import pytest

from download_sorter import claude_connection as cc
from download_sorter import claude_setup
from download_sorter import folder_designer as fd
from download_sorter.activity import describe_batch
from download_sorter.claude_requests import RequestError, build_folder_request, build_move_request, clean_rel
from download_sorter.config import Config, load_config, save_config
from download_sorter.ipc import DeferredReply
from download_sorter.paths import AppPaths


def _enable(paths: AppPaths, on: bool = True) -> Config:
    cfg = load_config(paths)
    cfg.claude_connection_enabled = on
    save_config(cfg, paths)
    return cfg


def _rpc(backend: cc.Backend, method: str, params: dict | None = None, msg_id: int = 1) -> dict:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    out = cc.handle_message(backend, msg)
    assert out is not None
    return out


def _offline(paths: AppPaths) -> cc.Backend:
    return cc.Backend(paths, sender=lambda _c, _p, _t: None, sleep=lambda _s: None, wait_seconds=0)


# ---------------------------------------------------------------------------
# Off by default, and the protocol itself
# ---------------------------------------------------------------------------
def test_connection_is_off_by_default_and_kept_in_settings(app_paths: AppPaths) -> None:
    assert Config().claude_connection_enabled is False
    cfg = load_config(app_paths)
    assert cfg.claude_connection_enabled is False
    cfg.claude_connection_enabled = True
    save_config(cfg, app_paths)
    assert load_config(app_paths).claude_connection_enabled is True


def test_every_tool_refuses_while_turned_off(app_paths: AppPaths) -> None:
    _enable(app_paths, False)
    backend = _offline(app_paths)
    for tool in cc.public_tools():
        res = cc.call_tool(backend, tool["name"], {})
        assert res["isError"] is True
        assert "turned off" in res["content"][0]["text"]


def test_initialize_list_and_unknown_methods(app_paths: AppPaths) -> None:
    backend = _offline(app_paths)
    init = _rpc(backend, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"]["tools"] == {"listChanged": False}
    assert init["result"]["serverInfo"]["name"] == "download-sorter"
    # An unknown version gets the newest one this helper speaks.
    assert _rpc(backend, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == cc.PROTOCOL_VERSIONS[0]
    # Notifications get no answer.
    assert cc.handle_message(backend, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = _rpc(backend, "tools/list")["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"get_folders", "get_file_types", "list_files", "propose_moves", "propose_folder_changes", "undo_claude_change"} <= names
    assert all(not any(k.startswith("_") for k in t) for t in tools)
    assert not any("delete" in n or "remove" in n for n in names), "Claude must have no way to delete"
    assert _rpc(backend, "nope/nothing")["error"]["code"] == -32601
    assert _rpc(backend, "ping")["result"] == {}


def test_serve_reads_one_message_per_line(app_paths: AppPaths) -> None:
    backend = _offline(app_paths)
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "not json",
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
    ]
    stdin = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    stdout = io.BytesIO()
    assert cc.serve(backend, stdin, stdout) == 0
    replies = [json.loads(x) for x in stdout.getvalue().decode("utf-8").splitlines()]
    assert [r.get("id") for r in replies] == [1, None, 2]
    assert replies[1]["error"]["code"] == -32700


# ---------------------------------------------------------------------------
# Looking
# ---------------------------------------------------------------------------
def test_reading_tools_show_folders_types_and_files(app_paths: AppPaths) -> None:
    _enable(app_paths)
    backend = _offline(app_paths)
    (app_paths.downloads_dir / "report.pdf").write_bytes(b"%PDF-1.4 hello")
    folders = cc.call_tool(backend, "get_folders", {})["structuredContent"]["folders"]
    assert any(f["path"] == "Documents" and ".pdf" not in f["types"] or f["path"].startswith("Documents") for f in folders)
    types = cc.call_tool(backend, "get_file_types", {})["structuredContent"]
    assert any(".pdf" in exts for exts in types["types_by_folder"].values())
    files = cc.call_tool(backend, "list_files", {})["structuredContent"]["files"]
    assert files[0]["file"] == "report.pdf"
    assert files[0]["rules_say"].startswith("belongs in Documents")
    explained = cc.call_tool(backend, "explain_file", {"file": "report.pdf"})["structuredContent"]
    assert explained["real_file_found"] is True
    assert explained["goes_to"].startswith("Documents")
    overview = cc.call_tool(backend, "get_overview", {})["structuredContent"]
    assert overview["app_running"] is False
    assert overview["files_waiting_at_top_of_downloads"] == 1


def test_types_with_no_folder_are_listed(app_paths: AppPaths) -> None:
    cfg = _enable(app_paths)
    cfg.rules = [r for r in cfg.rules if ".f3z" not in r.extensions]
    cfg.category_map.pop(".f3z", None)
    arch = fd.working_architecture(cfg)
    for node in arch.nodes:
        node.extensions = [e for e in node.extensions if e != ".f3z"]
    cfg = fd.apply_layout(cfg, arch)
    cfg.category_map.pop(".f3z", None)
    cfg.claude_connection_enabled = True
    save_config(cfg, app_paths)
    types = cc.call_tool(_offline(app_paths), "get_file_types", {})["structuredContent"]
    assert ".f3z" in types["types_with_no_folder"]


def test_reading_tools_never_leave_downloads(app_paths: AppPaths) -> None:
    _enable(app_paths)
    res = cc.call_tool(_offline(app_paths), "list_files", {"folder": "..\\.."})
    assert res["isError"] is True
    for bad in ("..\\secret.txt", "C:\\Windows", "\\\\server\\share"):
        with pytest.raises(RequestError):
            clean_rel(bad)
    assert clean_rel("Documents/Receipts") == "Documents\\Receipts"


def test_asking_needs_the_app_running(app_paths: AppPaths) -> None:
    _enable(app_paths)
    res = cc.call_tool(_offline(app_paths), "propose_moves", {"moves": [{"file": "a.pdf", "to": "Documents"}]})
    assert res["isError"] is True
    assert "isn't running" in res["content"][0]["text"]


# ---------------------------------------------------------------------------
# Checking requests (no Qt)
# ---------------------------------------------------------------------------
def test_move_requests_are_checked(app_paths: AppPaths, service_instance) -> None:
    svc = service_instance
    (app_paths.downloads_dir / "scan.pdf").write_bytes(b"%PDF scan")
    with pytest.raises(RequestError, match="no folder called"):
        build_move_request(svc, "r1", {"moves": [{"file": "scan.pdf", "to": "Nowhere\\Made Up"}]})
    with pytest.raises(RequestError, match="at most"):
        build_move_request(svc, "r1", {"moves": [{"file": f"{i}.pdf", "to": "Documents"} for i in range(201)]})
    with pytest.raises(RequestError, match="Nothing in this request can move"):
        build_move_request(svc, "r1", {"moves": [{"file": "missing.pdf", "to": "Documents"}]})
    with pytest.raises(RequestError, match="leaves"):
        build_move_request(svc, "r1", {"moves": [{"file": "..\\outside.pdf", "to": "Documents"}]})
    req = build_move_request(svc, "r1", {"moves": [{"file": "scan.pdf", "to": "Documents", "why": "a scanned form"}]})
    assert req.plan is not None
    assert [m.filename for m in req.plan.moves + req.plan.held] == ["scan.pdf"]
    assert any("scan.pdf" in (line.title + line.detail) for line in req.lines)


def test_folder_requests_join_into_one_edit(app_paths: AppPaths, service_instance) -> None:
    cfg = service_instance.config
    req = build_folder_request(
        cfg,
        "r2",
        {
            "changes": [
                {"action": "add_folder", "name": "Receipts", "parent": "Documents", "words": ["receipt", "invoice"]},
                {"action": "set_folder", "path": "Documents\\Receipts", "add_sites": ["paypal.com"]},
                {"action": "add_project", "name": "Desk Lamp", "words": ["lamp"]},
            ]
        },
    )
    assert req.change is not None
    new = req.change.config
    cues = fd.folder_cues(new, "Documents\\Receipts")
    assert cues.keywords == ["receipt", "invoice"] and cues.domains == ["paypal.com"]
    assert any(p.name == "Desk Lamp" for p in new.projects)
    assert len(req.lines) == 3
    # Nothing was saved yet.
    assert fd.find_node(fd.working_architecture(cfg), "Documents\\Receipts") is None
    with pytest.raises(RequestError, match="Change 1"):
        build_folder_request(cfg, "r3", {"changes": [{"action": "set_folder", "path": "Nope"}]})
    with pytest.raises(RequestError, match="Unknown change"):
        build_folder_request(cfg, "r3", {"changes": [{"action": "delete_folder", "path": "Documents"}]})


def test_layout_changes_run_in_order_and_never_delete(app_paths: AppPaths, service_instance) -> None:
    cfg = service_instance.config
    base = build_folder_request(
        cfg, "r4", {"changes": [{"action": "add_folder", "name": "Lamp", "parent": "Documents", "words": ["lamp"]}]}
    ).change.config
    req = build_folder_request(
        base,
        "r5",
        {
            "changes": [
                {"action": "remove_folder", "path": "Documents\\Lamp", "why": "only one file"},
                {"action": "rename_folder", "path": "Documents", "new_name": "Papers"},
            ]
        },
    )
    change = req.change
    assert change is not None
    arch = fd.working_architecture(change.config)
    assert fd.find_node(arch, "Papers") is not None and fd.find_node(arch, "Documents") is None
    assert change.disk_moves == [("Documents", "Papers")]
    # The removal follows the rename, and its files go up a level: nothing is deleted.
    assert change.disk_removals == [("Papers\\Lamp", "Papers")]
    assert "Nothing is deleted" in req.lines[0].detail
    assert req.lines[1].title.startswith("Rename folder")

    moved = build_folder_request(base, "r6", {"changes": [{"action": "move_folder", "path": "Documents\\Lamp", "into": ""}]})
    assert moved.change.disk_moves == [("Documents\\Lamp", "Lamp")]
    tops = [n.name for n in fd.working_architecture(base).nodes_in_tier(1) if n.name not in ("Documents", "Projects")]
    merged = build_folder_request(
        base, "r7", {"changes": [{"action": "merge_folder", "path": "Documents\\Lamp", "into": tops[0]}]}
    )
    assert merged.change.disk_moves == [("Documents\\Lamp", tops[0])]
    with pytest.raises(RequestError, match="inside the other"):
        build_folder_request(base, "r7b", {"changes": [{"action": "merge_folder", "path": "Documents\\Lamp", "into": "Documents"}]})
    with pytest.raises(RequestError, match="no folder called"):
        build_folder_request(base, "r8", {"changes": [{"action": "merge_folder", "path": "Documents\\Lamp", "into": "Nope"}]})


def test_project_moves_go_alone(app_paths: AppPaths, service_instance) -> None:
    cfg = build_folder_request(
        service_instance.config,
        "p1",
        {"changes": [{"action": "add_folder", "name": "Lamp", "parent": "Documents", "words": ["desklamp"]}]},
    ).change.config
    req = build_folder_request(cfg, "p2", {"changes": [{"action": "make_project", "path": "Documents\\Lamp"}]})
    assert req.change.project_move == ("Documents\\Lamp", "Projects\\Lamp")
    with pytest.raises(RequestError, match="request of its own"):
        build_folder_request(
            cfg,
            "p3",
            {
                "changes": [
                    {"action": "make_project", "path": "Documents\\Lamp"},
                    {"action": "add_folder", "name": "Other Lamp", "words": ["lamp2"]},
                ]
            },
        )
    proj = req.change.config
    done = build_folder_request(proj, "p4", {"changes": [{"action": "project_done", "path": "Projects\\Lamp"}]})
    assert done.change.project_move == ("Projects\\Lamp", "Projects\\Done\\Lamp")
    words = build_folder_request(
        proj, "p5", {"changes": [{"action": "set_project", "path": "Projects\\Lamp", "add_words": ["lampshade"]}]}
    )
    lamp = next(p for p in words.change.config.projects if p.name == "Lamp")
    assert "lampshade" in [w.lower() for w in lamp.keywords]


# ---------------------------------------------------------------------------
# The whole trip: helper -> running app -> approval card -> undo
# ---------------------------------------------------------------------------
class _Trip:
    """A helper wired straight to a real window's message handler, with the person's hand."""

    def __init__(self, app_paths: AppPaths, v3_qapp, answer: str = "approve") -> None:
        from download_sorter.service import SorterService
        from download_sorter.ui.main_window import MainWindow
        from download_sorter.ui.tray_app import build_ipc_handler

        self.qapp = v3_qapp
        self.svc = SorterService(app_paths)
        self.win = MainWindow(self.svc)
        self.handler = build_ipc_handler(self.svc, self.win, parent=self.win, on_show_window=lambda: None, on_quit=lambda: None)
        self.answer = answer
        self.backend = cc.Backend(app_paths, sender=self.send, sleep=self.press, wait_seconds=5)

    def send(self, cmd: str, payload: dict[str, Any], _timeout: int) -> dict[str, Any] | None:
        if cmd in ("claude_submit", "claude_status", "claude_undo", "claude_read", "ping"):
            # The app reloads settings when they change; the test changed them on disk.
            if cmd == "claude_submit":
                self.svc.reload_config()
            resp = self.handler({"cmd": cmd, **payload})
            if isinstance(resp, DeferredReply):
                self.qapp.processEvents()
                return resp._response
            return resp
        return None

    def press(self, _seconds: float) -> None:
        bridge = self.win.claude_bridge
        for entry in bridge.entries.values():
            if entry.dialog is not None and entry.status == "waiting":
                dlg = entry.dialog
                if self.answer == "approve":
                    dlg.approve_btn.click()
                else:
                    dlg.decline_btn.click()
        self.qapp.processEvents()

    def close(self) -> None:
        self.win.close()
        self.win.deleteLater()


@pytest.fixture
def ready_file(app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> Path:
    from download_sorter.service import SorterService

    monkeypatch.setattr(SorterService, "hold_reason", lambda self, path, cfg=None, now=None: "")
    _enable(app_paths)
    src = app_paths.downloads_dir / "lamp_wiring.pdf"
    src.write_bytes(b"%PDF wiring diagram")
    return src


def test_approved_moves_run_show_by_claude_and_undo(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        (app_paths.downloads_dir / "Documents").mkdir(exist_ok=True)
        res = cc.call_tool(
            trip.backend,
            "propose_moves",
            {"moves": [{"file": "lamp_wiring.pdf", "to": "Documents", "why": "a wiring diagram"}], "note": "tidy up"},
        )
        assert res["isError"] is False, res
        out = res["structuredContent"]
        assert out["status"] == "done" and out["moved"] == 1
        moved_to = app_paths.downloads_dir / "Documents" / "lamp_wiring.pdf"
        assert moved_to.is_file() and not ready_file.exists()
        entry = trip.win.claude_bridge.entries[out["request_id"]]
        assert entry.batch_id.startswith("claude-")
        change = describe_batch(entry.batch_id, trip.svc.db.get_batch_moves(entry.batch_id), app_paths.downloads_dir)
        assert "by Claude" in change.subtitle
        undo = cc.call_tool(trip.backend, "undo_claude_change", {"request_id": out["request_id"]})
        assert undo["isError"] is False, undo
        assert ready_file.is_file() and not moved_to.exists()
    finally:
        trip.close()


def test_declined_moves_change_nothing(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "decline")
    try:
        res = cc.call_tool(trip.backend, "propose_moves", {"moves": [{"file": "lamp_wiring.pdf", "to": "Documents"}]})
        assert res["structuredContent"]["status"] == "declined"
        assert ready_file.is_file()
        assert trip.svc.db.recent_batch_moves(5) == []
    finally:
        trip.close()


def test_moves_never_replace_a_file(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        docs = app_paths.downloads_dir / "Documents"
        docs.mkdir(exist_ok=True)
        (docs / "lamp_wiring.pdf").write_bytes(b"%PDF a different file already here")
        res = cc.call_tool(trip.backend, "propose_moves", {"moves": [{"file": "lamp_wiring.pdf", "to": "Documents"}]})
        assert res["structuredContent"]["status"] == "done"
        assert (docs / "lamp_wiring.pdf").read_bytes() == b"%PDF a different file already here"
        assert len([p for p in docs.iterdir() if p.is_file()]) == 2
    finally:
        trip.close()


def test_folder_changes_wait_for_approval_and_undo(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        before = copy.deepcopy(trip.svc.config)
        res = cc.call_tool(
            trip.backend,
            "propose_folder_changes",
            {"changes": [{"action": "add_folder", "name": "Lamp Docs", "parent": "Documents", "words": ["lamp"]}]},
        )
        assert res["isError"] is False, res
        out = res["structuredContent"]
        assert out["status"] == "done"
        assert fd.find_node(fd.working_architecture(trip.svc.config), "Documents\\Lamp Docs") is not None
        for _ in range(5):  # the follow-up "move these files?" preview runs after the edit
            trip.qapp.processEvents()
        undo = cc.call_tool(trip.backend, "undo_claude_change", {"request_id": out["request_id"]})
        assert undo["isError"] is False, undo
        for _ in range(5):
            trip.qapp.processEvents()
        assert fd.find_node(fd.working_architecture(trip.svc.config), "Documents\\Lamp Docs") is None
        assert trip.svc.config.rules == before.rules
    finally:
        trip.close()


def _settle(trip: "_Trip", until: Any = None, seconds: float = 8.0) -> None:
    """Let the window finish its disk work (it retries on a timer while another action runs)."""
    from PySide6.QtTest import QTest

    waited = 0.0
    while waited < seconds:
        trip.qapp.processEvents()
        if until is None and not getattr(trip.win, "_action_running", False):
            if waited >= 0.2:
                return
        elif until is not None and until():
            return
        QTest.qWait(50)
        waited += 0.05


def test_removing_a_folder_keeps_its_files_and_undoes(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        cc.call_tool(
            trip.backend,
            "propose_folder_changes",
            {"changes": [{"action": "add_folder", "name": "Lamp Notes", "words": ["lampnotes"]}]},
        )
        _settle(trip)
        inside = app_paths.downloads_dir / "Lamp Notes"
        inside.mkdir(parents=True, exist_ok=True)
        kept = inside / "lampnotes.txt"
        kept.write_text("notes", encoding="utf-8")
        res = cc.call_tool(
            trip.backend,
            "propose_folder_changes",
            {"changes": [{"action": "remove_folder", "path": "Lamp Notes"}]},
        )
        assert res["isError"] is False, res
        out = res["structuredContent"]
        assert out["status"] == "done" and "nothing is deleted" in out["files"]
        up = app_paths.downloads_dir / "lampnotes.txt"
        _settle(trip, up.is_file)
        assert fd.find_node(fd.working_architecture(trip.svc.config), "Lamp Notes") is None
        assert up.is_file() and not kept.exists()
        undo = cc.call_tool(trip.backend, "undo_claude_change", {"request_id": out["request_id"]})
        assert undo["isError"] is False, undo
        _settle(trip, kept.is_file)
        assert kept.is_file()
        assert fd.find_node(fd.working_architecture(trip.svc.config), "Lamp Notes") is not None
    finally:
        trip.close()


def test_renaming_a_folder_moves_it_on_disk(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        docs = app_paths.downloads_dir / "Documents"
        docs.mkdir(exist_ok=True)
        (docs / "old.txt").write_text("x", encoding="utf-8")
        res = cc.call_tool(
            trip.backend,
            "propose_folder_changes",
            {"changes": [{"action": "rename_folder", "path": "Documents", "new_name": "Papers"}]},
        )
        assert res["structuredContent"]["status"] == "done", res
        _settle(trip, (app_paths.downloads_dir / "Papers" / "old.txt").is_file)
        assert (app_paths.downloads_dir / "Papers" / "old.txt").is_file()
        assert fd.find_node(fd.working_architecture(trip.svc.config), "Papers") is not None
    finally:
        trip.close()


def test_sort_waiting_asks_once_for_everything_the_rules_send(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        moves, _left = cc.waiting_moves(trip.backend)
        assert [m["file"] for m in moves] == ["lamp_wiring.pdf"]
        target = moves[0]["to"]
        res = cc.call_tool(trip.backend, "propose_sort_waiting", {})
        assert res["isError"] is False, res
        out = res["structuredContent"]
        assert out["status"] == "done" and out["moved"] == 1 and out["asked_to_move"] == 1
        assert (app_paths.downloads_dir.joinpath(*target.split("\\")) / "lamp_wiring.pdf").is_file()
        again = cc.call_tool(trip.backend, "propose_sort_waiting", {})
        assert again["structuredContent"]["status"] == "nothing_to_do"
    finally:
        trip.close()


def test_sort_waiting_declined_moves_nothing(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "decline")
    try:
        res = cc.call_tool(trip.backend, "propose_sort_waiting", {})
        assert res["structuredContent"]["status"] == "declined"
        assert ready_file.is_file()
    finally:
        trip.close()


def test_turning_off_in_the_app_refuses_requests(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        trip.svc.config.claude_connection_enabled = False
        resp = trip.handler({"cmd": "claude_submit", "kind": "moves", "moves": [{"file": "lamp_wiring.pdf", "to": "Documents"}]})
        assert resp["ok"] is False and "turned off" in resp["error"]
    finally:
        trip.close()


def test_the_helper_asks_the_app_and_never_reads_an_old_copy(app_paths: AppPaths, v3_qapp, ready_file: Path, tmp_path: Path) -> None:
    """Started by a packaged Claude app, Windows can show the helper a private, old settings folder."""
    old_copy = AppPaths(data_dir=tmp_path / "private copy")
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        helper = cc.Backend(old_copy, sender=trip.send, sleep=trip.press, wait_seconds=5, through_app=True)
        seen = cc.call_tool(helper, "get_overview", {})
        assert seen["isError"] is False, seen
        assert seen["structuredContent"]["downloads_folder"] == str(app_paths.downloads_dir.resolve())
        listed = cc.call_tool(helper, "list_files", {})["structuredContent"]
        assert [f["file"] for f in listed["files"]] == ["lamp_wiring.pdf"]
        assert cc.call_tool(helper, "get_recent_activity", {})["isError"] is False
        done = cc.call_tool(helper, "propose_sort_waiting", {})["structuredContent"]
        assert done["status"] == "done" and done["moved"] == 1

        trip.svc.config.claude_connection_enabled = False
        for tool in cc.public_tools():
            res = cc.call_tool(helper, tool["name"], {})
            assert res["isError"] is True and "turned off" in res["content"][0]["text"], tool["name"]
        assert not old_copy.data_dir.exists(), "the helper must not write a settings folder of its own"
    finally:
        trip.close()


def test_the_helper_says_to_open_the_app_instead_of_guessing(tmp_path: Path) -> None:
    nowhere = AppPaths(data_dir=tmp_path / "private copy")
    helper = cc.Backend(nowhere, sender=lambda _c, _p, _t: None, sleep=lambda _s: None, wait_seconds=0, through_app=True)
    for tool in cc.public_tools():
        res = cc.call_tool(helper, tool["name"], {})
        assert res["isError"] is True and "open Download Sorter" in res["content"][0]["text"], tool["name"]
    assert not nowhere.data_dir.exists()


# ---------------------------------------------------------------------------
# Adding to the Claude app
# ---------------------------------------------------------------------------
def test_add_to_claude_keeps_other_entries_and_backs_up(tmp_path: Path) -> None:
    appdata = tmp_path / "Roaming"
    cfg_file = appdata / "Claude" / "claude_desktop_config.json"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "theme": "dark"}), encoding="utf-8")
    env = {"APPDATA": str(appdata), "LOCALAPPDATA": str(tmp_path / "Local")}
    assert claude_setup.is_added(env) is False
    out = claude_setup.add_to_claude(tmp_path, env)
    assert out.ok and out.written == [cfg_file]
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert data["theme"] == "dark" and "other" in data["mcpServers"]
    entry = data["mcpServers"][claude_setup.ENTRY_NAME]
    assert entry["args"][-1] == "--claude"
    assert cfg_file.with_name(cfg_file.name + ".before-download-sorter.bak").is_file()
    assert claude_setup.is_added(env) is True
    claude_setup.remove_from_claude(env)
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert claude_setup.ENTRY_NAME not in data["mcpServers"] and "other" in data["mcpServers"]


def test_add_to_claude_leaves_a_broken_file_alone(tmp_path: Path) -> None:
    appdata = tmp_path / "Roaming"
    cfg_file = appdata / "Claude" / "claude_desktop_config.json"
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text("{ not json", encoding="utf-8")
    out = claude_setup.add_to_claude(tmp_path, {"APPDATA": str(appdata)})
    assert out.ok is False
    assert cfg_file.read_text(encoding="utf-8") == "{ not json"


def test_add_to_claude_finds_the_store_copy(tmp_path: Path) -> None:
    store = tmp_path / "Local" / "Packages" / "Claude_abc123" / "LocalCache" / "Roaming" / "Claude"
    store.mkdir(parents=True)
    env = {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}
    assert claude_setup.config_files(env) == [store / "claude_desktop_config.json"]
    assert claude_setup.add_to_claude(tmp_path, env).ok
    assert claude_setup.is_added(env)
    assert "claude mcp add download-sorter" in claude_setup.claude_code_command(tmp_path)


def test_moving_a_folder_of_ones_own_runs_after_approval_and_undoes(app_paths: AppPaths, v3_qapp, ready_file: Path) -> None:
    root = app_paths.downloads_dir
    mine = root / "3D Models" / "Cast in Steel"
    mine.mkdir(parents=True)
    (mine / "axe.stl").write_bytes(b"solid axe")
    (root / "3D Models" / "My Prints").mkdir(parents=True)
    trip = _Trip(app_paths, v3_qapp, "approve")
    try:
        before = copy.deepcopy(trip.svc.config)
        res = cc.call_tool(
            trip.backend,
            "propose_folder_changes",
            {"changes": [{"action": "move_my_folder", "path": "3D Models\\Cast in Steel", "into": "3D Models\\My Prints"}]},
        )
        assert res["isError"] is False, res
        out = res["structuredContent"]
        moved = root / "3D Models" / "My Prints" / "Cast in Steel" / "axe.stl"
        _settle(trip, moved.is_file)
        assert moved.is_file() and not (mine / "axe.stl").exists()
        assert trip.svc.config.rules == before.rules
        undo = cc.call_tool(trip.backend, "undo_claude_change", {"request_id": out["request_id"]})
        assert undo["isError"] is False, undo
        _settle(trip, (mine / "axe.stl").is_file)
        assert (mine / "axe.stl").is_file()
    finally:
        trip.close()


def test_long_messages_cross_whole_in_both_directions(v3_qapp, tmp_path: Path) -> None:
    """A big folder list arrives in pieces; cut short, the helper used to say the app wasn't open."""
    import os
    import subprocess
    import sys
    import time

    from download_sorter.ipc import IPCServer

    name = f"ds-test-long-{os.getpid()}"
    got: list[int] = []

    def handler(req: dict[str, Any]) -> dict[str, Any]:
        got.append(len(req.get("blob", "")))
        return {"ok": True, "blob": "é" * 1_500_000}

    server = IPCServer(handler, server_name=name)
    assert server.start()
    code = (
        "import sys; from PySide6.QtCore import QCoreApplication; app = QCoreApplication([]);"
        "from download_sorter.ipc import send_ipc_command;"
        f"r = send_ipc_command('x', {{'blob': 'y' * 700000}}, server_name={name!r}, timeout_ms=5000, reply_timeout_ms=20000);"
        "print(len(r['blob']) if r else 'none')"
    )
    src = str(Path(cc.__file__).resolve().parents[1])
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": src})
    try:
        deadline = time.monotonic() + 40
        while proc.poll() is None and time.monotonic() < deadline:
            v3_qapp.processEvents()
            time.sleep(0.01)
        assert proc.poll() is not None, "the helper never got its answer"
        assert proc.stdout is not None and proc.stdout.read().strip() == "1500000"
        assert got == [700000]
    finally:
        if proc.poll() is None:
            proc.kill()
        server.stop()


def test_the_helper_tells_slow_and_older_apart_from_closed(tmp_path: Path) -> None:
    paths = AppPaths(data_dir=tmp_path / "private copy")

    def older(cmd: str, _p: dict[str, Any], _t: int) -> dict[str, Any] | None:
        return {"ok": True} if cmd == "ping" else {"ok": False, "error": f"Unknown command '{cmd}'"}

    def slow(cmd: str, _p: dict[str, Any], _t: int) -> dict[str, Any] | None:
        return {"ok": True} if cmd == "ping" else None

    for sender, words in ((older, "another version"), (slow, "didn't answer in time")):
        helper = cc.Backend(paths, sender=sender, sleep=lambda _s: None, wait_seconds=0, through_app=True)
        res = cc.call_tool(helper, "get_folders", {})
        assert res["isError"] is True and words in res["content"][0]["text"]
