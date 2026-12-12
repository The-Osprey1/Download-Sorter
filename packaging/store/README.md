# Putting Download Sorter on the Microsoft Store

**Why:** Windows 11's Smart App Control blocks apps that aren't signed with a paid certificate, and it has no "Run anyway" button. The Microsoft Store signs an app for free when it accepts it, and Smart App Control trusts Store apps. So the Store copy installs on PCs where the normal installer is blocked.

**Why an .msix package and not the normal Setup .exe:** The Store accepts a Setup .exe only if it is already signed with a paid certificate. An .msix package (Microsoft's own app package format) is signed by the Store itself, so it costs nothing.

The Store copy is the same app, with three differences:

- The Store installs its updates, so the app doesn't check GitHub for updates.
- You remove it from **Settings › Apps › Installed apps**, so the app's own Uninstall button is turned off.
- Chrome, the Claude app, Explorer's right-click menu and "start at sign-in" run it through the Store shortcut (`%LOCALAPPDATA%\Microsoft\WindowsApps\DownloadSorter.exe`), which always points at the newest version.

Settings, rules and history are in the same place as the normal install (`%LOCALAPPDATA%\download-sorter-v3`), so moving between the two keeps everything.

---

## Steps that need your Microsoft account

### 1. Make a free developer account (about 10 minutes, then a review)

1. Go to https://storedeveloper.microsoft.com and choose **Individual developer**.
2. Sign in with your Microsoft account, then fill in your name, address and email.
3. Finish the identity check it asks for (usually a photo of an ID and a selfie).

Approval usually takes from a few hours to a few days. There is no fee for individual developers.

### 2. Reserve the name

In Partner Center (https://partner.microsoft.com/dashboard/apps-and-games/overview): **New product › MSIX or PWA app**, and enter **Download Sorter**. If it's taken, try "Download Sorter for Windows".

### 3. Copy three values into `packaging/store/identity.json`

In Partner Center: your app › **Product management › Product identity**. Copy these exactly (they are public, not secret):

| identity.json | Partner Center |
| --- | --- |
| `identity_name` | Package/Identity/Name |
| `publisher` | Package/Identity/Publisher (starts with `CN=`) |
| `publisher_display_name` | Package/Properties/PublisherDisplayName |

Commit that change. From then on every release build also makes `DownloadSorter-v<version>-store-x64.msix`, kept with the build (Actions › the release run › Artifacts › **DownloadSorter-store-package**).

To build it on your own PC instead:

```powershell
.\.venv\Scripts\python.exe build_release.py --stage app
.\.venv\Scripts\python.exe build_store_package.py
```

(`makeappx.exe` comes with the Windows SDK, which Visual Studio installs.)

### 4. Fill in the submission

**Packages:** upload the `.msix`.

**Properties**

- Category: **Utilities + tools** (subcategory: File managers).
- Privacy policy: https://github.com/The-Osprey1/Download-Sorter/blob/main/PRIVACY.md
- Website: https://github.com/The-Osprey1/Download-Sorter
- Support contact: https://github.com/The-Osprey1/Download-Sorter/issues

**Age ratings:** answer the questionnaire. The app has no chat between people, no purchases, no ads and collects no personal information, so it comes out as rated for everyone.

**Pricing and availability:** Free, all markets.

**Restricted capabilities.** The Store asks why the app needs two special permissions. Paste this:

> **runFullTrust:** Download Sorter is a desktop file organizer. It watches the user's Downloads folder (or folders they choose) and moves new files into folders they design, with Undo.
>
> **unvirtualizedResources:** Download Sorter's settings and a few per-user registry entries are read by other programs outside the package, so they must not be redirected into the package: the Chrome/Edge/Brave native messaging host registration (HKCU\Software\Google\Chrome\NativeMessagingHosts and the Edge/Brave equivalents) and its manifest file in %LOCALAPPDATA%\download-sorter-v3, the optional Explorer right-click menu ("Sort with Download Sorter"), and the optional "start at sign-in" entry. These are created only when the user turns those features on, and the app removes them when they're turned off. The settings folder is shared with the non-Store version so people who switch keep their rules.

**Store listing (English)**

- **Description:**

  > Download Sorter keeps your Downloads folder tidy on its own. A few seconds after a download finishes, it moves the file into the right folder: pictures with pictures, documents with documents, 3D models with 3D models, and each project in its own folder.
  >
  > Design your folders by dragging them where you want them. Teach it with an example: drop a file on a folder and it learns where that kind of file goes. Every move is shown in Activity and can be undone, and the app never deletes or replaces your files.
  >
  > Everything happens on your own PC. No account, no ads, no tracking. Free and open source.

- **Short description:** Puts every new download into the right folder, on its own, with Undo.

- **What's new in this version:** First Microsoft Store release of Download Sorter 4.

- **Features** (one per line):
  - Sorts new downloads into your folders automatically
  - Design your folders by dragging them
  - Teach it by example: drop a file on a folder
  - Projects keep everything for one job together
  - Every move can be undone; nothing is ever deleted
  - Optional Chrome extension sorts by the website a file came from
  - Runs on your PC: no account, no ads, no tracking

- **Search terms:** downloads, organizer, file sorter, tidy, folders, declutter, auto sort

- **Screenshots** (at least one, 1366×768 or larger): use the pictures in `docs/images/v4/` from the README, or take new ones of the Folders, Activity and Settings screens.

- **Logo:** the Store makes the small tiles from the package. For the Store page logo (300×300), use `DownloadSorter.ico` exported as a PNG.

**Notes for certification:** "Desktop file organizer. To test: open the app, finish the welcome steps, then save any file to the Downloads folder; it is moved into a folder within a few seconds and listed in Activity, where Undo moves it back."

### 5. Submit

Press **Submit to the Store**. Certification usually takes 1 to 3 business days. When it passes, Partner Center shows the Store link to send to testers.

---

## Try the Store copy on your own PC before submitting (optional)

1. Turn on **Settings › System › For developers › Developer Mode**.
2. Build the layout with a made-up identity and register it:

   ```powershell
   .\.venv\Scripts\python.exe build_release.py --stage app
   .\.venv\Scripts\python.exe build_store_package.py --test-identity --layout-only
   Add-AppxPackage -Register dist\store-layout\AppxManifest.xml
   ```

3. Start **Download Sorter** from the Start menu. Check that sorting, the Chrome extension, the right-click menu and "start at sign-in" work.
4. Remove it from **Settings › Apps › Installed apps** when done.

This test copy isn't signed, so it doesn't show what Smart App Control will do. Only the copy from the Store is signed.

---

## Also: ask Microsoft to review the normal installer (free)

This helps Microsoft Defender and SmartScreen learn the app is safe over time. It can't promise Smart App Control will stop blocking the normal installer, but it costs nothing.

1. Go to https://www.microsoft.com/wdsi/filesubmission and sign in with your Microsoft account.
2. Choose **Software developer**, product **Microsoft Defender Smartscreen**, then upload `DownloadSorter-Setup-v4.0.0-windows-x64.exe` from the release page.
3. Pick **Incorrectly detected as malware/malicious**, and in the comments write:
   > Download Sorter is a free, open-source Windows app that sorts the Downloads folder (https://github.com/The-Osprey1/Download-Sorter). Smart App Control and SmartScreen block the unsigned installer. Please review it.
4. Microsoft replies by email, usually within a few days.
