"""Renames keep their extension, photos and songs in an MP4-style box are not
videos, the command line works on the folder it is given, and common file types
that used to land in Other have a home."""

from __future__ import annotations

from pathlib import Path

import pytest

from download_sorter.config import Config, Rule
from download_sorter.dest import apply_rename_template
from download_sorter.paths import AppPaths
from download_sorter.router import FileCandidate, evaluate, sniff_magic_extension


def _dest(decision) -> str:  # noqa: ANN001
    return str(decision.relative_dest).replace("\\", "/")


# ---------------------------------------------------------------------------
# Rename templates
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("template", "filename", "expected"),
    [
        # A dot in the name used to stop the extension being put back.
        ("{year}_{stem}", "Invoice No.123.pdf", "2026_Invoice No.123.pdf"),
        ("{stem}", "archive.tar.gz", "archive.tar.gz"),
        ("{stem}_v1.2", "drawing.pdf", "drawing_v1.2.pdf"),
        ("v2.{stem}", "drawing.pdf", "v2.drawing.pdf"),
        # A template that writes its own extension keeps it.
        ("{stem}.{ext}", "scan.PDF", "scan.pdf"),
        ("{stem}.txt", "notes.md", "notes.txt"),
        # Nothing changes for the plain cases.
        ("{year}_{stem}", "scan.pdf", "2026_scan.pdf"),
        ("{stem}_{ext}", "scan.pdf", "scan_pdf.pdf"),
        ("{stem}", "README", "README"),
    ],
)
def test_rename_keeps_the_files_extension(template: str, filename: str, expected: str) -> None:
    from datetime import datetime

    assert apply_rename_template(template, filename, when=datetime(2026, 5, 1)) == expected


def test_rename_with_an_empty_pattern_part_leaves_no_braces_or_dangling_dash() -> None:
    assert apply_rename_template("{acct}-{stem}", "statement.pdf", regex_groups={"acct": ""}) == "statement.pdf"
    assert apply_rename_template("{acct}-{stem}", "statement.pdf", regex_groups={"acct": "4821"}) == "4821-statement.pdf"


def test_rule_matched_by_word_without_its_pattern_leaves_no_literal_placeholder() -> None:
    """In "any" mode a rule can match by word while its pattern finds nothing.

    The folder and new name then kept a literal "{client}" and "{acct}".
    """
    cfg = Config(
        rules=[
            Rule(
                id="bank",
                name="Bank",
                destination="Finance/{client}",
                keywords=["chase"],
                regex_pattern=r"(?P<acct>\d{4})_(?P<client>[A-Za-z]+)",
                rename_template="{acct}-{stem}",
            )
        ]
    )
    no_digits = evaluate(FileCandidate("chase statement.pdf"), cfg)
    assert no_digits.matched_rule == "Bank"
    assert _dest(no_digits) == "Finance/chase statement.pdf"
    assert "{" not in _dest(no_digits)

    with_digits = evaluate(FileCandidate("chase 4821_Acme.pdf"), cfg)
    assert _dest(with_digits) == "Finance/Acme/4821-chase 4821_Acme.pdf"


# ---------------------------------------------------------------------------
# Content sniffing for files without a useful extension
# ---------------------------------------------------------------------------
def _ftyp(brand: bytes) -> bytes:
    return b"\x00\x00\x00\x18ftyp" + brand + b"\x00\x00\x00\x00" + brand + b"mif1" + b"\x00" * 32


@pytest.mark.parametrize(
    ("brand", "expected_ext", "expected_top"),
    [
        (b"heic", ".heic", "Images"),
        (b"mif1", ".heic", "Images"),
        (b"avif", ".avif", "Images"),
        (b"M4A ", ".m4a", "Audio"),
        (b"qt  ", ".mov", "Videos"),
        (b"isom", ".mp4", "Videos"),
        (b"mp42", ".mp4", "Videos"),
    ],
)
def test_mp4_style_box_is_sorted_by_what_it_holds(
    app_paths: AppPaths, brand: bytes, expected_ext: str, expected_top: str
) -> None:
    dl = app_paths.downloads_dir
    assert dl is not None
    path = dl / "IMG_4821.bin"
    path.write_bytes(_ftyp(brand))
    assert sniff_magic_extension(path) == expected_ext
    decision = evaluate(FileCandidate(filename=path.name, path=path), Config())
    assert _dest(decision).split("/")[0] == expected_top


