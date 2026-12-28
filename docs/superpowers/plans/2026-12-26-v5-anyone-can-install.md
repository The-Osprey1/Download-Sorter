# Version 5: anyone can install it — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Store edition that installs where the normal installer is blocked, and a first run a new person understands without help.

**Architecture:** The Store package wraps the same PyInstaller build; `store_edition.py` answers "is this the Store copy". The first run becomes one screen built from the routing the Tidy review already uses, followed by a one-time page in `FoldersTab`.

**Tech Stack:** Python 3.10+, PySide6, SQLite, MSIX (`makeappx`), GitHub Actions on Windows.

**Spec:** `docs/superpowers/specs/2026-12-26-v5-anyone-can-install-design.md`

## Global Constraints

- Nothing in Downloads moves before the person agrees; every move can be undone; no file is ever deleted.
- Disk work stays off the Qt main thread (`run_async`). Qt rules in `CLAUDE.md` apply.
- Plain words: one name per feature (`tests_v3/test_plain_words.py`). Every button has text or an accessible name.
- No visible button clips at 900×560, 1040×640, 1100×760 or 1400×900.
- Never touch `C:\Users\devyn\Downloads`. The owner pushes release tags by hand.
- Tasks 3 to 5 start only after the owner picks the mockup.

## Review Focus

- Files already in Downloads when setup closes, then a restart: they stay (Task 2).
- *Use a different folder* chosen on the welcome: counts are for the new folder, not the old one (Task 3).
- No loose files, or thousands: the screen still fits and the button reads correctly (Task 3).
- *Put them all back* after some files were moved or opened elsewhere: it says how many it could not put back (Task 4).
- First download is a duplicate, or left alone by a rule: the page stays waiting, it does not claim success (Task 5).

---

### Task 1: Store edition on current main (waiting for the Windows check)

**Files:** `build_store_package.py`, `packaging/store/*`, `src/download_sorter/store_edition.py`, `update_check.py`, `ui/settings_tab.py`, `.github/workflows/release.yml`; test `tests_v3/test_store_edition.py`

**Produces:** `store_edition.is_store_install() -> bool`

- [x] Merge #127 into 4.4.0
- [x] `test_store_copy_never_asks_github_even_when_told_to`: `update_check.check(..., force=True)` returns `None` and never fetches
- [x] `test_settings_in_the_store_copy_say_who_updates_it`
- [x] Pack, register and start the package on the Windows build machine (workflow step "Check that the Microsoft Store copy installs and runs")

### Task 2: Nothing moves during setup (done)

**Files:** `service.py`, `ui/folders/folders_tab.py`, `ui/main_window.py`; test `tests_v3/test_first_run.py`

**Produces:** `SorterService.leave_loose_files() -> int`; `FoldersTab.run_welcome(..., finished: Callable[[], None] | None = None)`

- [x] Tests for all three ways to close the welcome, a restart, Tidy, and a new file under an old name
- [x] `complete_walkthrough` runs only after the welcome closes and the loose files are held

### Task 3: The one-screen welcome

**Files:** Modify `ui/welcome.py`, `ui/folders/folders_tab.py` (`run_welcome`); test `tests_v3/test_first_run.py`, `tests_v3/test_polish_4_0.py`

**Consumes:** `fixes.PlanItem` list from `FoldersTab.review_plan()`; `leave_loose_files`
**Produces:** `welcome.folder_summary(items: list[PlanItem]) -> list[FolderLine]` with `FolderLine(name: str, count: int, examples: tuple[str, ...])`, top-level folders only, most files first, two examples; `WelcomeSheet.answer: Literal["move", "leave", "review"]` (closing the window means `"leave"`)

