<div align="center">

<img src="docs/images/v4/sorty-hello.gif" alt="The Download Sorter opening animation: a download arrow drops into a folder, Sorty the blue folder mascot hops up and catches three files, and the words Download Sorter appear" width="560">

# Download Sorter

**Your Downloads folder, tidy on its own.**

Download Sorter is a free app for Windows that puts each new download into the right folder a few seconds after it finishes.
Everything happens on your own computer, and every move can be undone.

[![Download for Windows](https://img.shields.io/badge/Download%20for%20Windows-free-0A84FF?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/The-Osprey1/Download-Sorter/releases/latest)

Windows 10 or 11 · No account · No ads · [Free and open source](LICENSE)

[![Latest release](https://img.shields.io/github/v/release/The-Osprey1/Download-Sorter?color=69E6AD&label=latest%20version)](https://github.com/The-Osprey1/Download-Sorter/releases/latest)
[![Tests](https://github.com/The-Osprey1/Download-Sorter/actions/workflows/ci.yml/badge.svg)](https://github.com/The-Osprey1/Download-Sorter/actions)

</div>

---

<img src="docs/images/v4/sorty-waving.png" alt="Sorty, the Download Sorter mascot: a smiling blue folder waving hello" width="96" align="left">

> **👋 Hi, I'm Sorty!**
>
> I live inside Download Sorter and I keep your Downloads folder neat.
> New to GitHub? No problem. You don't need an account and you don't need to understand any of the code on this page.
> Press the big blue **Download for Windows** button above, then follow the steps below. It takes about two minutes.

<br clear="left">

---

## Contents

- [Install it in 4 steps](#install-it-in-4-steps)
- [What it does](#what-it-does)
- [What's new in 4.0](#whats-new-in-40)
- [Your files are safe](#your-files-are-safe)
- [Questions people ask](#questions-people-ask)
- [Getting help](#getting-help)
- [For developers](#for-developers)
- [Code signing policy](#code-signing-policy) and [Privacy](#privacy)

---

## Install it in 4 steps

### 1. Download the installer

Go to the [latest release page](https://github.com/The-Osprey1/Download-Sorter/releases/latest). Scroll down to the section called **Assets** and click the file whose name starts with **`DownloadSorter-Setup`** and ends with **`.exe`**.

> 💡 **On the release page you'll see a few files.** You only need the one that says `Setup`. You can ignore the `.zip` file, `checksums.txt` and the two "Source code" links.

### 2. Open the file you downloaded

Open your Downloads folder (or click the download in your browser) and double-click `DownloadSorter-Setup-...exe`.

### 3. If Windows shows a blue warning, click "More info", then "Run anyway"

The first time, Windows will probably show a blue box that says **"Windows protected your PC"**. This happens with most new apps made by one person, because they don't have a paid certificate from Microsoft yet. It does not mean anything is wrong with the file.

1. Click the small **More info** link.
2. Click the **Run anyway** button that appears.

If your browser warns that the file "isn't commonly downloaded", choose **Keep** (in Chrome it may be under the **⋯** menu next to the download).

> Want to be extra sure the file is genuine? See [How do I know the download is safe?](#how-do-i-know-the-download-is-safe) below.

### 4. Click through the installer, then say hi to Sorty

The installer only takes a few seconds. You don't need an administrator password: it installs just for you.

When Download Sorter opens, Sorty shows you one screen: where the files already in your Downloads folder would go. **Nothing moves until you say so.** Move them, leave them and only sort new downloads, or look at every file first. After that, Download Sorter keeps running quietly in the corner of your taskbar (near the clock) and sorts new downloads as they arrive.

<img src="docs/images/v5/welcome.png" alt="The welcome screen: Sorty says Here's where your 18 files would go, and lists eight folders with how many files each would get. Buttons: Move my 18 files, Leave them and only sort new downloads, See or change every file" width="560">

That's it. 🎉

---

## What it does

When a download finishes, Download Sorter waits a few seconds, then moves it into a folder inside Downloads:

```text
Downloads
 ├── Documents      bills, PDFs, Word files, spreadsheets
 ├── Images         photos, screenshots, pictures
 ├── Installers     setup files for other apps
 ├── Videos
 ├── Audio
 ├── 3D Models      for 3D printing
 ├── ...and more
 └── Projects
      ├── Desk Lamp    everything for one thing you're working on
      └── Holiday 2026
```

**Not sure where a file will end up?** Type its name into **"Where would a file go?"** at the top left. Download Sorter tells you the folder and the reason, before anything moves.

![Typing lamp_base.stl into "Where would a file go?" shows it would go to Projects, Desk Lamp, because its name has "lamp". Typing invoice_4471.pdf shows Documents, PDF, because of its file type](docs/images/v4/where-would-a-file-go.gif)

**Shape your folders the way you like.** Each folder's page says in plain words what goes in it, like "Gets documents (.pdf, .doc, .docx and 19 more)", with a **Change** link next to it. Drag a folder onto another to put it inside.

![The Folders screen showing the Documents folder: what it gets, the files waiting to go in, and the folders inside it](docs/images/v4/type-folder.png)

**You can always see what happened.** The Activity screen is a day-by-day history of every change. Pick one to see exactly where each file would go back to, then undo it with one button.

![The Activity screen: today's change, "Moved 11 files into 6 folders", with the list of files and an "Undo these 11 moves" button](docs/images/v4/activity.png)

---

## What's new in 5.0

5.0 is about the first five minutes: anyone should be able to install it and see it work without help.

- **The welcome shows your own files.** One screen lists the folders, with counts and example names, before anything moves. Closing it moves nothing.
- **One button puts everything back.** After the first sort, the app says how many files moved and offers **Put them all back**.
- **It shows your first download being sorted.** Download anything and the app tells you where it went and why, with **Undo** and **Wrong folder? Pick another** right there.
- **Your Premiere Pro and After Effects projects keep working.** Clips a project uses stay where the project looks for them, and the app asks before you move a folder that holds some.

<img src="docs/images/v5/first-download.png" alt="After the first download: That's it, it's working. new-report.pdf went to Documents because it's a .pdf file, with the buttons Show it, Wrong folder? Pick another, and Undo" width="640">

The full list of changes and fixes is in the [changelog](CHANGELOG.md).

## What's new in 4.0

4.0 is the biggest update yet. The whole app was redesigned to be easier to understand.

### Two kinds of folders: type folders and projects

- **Type folders** hold one kind of file, like Images, Documents or Videos.
- **Projects** hold *everything* for one thing you're working on, like a desk lamp you're building or a trip you're planning, whatever kind of file it is.

All your projects live together in one **Projects** folder, so they're easy to find. When a file fits both, **the project wins**. Inside a project, files are still sorted by kind, so the lamp's pictures go to `Projects\Desk Lamp\Images`. When you're finished, press **Mark done** and the project is put away in `Projects\Done`.

![A project called Desk Lamp, which gets every file with "lamp" in its name, with three files waiting to move in](docs/images/v4/project-page.png)

### Start a project from one word

Press **+** next to Projects and type one word, like `lamp`. Download Sorter finds every file with that word in its name, anywhere in Downloads, and shows you the full list before anything moves. Untick anything you want to leave where it is, then press **Make project**.

![Typing the word lamp into the New project window: it finds five files with lamp in their names and shows where each one is now and where it will go](docs/images/v4/new-project-from-a-word.gif)

### Undo, always

Changed your mind? Click **Undo** on the note that pops up after a sort, press **Ctrl+Z**, or pick any change on the Activity screen and undo it there. Files go back exactly where they were. A file you undo stays where Undo put it: automatic sorting leaves it alone until you press **Tidy**.

If you move a file to a different folder yourself, Download Sorter asks **"Just this file, or always?"**. Pick **Always** and it remembers for next time.

### Tidy what's already there

New downloads are sorted automatically. Files that were already sitting in Downloads stay put until you press **Tidy**, which shows you where every file will go first. You can drag any file to a different folder in that list before pressing the final button.

### Chrome extension (optional)

If you use Google Chrome, go to **Settings** and choose **Add to Chrome**. Download Sorter does the setup and then shows you, with pictures, the few clicks Chrome needs. The extension adds a **Sort Now** button and a right-click **Save & Sort to** option. You don't need it for normal sorting.

### Light or dark

Download Sorter matches the light or dark mode you use in Windows. To pick one yourself, go to **Settings** and change **Appearance**.

### Sorty, your helper

<img src="docs/images/v4/sorty-poses.png" alt="Sorty in six moods: happy, wearing glasses, holding a safety shield, sorting files, partying in a crown and sunglasses, and sleeping" width="560">

Sorty sits in the top-left corner of the window. **Click Sorty for a tip** about using the app. Sorty also reacts to what's happening: sorting, celebrating, or napping when there's nothing to do.

> 🥚 **Psst.** Sorty has a few secrets. Try clicking Sorty a few times quickly, try typing a famous 3D printing test boat into "Where would a file go?", or try an old video game cheat code in the window. None of them touch your files.

---

## Your files are safe

- **Nothing is deleted unless you ask.** Download Sorter only moves files, and every move can be undone. If you do choose to delete something, it goes to the Recycle Bin so you can get it back. If two files have the same name, the new one is renamed (`photo (2).jpg`) instead of replacing the old one. An exact second copy goes to a **Duplicates** folder.
- **Half-finished downloads are left alone.** Files still downloading, or still open in another program, wait until they're ready.
- **Files already in folders aren't moved** during automatic sorting. Only loose files at the top of Downloads are sorted.
- **Your files never leave your computer.** There is no account, no tracking and no ads. Once a day the app asks GitHub (the website hosting this page) whether there's a newer version. Only the app's name and version are sent, and you can switch it off in Settings. More in [Privacy](#privacy).
- **The move is written down before it happens**, so even a power cut can't make it lose track of a file.

---

## Questions people ask

<details>
<summary><strong>Is it really free?</strong></summary>

Yes. Download Sorter is free and open source, which means anyone can read exactly how it works. There's nothing to buy and no trial period.
</details>

<details>
<summary><strong>What is GitHub, and do I need an account?</strong></summary>

GitHub is a website where people share the code for their apps. This page is Download Sorter's home on GitHub. You don't need an account to download or use the app. You only need one if you want to report a problem (see [Getting help](#getting-help)).
</details>

<details>
<summary><strong>Which file do I download?</strong></summary>

The one that starts with `DownloadSorter-Setup` and ends with `.exe`, under **Assets** on the [latest release page](https://github.com/The-Osprey1/Download-Sorter/releases/latest). The other files are for developers.
</details>

<details>
<summary><a id="how-do-i-know-the-download-is-safe"></a><strong>How do I know the download is safe?</strong></summary>

The installer is built automatically by GitHub from the code on this page, in public, so nobody can slip something in on their own computer. If you'd like to check that your copy is exactly what was published:

1. Download `checksums.txt` from the same release page.
2. Open **PowerShell** (search for it in the Start menu), and type this, using the real file name:

   ```powershell
   Get-FileHash "$HOME\Downloads\DownloadSorter-Setup-v4.0.0-windows-x64.exe"
   ```

3. The long code it prints should match the code next to the installer's name in `checksums.txt`.
</details>

<details>
<summary><strong>Windows won't let me run it at all, and there's no "Run anyway" button.</strong></summary>

Some Windows 11 computers have **Smart App Control** switched on. It's stricter than the blue warning and blocks apps that aren't signed with a paid certificate, with no way to make an exception for one app. Until Download Sorter is signed, the only way to run it is to turn Smart App Control off (Windows Security → App & browser control → Smart App Control settings). On some computers this can be hard to turn back on, so only do it if you're comfortable with that. Progress on signing is in the [code signing policy](#code-signing-policy).
</details>

<details>
<summary><strong>A file went to the wrong folder. How do I fix it?</strong></summary>

Open the **Activity** screen, find the file, and click **Undo** to put it back, or **Move to…** to send it somewhere else. When Download Sorter asks "Just this file, or always?", choose **Always** and it will remember.
</details>

<details>
<summary><strong>Will it mess up the folders I already have?</strong></summary>

No. Automatic sorting only touches new, loose files at the top of Downloads. If you already have your own folders, open the Folders screen and choose **Use my existing folders** so Download Sorter sorts into those instead.
</details>

<details>
<summary><strong>I download 3D printing files. Will my slicer lose them?</strong></summary>

You can tell Download Sorter to leave new `.3mf` files in Downloads for a few days so your slicer can still find them. When it does move them, it updates the recent-projects list in Bambu Studio and OrcaSlicer so they still open.
</details>

<details>
<summary><strong>Can it tidy my Desktop or another folder too?</strong></summary>

Yes. Click **Downloads ▾** in the top-left corner of the window and choose **Watch another folder…**. Each one is sorted into folders inside itself.
</details>

<details>
<summary><strong>How do I pause it?</strong></summary>

Turn off the **Sorting on** switch in the top-right corner of the window, or right-click Sorty's icon near the clock and choose **Pause / Resume**.
</details>

<details>
<summary><strong>How do I update it?</strong></summary>

When a new version is out, Download Sorter tells you. Click **Download and install** and it does the rest. Your folders and settings are kept.
</details>

<details>
<summary><strong>How do I uninstall it?</strong></summary>

Open Windows **Settings → Apps → Installed apps**, find **Download Sorter**, and click **Uninstall**. It asks whether to also remove your settings and history. Your sorted files stay exactly where they are.
</details>

<details>
<summary><strong>Does it work on a Mac or Linux?</strong></summary>

Not yet. Download Sorter is for Windows 10 and 11 only.
</details>

---

## Getting help

- **Something went wrong or have an idea?** [Tell us here](https://github.com/The-Osprey1/Download-Sorter/issues/new/choose) (this needs a free GitHub account). Pick the kind of report, fill in the short form, and press **Submit**.
- **It helps to attach the log file** if you can: paste `%LOCALAPPDATA%\download-sorter-v3` into the File Explorer address bar, press Enter, and attach `sorter_v3.log`. Look it over first, because it contains file names.
- **Want to help test new versions?** See the [beta testing guide](BETA_TESTING.md).

---

## For developers

Everything below is for people who want to look at the code, use the command line, or build the app themselves.

### Command line

`DownloadSorter-cli.exe` (in the install folder) prints to the console; `DownloadSorter.exe` takes the same options without one. When the app is already running, `--sort-now`, `--file-held` and `--undo` are passed to it.

| Option | What it does |
|---|---|
| `--version` | Print the version. |
| `--status` | Running or stopped, paused or active, watched folder, number of rules and moves. |
| `--explain FILENAME [--url URL]` | Show where a file name would go and every step of the decision. |
| `--simulate` | List every file in the watched folder and what would happen to it. Moves nothing. |
| `--sort-now` | Sort the watched folder once. |
| `--file-held` | File the `.3mf` files that are being held. |
| `--undo` | Undo the latest batch. |
| `--home` | Open the window (and the tray icon). |
| `--tray` | Start in the tray without opening the window. |
| `--quit` | Close the running app. |
| `--data-dir`, `--watch-dir` | Use a different settings folder or watched folder. |
| `FOLDER` | Sort that folder once (what the right-click menu runs). |

```powershell
DownloadSorter-cli.exe --explain "benchy_plate1.3mf" --url "https://makerworld.com/en/models/123"
```

### How a file's folder is chosen

1. **Skip it?** Half-downloaded files (`.crdownload`, `.part`, `.tmp`, `.download`) and ignored names are left alone.
2. **Projects.** A file whose name has a project's word goes to that project, sorted by type inside.
3. **Your rules**, top to bottom, including rules that match the website a file came from (Windows records it on each download).
4. **Its file type**, from the built-in list of extensions; otherwise `Other`, or it stays in Downloads, as you chose.

Before a file moves, an exact copy goes to `Duplicates`, a different file with the same name gets `(2)` added, and the move is written to the history first so Undo always works.

### Where things are kept

Installed to `%LOCALAPPDATA%\Programs\DownloadSorter`. Settings and history are in `%LOCALAPPDATA%\download-sorter-v3`:

| File | Contents |
|---|---|
| `config.json` | Settings, rules, projects and folder layout (`config.json.bak` is the previous save). |
| `state.db` | The history of moves and the duplicate index, used by Undo (SQLite). |
| `learned_routes.json` | Tallies of files you moved by hand, used for rule suggestions. |
| `sorter_v3.log` | The log. It starts a new file at 2 MB and keeps two older ones. |
| `updates\` | A downloaded installer, until it has been installed. |

*Unattended install:* `DownloadSorter-Setup-v<version>-windows-x64.exe /S` (optional `/D=C:\Custom\Path`). `/VERYSILENT`, `/SILENT` and `/DIR=` work too.

### Building from source

The app is Python with PySide6 (Qt). The code is in `src/download_sorter/`; [`V4_HANDOFF.md`](V4_HANDOFF.md) maps the modules.

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt pytest pytest-timeout pyinstaller ruff

.venv\Scripts\python.exe main.py --simulate          # run from source without moving anything
.venv\Scripts\python.exe -m ruff check .             # lint
.venv\Scripts\python.exe -m pytest tests_v3 -q       # tests
.venv\Scripts\python.exe build_release.py            # build dist\
.venv\Scripts\python.exe verify_release.py           # release checks
```

A release is made by pushing a `v*` tag: the [release workflow](.github/workflows/release.yml) runs the tests, builds the installer, checks it, and publishes it with `checksums.txt`.

### Contributing

- [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- [SECURITY.md](SECURITY.md): how to report a security problem
- [CHANGELOG.md](CHANGELOG.md): what changed in each version

---

## Code signing policy

**Releases are not code-signed yet.** Download Sorter is a free, open-source hobby project and is applying for free code signing for open-source projects from [SignPath Foundation](https://signpath.org).

<!-- Once SignPath Foundation approves the project, replace the paragraph above with:
Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org).
-->

- **What gets signed:** `DownloadSorter.exe`, `DownloadSorter-cli.exe`, the three uninstall scripts (`uninstall.ps1`, `uninstall_context_menu.ps1`, `uninstall_startup.ps1`) and the setup file. Files from other publishers that come with the app (Python, Qt, Microsoft) keep their own signatures.
- **How releases are built:** every release is built by GitHub from the source code in this repository, using the public [release workflow](.github/workflows/release.yml). Nothing built on a personal computer is signed.
- **Team roles:**
  - Committers and reviewers: [Devyn Fidel](https://github.com/The-Osprey1)
  - Approvers: [Devyn Fidel](https://github.com/The-Osprey1)
- **Privacy:** the app sends nothing to other systems except the once-a-day version check described in [Privacy](#privacy), and it downloads an update only when you click **Download and install**.

## Privacy

- Your files, settings and history stay on your computer, in `%LOCALAPPDATA%\download-sorter-v3`. Nothing is sent to any cloud or outside service.
- Once a day Download Sorter asks GitHub which version is newest, so it can tell you about updates. Only the app's name and version are sent. You can turn this off in **Settings**.
- An update is downloaded only when you click **Download and install**, and only from this project's release page.
- No accounts, no ads, no tracking.

---

<div align="center">

Made by [Devyn Fidel](https://github.com/The-Osprey1) (2026) · [MIT License](LICENSE)

<sub>Sorty says thanks for keeping things tidy. 📁</sub>

</div>