# ---------------------------------------------------------------------------
# File types that used to land in Other
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("filename", "expected_folder"),
    [
        ("bracket.scad", "3D Models/OpenSCAD"),
        ("housing.FCStd", "3D Models/FreeCAD"),
        ("IMG_0042.HEIF", "Images/HEIC"),
        ("poster.psd", "Images/PSD"),
        ("DSC_0042.NEF", "Images/RAW"),
        ("IMG_0042.dng", "Images/RAW"),
        ("IMG_0042.CR3", "Images/RAW"),
        ("lecture.mpeg", "Videos"),
        ("voice note.opus", "Audio"),
        ("audiobook.m4b", "Audio"),
    ],
)
def test_common_types_have_a_folder(filename: str, expected_folder: str) -> None:
    decision = evaluate(FileCandidate(filename), Config())
    assert decision.match_type == "extension"
    assert _dest(decision) == f"{expected_folder}/{filename}"


@pytest.mark.shipped_defaults
def test_new_types_survive_a_folder_edit() -> None:
    from download_sorter.folder_designer import add_folder

    before = Config.new_install()
    after = add_folder(before, "Receipts").config
    for name in ("a.scad", "a.fcstd", "a.heif", "a.psd", "a.nef", "a.opus", "a.mpg"):
        assert _dest(evaluate(FileCandidate(name), after)) == _dest(evaluate(FileCandidate(name), before))


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------
def test_cli_sort_now_with_another_folder_sorts_that_folder_not_the_running_apps(
    app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:  # noqa: ANN001
    from download_sorter import cli

    sent: list[str] = []

    def fake_send(cmd: str, payload=None, **kwargs):  # noqa: ANN001, ANN003, ANN202
        sent.append(cmd)
        return {"ok": True, "moved": 99, "restored": 99}

    monkeypatch.setattr(cli, "send_ipc_command", fake_send)
    dl = app_paths.downloads_dir
    assert dl is not None
    from download_sorter.config import load_config, save_config

    cfg = load_config(app_paths)
    cfg.settle_seconds = 0.0  # the file below has just been written
    save_config(cfg, app_paths)
    (dl / "notes.txt").write_text("hello", encoding="utf-8")

    args = ["--data-dir", str(app_paths.data_dir), "--watch-dir", str(dl)]
    assert cli.main([*args, "--sort-now"]) == 0
    assert cli.main([*args, "--file-held"]) == 0
    assert cli.main([*args, "--undo"]) == 0
    assert sent == [], "work for another folder was handed to the running app"
    out = capsys.readouterr().out
    assert "Moved 1 file(s)." in out
    assert "Restored 1 file(s)." in out
    assert (dl / "notes.txt").is_file()  # the undo put it back


def test_cli_undo_with_only_another_watch_folder_still_uses_the_running_app(
    app_paths: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    from download_sorter import cli

    sent: list[str] = []
    monkeypatch.setattr(cli, "send_ipc_command", lambda cmd, payload=None, **kw: sent.append(cmd) or {"restored": 0})
    assert cli.main(["--watch-dir", str(app_paths.downloads_dir), "--undo"]) == 0
    assert sent == ["undo"]


def test_cli_explain_reads_a_real_file(app_paths: AppPaths, tmp_path: Path, capsys) -> None:  # noqa: ANN001
    from download_sorter import cli

    mystery = tmp_path / "mystery.bin"
    mystery.write_bytes(b"%PDF-1.7\n1 0 obj\n")
    assert cli.main(["--data-dir", str(app_paths.data_dir), "--watch-dir", str(app_paths.downloads_dir), "--explain", str(mystery)]) == 0
    out = capsys.readouterr().out
    assert "Action:   MOVE" in out
    assert "Documents" in out

    # A bare name still works the way it always did.
    assert cli.main(["--data-dir", str(app_paths.data_dir), "--watch-dir", str(app_paths.downloads_dir), "--explain", "mystery.bin"]) == 0
    assert "Documents" not in capsys.readouterr().out.split("Why:")[0]


def test_cli_explain_shows_the_new_name(app_paths: AppPaths, capsys) -> None:  # noqa: ANN001
    from download_sorter import cli
    from download_sorter.config import load_config, save_config

    cfg = load_config(app_paths)
    cfg.rules.insert(
        0,
        Rule(id="r", name="Dated scans", destination="Scans", keywords=["scan"], rename_template="{year}_{stem}"),
    )
    save_config(cfg, app_paths)
    assert cli.main(["--data-dir", str(app_paths.data_dir), "--watch-dir", str(app_paths.downloads_dir), "--explain", "scan.pdf"]) == 0
    out = capsys.readouterr().out
    assert "New name: " in out and "_scan.pdf" in out