- [x] Failing tests: `folder_summary` groups `Documents\PDF` and `Documents\Career` under Documents; the primary button reads `Move my 18 files`, `Move my 1 file`, and `Start sorting` with none; closing gives `"leave"`; picking a different folder rebuilds the lines for it; at most 8 lines, then "and N more folders"
- [x] Run `pytest tests_v3/test_first_run.py` and see them fail
- [x] Implement; `"move"` runs the existing `tidy_plan_requested` with every item's suggested folder, `"review"` opens `TidyReviewDialog`, `"leave"` moves nothing
- [x] Run the tests, the clipping gate and `test_plain_words.py`; commit

### Task 4: The "Done" page

**Files:** Create `ui/folders/first_steps.py`; modify `ui/folders/folders_tab.py`, `ui/main_window.py`, `config.py`; test `tests_v3/test_first_steps.py`

**Consumes:** the `batch_id` of the setup move; `SorterService` undo
**Produces:** `FirstStepsPage(QWidget)` with `show_moved(files: int, folders: int, batch_id: str)`, `show_left(files: int)`, `show_first_download(record: dict)`; `Config.first_steps_done: bool = True` (new installs `False`, existing settings files load as `True`)

- [x] Failing tests: after `"move"` the page reads `Done. 18 files are in 8 folders.`; *Put them all back* undoes only that batch and reports files it could not restore; after `"leave"` it reads `You're set. Your 18 files stay where they are.`; an upgraded install never sees the page
- [x] Run, see them fail, implement, run again, commit

### Task 5: The first download

**Files:** Modify `ui/folders/first_steps.py`, `ui/main_window.py` (moves-completed signal); test `tests_v3/test_first_steps.py`

**Consumes:** `FirstStepsPage.show_first_download(record)`, `SorterService.refile`

- [x] Failing tests: an automatic move shows `receipt.pdf went to Documents`; a duplicate or an unmoved file leaves the page waiting; *Undo* puts the file back and it stays; *Got it* sets `first_steps_done` and the page never returns
- [x] Run, see them fail, implement, run again, commit

### Rulings made while building Tasks 3 to 5

- The welcome uses a folder the person already has only when its name says the kind (Pictures for Images). Looking at the contents, as 4.4.0 did, sent every new PDF to a Taxes folder full of PDFs.
- No `Config.first_steps_done`: the page only follows the one-time welcome and lives for that session.
- The numbers on the Done page are what really moved, not what was planned.
- *See or change every file* that is cancelled counts as "leave".
- The welcome no longer offers the Chrome helper; it stays in Settings.

### Task 6: Release candidate and the Store submission

**Files:** `about.py`, `src/download_sorter/about.py`, `installer.iss`, `pyproject.toml`, `CHANGELOG.md`, `packaging/store/identity.json`, `packaging/store/README.md`, `README.md`

- [ ] Owner signs up at https://storedeveloper.microsoft.com, reserves the name and sends the three identity values
- [ ] Fill in `identity.json`; the build now makes the package to upload
- [ ] New screenshots and listing text for the new first run; version `5.0.0-rc.1`; `verify_release.py` passes
- [ ] Owner approves the submission. If Microsoft refuses `unvirtualizedResources`, write a separate plan for the reduced edition

### Task 7: People try it

- [ ] A one-page script: install it, open it, download something, find it again, undo it. The owner watches and writes down every pause
- [ ] Fix only what stopped someone, then release `5.0.0` (the owner pushes the tag)

## Ruling, 2026-12-28

The owner asked for "a full production version fully polished". Ruling: the version goes straight to `5.0.0` (no `5.0.0-rc.1`), with a polish pass over every screen first. The Store submission and the watched try-outs follow the release instead of gating it, because both wait on the owner. Cost if wrong: something a watched newcomer would have caught ships in 5.0.0 and needs a 5.0.1.

Final review of the 5.0.0 changes (2026-12-28): long answers between the helper and the app were cut off (fixed, `test_long_messages_cross_whole_in_both_directions`), a warning with steps vanished after 6 seconds (fixed, `test_a_warning_with_steps_stays_until_closed`), plus the small findings. Minor (deferred): run from source with `python main.py`, the sign-in switch acts on the installed app's entry. Only developers meet it; the try-out blocks it.
