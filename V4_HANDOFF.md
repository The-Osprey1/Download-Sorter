# Download Sorter v4 — Handoff

**Updated:** 2026-12-28
**Branch:** `main` carries v4. Work on a branch and land it through a pull request; the owner merges and pushes release tags by hand.
**Version:** `5.0.0` (pull request #148). Published releases: 4.0.0 (Dec 3), 4.1.0 (Dec 5), 4.2.0 (Dec 6), 4.3.0 (Dec 13), 4.4.0 (Dec 23). The last v3 release is the `v3.6.1` tag.
**Checks:** `ruff check .`, `pytest tests_v3 -q`, `build_release.py`, `verify_release.py` must stay green. Tests that need Windows carry `@pytest.mark.windows_only("why")` and are skipped elsewhere, so a Linux run is fully green too. A full Windows run takes about 13 minutes.

## 1. What the owner wants

> Easy to use, fluid and calm, like an Apple app. The Folders list is a strict mirror of what is really in Downloads. The app never makes a folder you didn't ask for, never deletes a file, and every change can be undone.

What shipped in each release is in `CHANGELOG.md`. Ideas not built yet: split `folders_tab.py` and more of `main_window.py` into smaller files (Settings already has its own file), Do Not Disturb awareness, the Chrome Web Store listing, the Microsoft Store submission (`packaging/store/README.md`; the package is built, the owner's account is still needed).

## 2. How the app is laid out now

- **One window, three tabs:** Folders, Activity, Settings. The top bar has the folder name menu and the Sorting switch.
- **Folders** (`ui/folders/folders_tab.py`) is the only place folders are designed. Every edit goes through `folder_designer.py`, which returns a `Change` or raises `DesignerError` with a message for the person. Each edit is a `FolderOperation` with its own Undo.
  - The sidebar search filters folders, says where a typed file name would go, and lists files already sorted (`db.search_sorted_files`). Ctrl+Shift+Space jumps to it.
  - The list follows the folder watcher (`SorterService.add_folder_listener`), with a 90-second check as a fallback and another when the window comes back to the front.
  - **Check my folders** (`checkup.py`, `ui/folders/checkup_sheet.py`) offers sure tidy-ups, empty folders to remove, the same folder kept in two places (`twin_folders.py`), and an Ask Claude box for the rest.
  - **Other places** (`other_places.py`, `ui/folders/places.py`) are folders outside Downloads that files can go to.
- **Type folders and projects.** Everything outside `Projects` is a type folder. A project is a `Config.projects` entry whose folder is `Projects\<name>` (done ones in `Projects\Done`); `router.evaluate` checks projects before every rule.
- **Activity** (`ui/recent_changes.py`) lists each change by day; picking one shows where each file went and where Undo puts it back.
- **Claude connection** (off by default): `claude_connection.py` is the helper Claude runs; every request comes back to the app as an approval card with Undo.
- **Removed:** the v3 Sorting Flow and Folder Architecture screens (beta.3), the Quick Search window (4.3.0). Do not bring them back.

## 3. Pitfalls

1. **Qt crashes (`Qt6Gui.dll` `0xc0000005`):** end every `QPainter` in `try/finally`; never rebuild widgets inside `dropEvent` (defer with `QTimer.singleShot(0, ...)`); parent `QDrag` to the window; never set `WA_TranslucentBackground` on child widgets.
2. **Watcher thread:** folder events arrive on the watcher's thread. Hand them to the window through a Qt signal, never touch widgets there.
3. **Router logic:** `extensions` is an AND filter; `keywords` and `domains` are OR. Plain-English text must say so.
4. **Paths:** relative destinations use `\`. On Linux a path built from `"A\\B"` becomes one folder named `A\B`, so split into parts (`Path.joinpath(*parts)`).
5. **Test gates:** `test_301_fixes.py` (no clipped buttons at 900×560, 1040×640, 1100×760, 1400×900), `test_screen_reader_names.py`, `test_plain_words.py` (no old feature names in shown text). `conftest.py` patches starter packs unless a test is marked `shipped_defaults`, and points `twin_folders.HOME_OVERRIDE` at a temporary folder.
6. **The owner's real Downloads (`C:\Users\devyn\Downloads`) is never touched** during development. It has game, portable-app and Arduino bundles that must stay put, paths over 200 characters, and the display runs at 125%.

## 4. Installers

`build_release.py` makes the single-file setup (`installer_builder.py`) that releases ship; `--inno` builds `installer.iss` instead. Each removes the other's Settings › Apps entry when it points at the same folder, so only one Download Sorter is listed.

```powershell
Get-Process -Name "DownloadSorter*" -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Process -FilePath ".\dist\DownloadSorter-Setup-v5.0.0-windows-x64.exe" -ArgumentList "/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART" -Wait
```
