# Download Sorter v4 — Handoff

**Updated:** 2026-11-30
**Branch:** `main` carries v4 (PR #92 merged on 2026-11-28). The last v3 release is the `v3.6.1` tag.
**Version:** `4.0.0-beta.5` (draft pull request stacked on beta.4; `main` is at `4.0.0-beta.3`)
**Checks:** `ruff check .`, `pytest tests_v3 -q`, `build_release.py`, `verify_release.py` must stay green. On Linux about 76 tests fail because they need Windows; compare against `main` there, never against a fixed number.

## 1. What the owner wants

> V4 must be easy to use, fluid, and intuitive, like an Apple or Windows 11 app. Holds and grouping are opt-in only. Folder setup is interactive: you design the folders and watch it work.

The owner approved a four-phase plan to v4.0 on 2026-11-28 ("Download Sorter v4.0 launch plan" Claude Doc). It is based on the research report in the project files (`research/Download Sorter improvement ideas.md`).

| Phase | Ships as | What it does | State |
|---|---|---|---|
| 1. Clean up | `4.0.0-beta.3` | Remove the v3 screens, one name per feature, fix dead settings, update these notes | Done in this version |
| 2a. Fixing wrong sorts | `4.0.0-beta.4` | Tidy review with unsure files first, drag or Move to…, Just this file / Always rules, look-alike moves, Move to… in Activity, projects, teach a folder from Other, Settings › Rules & Projects, one-time type-subfolder repair | Done in this version |
| 2b. Type folders and projects | `4.0.0-beta.5` | Two kinds of top folders (approved mockup https://claude.ai/artifact/FK8xs5UokEBHPmZoZDHbwQ): sidebar By type / Projects / Done, New folder asks Kinds of files or Everything for one project with a live preview, projects sorted by type inside, Mark done, Make it a project; folder guessing removed | Done in this version |
| 2. Polish | `4.0.0-beta.6` | Live check/cross feedback in the tester, folder counts and summaries in the tree, drag preview, helpful empty folders, a permanent "Undo last sort", teach confirms first, check Sorty/guide/installer/buttons/Watched folders, follow Windows light or dark | Next |
| 3. Release candidate | `4.0.0-rc.1` | Code signing (Azure Artifact Signing; the owner sets up the account), winget listing, v4 README/beta guide/flowchart with screenshots, one-week test on the owner's PC | Not started |
| 4. Release | `4.0.0` | Version parity, check a v3.6.1 install upgrades cleanly, tag only with the owner's yes | Not started |

After 4.0: Chrome Web Store listing, notification buttons, Do Not Disturb awareness, a "Reclaim space" page, OneDrive safety, smarter suggestions for unmatched files.

## 2. How the app is laid out now

- **One window, three tabs:** Folders, Activity, Settings.
- **Folders** (`ui/folders/folders_tab.py`) is the only place folders are designed. Every edit goes through `folder_designer.py`, which returns a `Change` or raises `DesignerError` with a message for the person.
  - Folder ⋯ menu: rename, move, combine, remove, **Find projects inside** (`project_detect.detect_projects_in_folder` → `fd.add_project_folders`).
  - **Use my existing folders** (`architecture.scan_existing_folders` → `fd.adopt_existing_folders`) is on the empty page and runs on first run.
  - Disk work runs in `MainWindow._run_folder_disk_change` off the GUI thread; `Change.fill_path`/`fill_paths` create folders and pull in matching loose files as one Undo batch.
- **Type folders and projects (beta.5).** Everything outside `Projects` is a type folder (catches by file type, words or sites, as before). A project is a `Config.projects` entry (name, words, `by_type`, `done`) whose folder is `Projects\<name>`; `router.evaluate` checks projects first and, with `by_type`, adds the type folder (`project_type_folder`). Done projects live in `Projects\Done\<name>` and catch nothing. `folder_designer` has `folder_kind`, `project_at`, `add_project`, `set_project_done`, `set_project_words`, `set_project_by_type`, `make_project` and `add_projects_from`; moves, merges and renames refuse to mix the Projects area with type folders. The sidebar tree has section rows (`ROLE_SECTION`); a project opens `_ProjectPage`; New folder in Downloads opens `NewFolderSheet`. Projects saved before beta.5 load with `by_type` off so nothing changes on its own.
- **Rules** that a folder sentence cannot express open `RuleEditorDialog` in `ui/main_window.py`; its text helpers live in `rule_text.py`.
- **Removed in beta.3:** `ui/flow/` (Sorting Flow, Guided Folder, Folder Setup Studio, Align Preview) and `ui/architecture_canvas.py`. Do not bring them back. `architecture.py` (the `FolderArchitecture` model) stays: the Folders screen and the service still use it.

## 3. Pitfalls

1. **Qt crashes (`Qt6Gui.dll` `0xc0000005`):** end every `QPainter` in `try/finally`; never rebuild widgets inside `dropEvent` (defer with `QTimer.singleShot(0, ...)`); parent `QDrag` to the window; never set `WA_TranslucentBackground` on child widgets.
2. **`MacToggle`** must stay visually in sync when `setChecked()` runs under `blockSignals(True)`.
3. **Router logic:** `extensions` is an AND filter; `keywords` and `domains` are OR. Plain-English text must say so.
4. **Paths:** relative destinations use `\`. On Linux a path built from `"A\\B"` becomes one folder named `A\B`, so split into parts (`Path.joinpath(*parts)`) in new code.
5. **Test gates:** `test_301_fixes.py` (no clipped buttons at 900×560, 1040×640, 1100×760, 1400×900), `test_screen_reader_names.py`, `test_plain_words.py` (no old feature names in shown text). `conftest.py` patches starter packs unless a test is marked `shipped_defaults`.
6. **The owner's real Downloads (`C:\Users\devyn\Downloads`) is never touched** during development. It has game, portable-app and Arduino bundles that must stay put, paths over 200 characters, and the display runs at 125%.

## 4. Reinstall after a build (owner's PC)

```powershell
Get-Process -Name "DownloadSorter*" -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Process -FilePath ".\dist\DownloadSorter-Setup-v4.0.0-beta.4-windows-x64.exe" -ArgumentList "/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART" -Wait
```
