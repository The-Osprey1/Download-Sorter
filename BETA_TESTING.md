# Beta testing Download Sorter

Thanks for helping test Download Sorter before more people use it. This page covers what to install, what to try, what's already known, and how to tell us what you found. Everything here takes about 15 minutes, plus a week of normal use.

## Before you start

- **You need Windows 10 or 11.**
- **Nothing is deleted.** Download Sorter only moves files, every move can be undone, and exact copies go to a `Duplicates` folder instead of being removed. Still, it's a beta. If your Downloads folder holds something you can't lose, back it up first.
- **Your files stay on your PC.** The only thing Download Sorter sends over the internet is a once-a-day question to GitHub about which version is newest. See [Privacy](README.md#privacy).

## 1. Install

1. Download `DownloadSorter-Setup-v<version>-windows-x64.exe` from the [latest release](https://github.com/The-Osprey1/Download-Sorter/releases/latest).
2. Run it. Windows will probably show a blue **"Windows protected your PC"** screen: click **More info**, then **Run anyway**. ([Why this happens](README.md#windows-protected-your-pc).)
3. Go through the two welcome steps.

## 2. Things to try

Tick these off as you go. You don't have to do them all, and anything that surprises you is worth reporting.

**First day**

- [ ] The two welcome steps made sense. Nothing already in Downloads moved until you said so.
- [ ] On **Folders**, the list on the left shows exactly the folders really in your Downloads.
- [ ] Download a PDF, a picture and a zip from your browser. Each one was filed a few seconds after it finished.
- [ ] Download something large (a few hundred MB). It wasn't moved while it was still downloading.
- [ ] The note after a sort, **Ctrl+Z**, or **Undo** in **Activity** put the files back where they were.
- [ ] Type part of a file name in the Folders search box. It showed where that file was sorted, and clicking it opened the folder.
- [ ] Turn **Sorting** off in the top bar, download a file, then turn it back on.

**During the week**

- [ ] Use your PC as normal. Did any file end up somewhere you didn't expect? Use **Move to…** in **Activity** to fix it and say whether it should always go there.
- [ ] Press **+** on Folders and make a folder for one kind of file, or a project for one word. Did new downloads go there?
- [ ] Make, rename or remove a folder in File Explorer. Did the Folders list follow within a second or two?
- [ ] Press **Check my folders**. Did its suggestions make sense? Tick one, apply it, then **Undo**.
- [ ] Restart your PC. Did Download Sorter start again by itself (if you chose that in Settings)?
- [ ] If a new version comes out during the test: did the update work, and were your folders and rules kept?

**If you have time**

- [ ] 3D printing: download a 3MF from MakerWorld or Printables while your slicer is open with it. Did Tidy say it was waiting for the slicer, and did the file move once the slicer closed?
- [ ] Other places: add a folder outside Downloads under **Other places** on Folders and check that the files you chose go there.
- [ ] Chrome extension (optional): Settings › **Chrome** shows how to add it.
- [ ] Uninstall from Windows Settings › Apps. Your sorted files should stay where they are, and only one Download Sorter should be listed before you uninstall.

## 3. Tell us what you found

- **Something broke or went to the wrong place:** open a [bug report](https://github.com/The-Osprey1/Download-Sorter/issues/new?template=bug_report.yml). If you can, attach `%LOCALAPPDATA%\download-sorter-v3\sorter_v3.log` after looking it over (it contains file names).
- **Everything else** (first impressions, wording, what you liked): use the [beta feedback form](https://github.com/The-Osprey1/Download-Sorter/issues/new?template=beta_feedback.yml). Short answers are fine.
- **No GitHub account?** Send the same details to whoever invited you to the beta.

**Please check what you paste.** Logs and error messages can include file and folder names. Replace anything private with something like `file.pdf` before posting.

## Where to find things

| What | Where |
|:---|:---|
| Version | `DownloadSorter-cli.exe --version`, or the title of the window |
| Log | `%LOCALAPPDATA%\download-sorter-v3\sorter_v3.log` |
| Settings and rules | `%LOCALAPPDATA%\download-sorter-v3\config.json` |
| Undo history | `%LOCALAPPDATA%\download-sorter-v3\state.db` (use Undo; don't edit this) |

## Known issues

- **Windows SmartScreen and some antivirus programs warn about the installer** (Norton, for example, may say `WS.Reputation.1`). Download Sorter isn't code-signed yet, and new apps from small developers have no "reputation" with these programs. You can check that your download is the published one with [checksums](README.md#windows-protected-your-pc). Details and status: [Code signing policy](README.md#code-signing-policy).
- **Windows 11 Smart App Control blocks unsigned apps completely.** Unlike SmartScreen, Smart App Control has no **Run anyway** button and blocks unsigned executables and library files as they load. Until Download Sorter is signed, the only way to run it when Smart App Control is active is to turn Smart App Control off in Windows Security ([details](README.md#smart-app-control)). Details and status: [Code signing policy](README.md#code-signing-policy).
- **The tray icon may be hidden** under the **^** arrow next to the clock. Drag it onto the taskbar to keep it visible.
- **Files that are open in another program wait.** A file another program has open stays in Downloads until it's closed. That's on purpose.
- **Windows Storage Sense** can be set to delete old files in Downloads, including sorted ones. Turn it off for Downloads if you don't want that.

## Stopping the test

- **Pause:** turn **Sorting** off in the top bar, or use **Pause / Resume** on the tray icon. Nothing moves until you turn it back on.
- **Put files back:** pick a change in **Activity** and press **Undo**, as many times as needed. Each Undo puts back one change.
- **Uninstall:** Windows Settings → Apps → Installed apps → Download Sorter → Uninstall. Your sorted files stay where they are. It asks whether to also delete your rules and history.
