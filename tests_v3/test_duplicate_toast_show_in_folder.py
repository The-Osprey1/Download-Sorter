"""The duplicate popup offers Show in Folder, and its buttons read as written."""

from __future__ import annotations

from pathlib import Path

from download_sorter.paths import AppPaths
from download_sorter.ui.toasts import ToastManager


def _dup_files(app_paths: AppPaths) -> tuple[Path, Path]:
    old_file = app_paths.downloads_dir / "Documents" / "PDF" / "letter.pdf"
    dup_file = app_paths.downloads_dir / "Duplicates" / "2026-11" / "letter (1).pdf"
    old_file.parent.mkdir(parents=True, exist_ok=True)
    dup_file.parent.mkdir(parents=True, exist_ok=True)
    old_file.write_bytes(b"v1")
    dup_file.write_bytes(b"v2")
    return old_file, dup_file


def _move(dup_file: Path, old_file: Path | None) -> dict:
    return {
        "filename": dup_file.name,
        "dest_path": str(dup_file),
        "existing_path": str(old_file) if old_file else "",
        "folder_display": "PDF",
        "is_duplicate": True,
    }


def test_duplicate_toast_show_in_folder_selects_existing_copy(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    _ = v3_qapp
    old_file, dup_file = _dup_files(app_paths)
    shown: list[Path] = []
    opened: list[Path] = []
    mgr = ToastManager(on_show_file=shown.append, on_open_folder=opened.append)
    toast = mgr.show_moves("b-dup", [_move(dup_file, old_file)])
    assert toast is not None and toast.is_duplicate
    assert not toast.open_btn.isHidden()
    assert "Show in Folder" in toast.open_btn.text()
    assert toast.open_btn.toolTip()
    toast.open_btn.click()
    assert shown == [old_file]
    assert opened == []
    mgr.close_all()


def test_duplicate_toast_show_in_folder_falls_back_to_opening_folder(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    _ = v3_qapp
    old_file, dup_file = _dup_files(app_paths)
    opened: list[Path] = []
    mgr = ToastManager(on_open_folder=opened.append)
    toast = mgr.show_moves("b-dup", [_move(dup_file, old_file)])
    assert toast is not None
    toast.open_btn.click()
    assert opened == [old_file.parent]
    mgr.close_all()


def test_duplicate_toast_hides_show_in_folder_without_existing_copy(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    _ = v3_qapp
    _old, dup_file = _dup_files(app_paths)
    mgr = ToastManager(on_show_file=lambda _p: None)
    toast = mgr.show_moves("b-dup", [_move(dup_file, None)])
    assert toast is not None
    assert toast.open_btn.isHidden()
    mgr.close_all()


def test_duplicate_toast_buttons_show_their_whole_label(v3_qapp, app_paths: AppPaths) -> None:  # noqa: ANN001
    """A single "&" in a Qt button is eaten as a shortcut marker ("Delete  Locate Old")."""
    _ = v3_qapp
    old_file, dup_file = _dup_files(app_paths)
    mgr = ToastManager()
    toast = mgr.show_moves("b-dup", [_move(dup_file, old_file)])
    assert toast is not None
    buttons = [toast.replace_old_btn, toast.delete_locate_btn, toast.keep_both_btn, toast.open_btn]
    for btn in buttons:
        assert "&" not in btn.text().replace("&&", ""), btn.text()
    assert toast.delete_locate_btn.text() == "Delete New"
    toast.adjustSize()
    v3_qapp.processEvents()
    for btn in buttons:
        assert btn.width() >= btn.sizeHint().width() - 1, (btn.text(), btn.width(), btn.sizeHint().width())
        right = btn.mapTo(toast, btn.rect().topRight()).x()
        assert right <= toast.width(), (btn.text(), right, toast.width())
    mgr.close_all()


def test_choice_circles_are_styled_to_show_on_dark_cards() -> None:
    """The Everything else page's choice circles were nearly invisible with the default style."""
    from download_sorter.ui.theme import STYLESHEET

    assert "QRadioButton::indicator {" in STYLESHEET
    assert "QRadioButton::indicator:checked" in STYLESHEET
