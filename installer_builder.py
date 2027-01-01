"""Single-file Windows setup executable builder and icon generator for Download Sorter.

Provides:
- generate_app_icon: Generates the multi-size Windows .ico (the v4 logo) via Pillow.
- generate_wizard_images: Generates the logo pictures Inno Setup shows.
- find_csc_compiler: Locates the native Windows C# compiler csc.exe.
- find_iscc_compiler: Locates Inno Setup ISCC.exe if installed.
- build_csharp_installer: Compiles a standalone dark-themed WinForms setup executable embedding payload.zip.
- build_setup_exe: High-level orchestrator producing dist/DownloadSorter-Setup-v{VERSION}-windows-x64.exe.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from PIL import Image, ImageDraw

import about

REPO_ROOT = Path(__file__).resolve().parent

# Color palette derived from canonical suite_theme tokens
PALETTE_MINT_RGB = (105, 230, 173)     # ACCENTS["downloadSorter"] = #69E6AD
PALETTE_SLATE_RGB = (23, 27, 36)       # COLORS["surfaceRaised"] = #171B24
PALETTE_CANVAS_RGB = (11, 13, 18)      # COLORS["canvas"] = #0B0D12
PALETTE_TEXT_RGB = (237, 241, 248)     # COLORS["text"] = #EDF1F8
PALETTE_MUTED_RGB = (139, 148, 167)    # COLORS["textMuted"] = #8B94A7
PALETTE_FAINT_RGB = (101, 112, 132)    # COLORS["textFaint"] = #657084
PALETTE_BORDER_RGB = (42, 48, 59)      # COLORS["border"] = #2A303B
PALETTE_CRITICAL_RGB = (250, 113, 131) # COLORS["critical"] = #FA7183

ICO_SIZES = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def _draw_logo_image(size: int, *, small: bool = False) -> Image.Image:
    """Draw the v4 logo (``ui/logo.py``) on a transparent ``size`` x ``size`` square.

    The shapes are the ones in the app's opening animation: a mint folder with a
    dark inside and a mint arrow dropping into it. They are drawn four times larger
    and scaled down, so the edges stay smooth. ``small`` thickens the folder's rim
    and the arrow so they still read at 16 and 24 pixels.
    """
    ss = 4
    big = size * ss
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    mint = PALETTE_MINT_RGB + (255,)
    ink = PALETTE_SLATE_RGB + (255,)

    margin = big * 0.04
    scale = (big - 2 * margin) / 100.0
    cx = big / 2.0
    cy = big / 2.0 - 2.0 * scale

    def box(x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
        return (cx + x * scale, cy + y * scale, cx + (x + w) * scale, cy + (y + h) * scale)

    rim = 9.0 if small else 6.0
    draw.rounded_rectangle(box(-48, -36, 34, 14), radius=7 * scale, fill=mint)
    draw.rounded_rectangle(box(-50, -30, 100, 70), radius=14 * scale, fill=mint)
    draw.rounded_rectangle(box(-50 + rim, -30 + rim, 100 - 2 * rim, 70 - 2 * rim), radius=10 * scale, fill=ink)

    stem = 10.0 if small else 8.0
    head = 24.0 if small else 22.0
    draw.rectangle(box(-stem, -20, 2 * stem, 22), fill=mint)
    draw.polygon(
        [
            (cx - head * scale, cy + 0 * scale),
            (cx + head * scale, cy + 0 * scale),
            (cx, cy + 24 * scale),
        ],
        fill=mint,
    )
    return img.resize((size, size), Image.Resampling.LANCZOS)


def generate_app_icon(output_path: Path | str | None = None) -> Path:
    """Write the multi-size Windows .ico used by the installer, the app and its shortcuts.

    Sizes: 16, 24, 32, 48, 64, 128 and 256 pixels, each drawn for its own size.
    """
    out = Path(output_path) if output_path is not None else (REPO_ROOT / "DownloadSorter.ico")
    out.parent.mkdir(parents=True, exist_ok=True)

    sizes = sorted({w for w, _h in ICO_SIZES} | {24})
    layers = [_draw_logo_image(s, small=s <= 24) for s in sizes]
    largest = layers[-1]
    largest.save(out, format="ICO", sizes=[(s, s) for s in sizes], append_images=layers[:-1])
    return out


def generate_wizard_images(out_dir: Path | str | None = None) -> tuple[Path, Path]:
    """Write the two pictures Inno Setup shows: the logo on the left and top right.

    Returns ``(large, small)``. The large one fills the welcome and finish pages;
    the small one sits in the corner of every other page.
    """
    folder = Path(out_dir) if out_dir is not None else (REPO_ROOT / "packaging")
    folder.mkdir(parents=True, exist_ok=True)

    large = Image.new("RGB", (164, 314), PALETTE_CANVAS_RGB)
    logo = _draw_logo_image(112)
    large.paste(logo, ((164 - 112) // 2, 92), logo)
    large_path = folder / "wizard-large.bmp"
    large.save(large_path, format="BMP")

    small = Image.new("RGB", (55, 58), (255, 255, 255))
    logo_small = _draw_logo_image(48)
    small.paste(logo_small, (4, 5), logo_small)
    small_path = folder / "wizard-small.bmp"
    small.save(small_path, format="BMP")
    return large_path, small_path


def find_csc_compiler() -> Path | None:
    """Discover native Windows C# compiler csc.exe."""
    candidates = [
        Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        Path(r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe"),
    ]
    for c in candidates:
        if c.exists():
            return c

    # System PATH lookup
    csc_which = shutil.which("csc.exe") or shutil.which("csc")
    if csc_which:
        p = Path(csc_which)
        if p.exists():
            return p

    return None


def find_iscc_compiler() -> Path | None:
    """Check for Inno Setup compiler ISCC.exe in PATH and standard locations."""
    iscc_which = shutil.which("ISCC.exe") or shutil.which("iscc")
    if iscc_which:
        p = Path(iscc_which)
        if p.exists():
            return p

    standard_dirs = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 5" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ]
    for candidate in standard_dirs:
        if candidate.exists():
            return candidate

    return None


def _create_payload_zip(dist_dir: Path, zip_path: Path) -> Path:
    """Create payload.zip archive from directory."""
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for file in dist_dir.rglob("*"):
            if file.is_file():
                arcname = file.relative_to(dist_dir)
                zf.write(file, arcname)
    return zip_path


def _generate_csharp_source(version: str, author: str, credit: str, repo_url: str, app_name: str) -> str:
    """Generate C# WinForms single-file installer source code."""
    # Build C# source using string replacement to avoid f-string escaping conflicts
    source_template = r"""using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;
using Microsoft.Win32;

namespace DownloadSorterInstaller
{
    internal static class Program
    {
        private const string AppName = "__APP_NAME__";
        private const string AppVersion = "__APP_VERSION__";
        private const string PublisherName = "__PUBLISHER_NAME__";
        private const string RepoUrl = "__REPO_URL__";
        private const string CreditText = "__CREDIT_TEXT__";

        [STAThread]
        private static int Main(string[] args)
        {
            bool silent = false;
            bool update = false;
            bool noShortcuts = false;
            bool noRegistry = false;
            string customDir = null;

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i].Trim();
                // /S and /D= are the documented options; /SILENT, /VERYSILENT and
                // /DIR= are accepted too, for people used to Inno Setup installers.
                if (string.Equals(a, "/S", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(a, "-S", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(a, "/silent", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(a, "/verysilent", StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(a, "--silent", StringComparison.OrdinalIgnoreCase))
                {
                    silent = true;
                }
                else if (string.Equals(a, "/UPDATE", StringComparison.OrdinalIgnoreCase) ||
                         string.Equals(a, "--update", StringComparison.OrdinalIgnoreCase))
                {
                    // Started by the app's own updater: keep the user's shortcuts as
                    // they are, and open Download Sorter again afterwards.
                    update = true;
                    silent = true;
                }
                else if (string.Equals(a, "/NO-SHORTCUTS", StringComparison.OrdinalIgnoreCase) ||
                         string.Equals(a, "--no-shortcuts", StringComparison.OrdinalIgnoreCase) ||
                         string.Equals(a, "/noshortcuts", StringComparison.OrdinalIgnoreCase))
                {
                    noShortcuts = true;
                }
                else if (string.Equals(a, "/NO-REGISTRY", StringComparison.OrdinalIgnoreCase) ||
                         string.Equals(a, "--no-registry", StringComparison.OrdinalIgnoreCase) ||
                         string.Equals(a, "/noregistry", StringComparison.OrdinalIgnoreCase))
                {
                    // Copy the files only: no "Installed apps" entry. The entry is one per
                    // user, so a test (or a portable copy) that registered itself would
                    // replace the one of the copy that is really installed.
                    noRegistry = true;
                }
                else if (a.StartsWith("/D=", StringComparison.OrdinalIgnoreCase) ||
                         a.StartsWith("-D=", StringComparison.OrdinalIgnoreCase) ||
                         a.StartsWith("/dir=", StringComparison.OrdinalIgnoreCase))
                {
                    int eqIndex = a.IndexOf('=');
                    customDir = a.Substring(eqIndex + 1).Trim().Trim('"');
                }
                else if ((string.Equals(a, "/D", StringComparison.OrdinalIgnoreCase) ||
                          string.Equals(a, "-D", StringComparison.OrdinalIgnoreCase)) && i + 1 < args.Length)
                {
                    customDir = args[++i].Trim().Trim('"');
                }
            }

            string targetDir = !string.IsNullOrEmpty(customDir)
                ? Path.GetFullPath(customDir)
                : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "DownloadSorter");
            targetDir = OwnFolder(targetDir);

            if (silent)
            {
                try
                {
                    CheckFreeSpace(targetDir);
                    StopRunningApp(targetDir);
                    if (update)
                    {
                        string desktopDir = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                        bool hasDesktop = !noShortcuts && File.Exists(Path.Combine(desktopDir, "Download Sorter.lnk"));
                        string smPrograms = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.StartMenu), "Programs");
                        bool hasStartMenu = !noShortcuts && File.Exists(Path.Combine(smPrograms, "Download Sorter.lnk"));
                        PerformInstall(targetDir, hasDesktop, hasStartMenu, !noRegistry);
                        Relaunch(targetDir);
                    }
                    else
                    {
                        PerformInstall(targetDir, !noShortcuts, !noShortcuts, !noRegistry);
                    }
                    return 0;
                }
                catch (Exception ex)
                {
                    Console.Error.WriteLine(ex.ToString());
                    if (update && Environment.UserInteractive)
                    {
                        // The app closed for this: open it again, and say why it is not the new version.
                        Relaunch(targetDir);
                        MessageBox.Show(
                            "Download Sorter could not be updated.\n\n" + ex.Message +
                            "\n\nYou can get the installer from the download page and run it again. Your files and settings are unchanged.",
                            "Download Sorter", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    }
                    return 1;
                }
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            var form = new InstallerForm(targetDir);
            Application.Run(form);
            return form.ExitCode;
        }

        // ---- Closing a running copy before its files are replaced ----------
        // Windows will not overwrite a program that is running, and the background
        // sorter (tray) almost always is. Without this an update failed halfway and
        // left a mix of old and new files.

        public static void StopRunningApp(string targetDir)
        {
            string exe = Path.Combine(targetDir, "DownloadSorter.exe");
            if (FindRunning(targetDir).Count == 0)
            {
                return;
            }

            // 1. Ask nicely: the app closes the same way as its tray "Quit" item.
            if (File.Exists(exe))
            {
                try
                {
                    var psi = new ProcessStartInfo(exe, "--quit");
                    psi.UseShellExecute = false;
                    psi.CreateNoWindow = true;
                    using (Process asker = Process.Start(psi))
                    {
                        if (asker != null)
                        {
                            asker.WaitForExit(15000);
                        }
                    }
                }
                catch { }
            }

            // 2. Give each copy time to finish what it is doing. WaitForExit returns
            //    the moment the process is gone, so a clean quit costs no delay.
            DateTime deadline = DateTime.UtcNow.AddSeconds(10);
            while (DateTime.UtcNow < deadline)
            {
                List<Process> running = FindRunning(targetDir);
                if (running.Count == 0)
                {
                    return;
                }
                foreach (Process proc in running)
                {
                    try { proc.WaitForExit(3000); } catch { }
                }
            }

            // 3. Close whatever is still running from this folder, and wait for
            //    Windows to actually let go of it before any file is replaced.
            foreach (Process left in FindRunning(targetDir))
            {
                try
                {
                    left.Kill();
                    left.WaitForExit(3000);
                }
                catch { }
            }
        }

        private static List<Process> FindRunning(string targetDir)
        {
            var found = new List<Process>();
            string root = Path.GetFullPath(targetDir).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
            int self = Process.GetCurrentProcess().Id;
            foreach (Process proc in Process.GetProcesses())
            {
                if (proc.Id == self)
                {
                    continue;
                }
                try
                {
                    if (!proc.ProcessName.StartsWith("DownloadSorter", StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }
                    string path = proc.MainModule.FileName;
                    if (path != null && path.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                    {
                        found.Add(proc);
                    }
                }
                catch { }
            }
            return found;
        }

        private const int ExtractAttempts = 10;
        private const int RenameAsideFromAttempt = 5;

        private static FileStream CreateWithRetry(string destPath)
        {
            // A file can stay locked for a moment after its program exits (antivirus
            // scanning it, Explorer reading its icon, Windows releasing the image).
            // Ten tries with a doubling wait (50 ms .. 3.2 s, about 9 s in all) cover
            // that. From the fifth try on, the locked file is first renamed out of the
            // way: Windows lets a file that is in use be renamed even when it cannot
            // be overwritten or deleted, so the new file can take the name at once.
            int delayMs = 50;
            for (int attempt = 1; ; attempt++)
            {
                try
                {
                    return new FileStream(destPath, FileMode.Create, FileAccess.Write, FileShare.None);
                }
                catch (Exception ex)
                {
                    if (!(ex is IOException) && !(ex is UnauthorizedAccessException))
                    {
                        throw;
                    }
                    if (attempt >= ExtractAttempts)
                    {
                        throw new IOException(
                            "Download Sorter is still running, so its files could not be replaced. " +
                            "Right-click its icon near the clock, choose Quit, and run this installer again. (" +
                            Path.GetFileName(destPath) + ": " + ex.Message + ")");
                    }
                    if (attempt >= RenameAsideFromAttempt)
                    {
                        TryRenameAside(destPath);
                    }
                    System.Threading.Thread.Sleep(delayMs);
                    delayMs = Math.Min(delayMs * 2, 3200);
                }
            }
        }

        private static void TryRenameAside(string destPath)
        {
            try
            {
                if (File.Exists(destPath))
                {
                    File.Move(destPath, destPath + ".old_" + Guid.NewGuid().ToString("N"));
                }
            }
            catch { }
        }

        // The list of files Download Sorter put in its folder, kept beside the app. Updates
        // and the uninstaller remove only what is on it, never anything else in the folder.
        private const string ListName = "installed-files.txt";

        // Where to install when the chosen folder is somebody else's: a folder that already
        // holds other things (whatever its name is) and no Download Sorter gets a "DownloadSorter" folder inside it.
        public static string OwnFolder(string targetDir)
        {
            if (!Directory.Exists(targetDir) ||
                Directory.GetFileSystemEntries(targetDir).Length == 0 ||
                File.Exists(Path.Combine(targetDir, "DownloadSorter.exe")) ||
                File.Exists(Path.Combine(targetDir, ListName)) ||
                Array.Exists(Directory.GetFiles(targetDir, "DownloadSorter.exe.old_*"), IsRenamedAside) ||  // an update stopped halfway
                IsDefaultFolder(targetDir))
            {
                return targetDir;
            }
            return Path.Combine(targetDir, "DownloadSorter");
        }

        private static string RootPrefix(string targetDir)
        {
            return Path.GetFullPath(targetDir).TrimEnd('\\', '/') + Path.DirectorySeparatorChar;
        }

        private static bool IsDefaultFolder(string targetDir)
        {
            string standard = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "DownloadSorter");
            return string.Equals(RootPrefix(targetDir), RootPrefix(standard), StringComparison.OrdinalIgnoreCase);
        }

        // Full paths from the list an earlier setup wrote, or null when there is none.
        private static HashSet<string> ReadList(string targetDir)
        {
            string path = Path.Combine(targetDir, ListName);
            if (!File.Exists(path))
            {
                return null;
            }
            var found = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            string root = RootPrefix(targetDir);
            foreach (string line in File.ReadAllLines(path))
            {
                if (line.Trim().Length == 0) continue;
                try
                {
                    string full = Path.GetFullPath(Path.Combine(root, line.Trim()));
                    if (full.StartsWith(root, StringComparison.OrdinalIgnoreCase)) found.Add(full);
                }
                catch { }
            }
            return found;
        }

        private static void WriteList(string targetDir, IEnumerable<string> files)
        {
            string root = RootPrefix(targetDir);
            var lines = new List<string>();
            foreach (string file in files)
            {
                if (file.StartsWith(root, StringComparison.OrdinalIgnoreCase)) lines.Add(file.Substring(root.Length));
            }
            lines.Sort(StringComparer.OrdinalIgnoreCase);
            File.WriteAllLines(Path.Combine(targetDir, ListName), lines.ToArray());
        }

        private static string[] FilesBeforeLists(string targetDir)
        {
            string own = Path.GetFullPath(Path.Combine(targetDir, "_internal"));
            return IsDefaultFolder(targetDir) && Directory.Exists(own)
                ? Directory.GetFiles(own, "*", SearchOption.AllDirectories)
                : new string[0];
        }

        // Program files of an older version that this version no longer has. Only files the
        // older setup listed are removed. Versions before 5.0 kept no list: for those, only
        // the "_internal" folder of the standard install folder is cleaned, which nobody
        // else uses. Returns the old files that could not be removed yet.
        private static List<string> RemoveLeftovers(string targetDir, HashSet<string> written, HashSet<string> listed)
        {
            var left = new List<string>();
            var old = new List<string>();
            string own = Path.GetFullPath(Path.Combine(targetDir, "_internal"));
            old.AddRange(listed != null ? (IEnumerable<string>)listed : FilesBeforeLists(targetDir));
            var dirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string file in old)
            {
                if (written.Contains(Path.GetFullPath(file)) || !File.Exists(file) || IsRenamedAside(file))
                {
                    continue;  // renamed aside while in use: CleanupRenamedAside takes it next time
                }
                try
                {
                    File.SetAttributes(file, FileAttributes.Normal);
                    File.Delete(file);
                    string dir = Path.GetDirectoryName(file);
                    while (dir != null && dir.StartsWith(own, StringComparison.OrdinalIgnoreCase))
                    {
                        dirs.Add(dir);
                        dir = Path.GetDirectoryName(dir);
                    }
                }
                catch { left.Add(file); }  // in use: the next install takes it
            }
            var deepestFirst = new List<string>(dirs);
            deepestFirst.Sort((a, b) => b.Length.CompareTo(a.Length));
            foreach (string dir in deepestFirst)
            {
                try { Directory.Delete(dir, false); } catch { }  // only when nothing is inside
            }
            return left;
        }

        // "<name>.old_" and 32 hex digits: a file this setup renamed because it was in use.
        private static bool IsRenamedAside(string path)
        {
            string ext = Path.GetExtension(path);
            if (ext.Length != 37 || !ext.StartsWith(".old_", StringComparison.OrdinalIgnoreCase)) return false;
            for (int i = 5; i < ext.Length; i++)
            {
                if (!Uri.IsHexDigit(ext[i])) return false;
            }
            return true;
        }

        private static void CleanupRenamedAside(string targetDir)
        {
            // Leftovers of an earlier update. Any that are still in use stay until
            // the next install; they are never loaded by the app.
            try
            {
                foreach (string stale in Directory.GetFiles(targetDir, "*.old_*", SearchOption.AllDirectories))
                {
                    if (IsRenamedAside(stale))
                    {
                        try { File.Delete(stale); } catch { }
                    }
                }
            }
            catch { }
        }

        private static void Relaunch(string targetDir)
        {
            string exe = Path.Combine(targetDir, "DownloadSorter.exe");
            if (!File.Exists(exe))
            {
                return;
            }
            // One launch only: "--home" starts the background sorter and opens its
            // window. Starting two copies at the same moment let both become the
            // running instance, each watching the Downloads folder.
            try { Process.Start(exe, "--home"); } catch { }
        }

        private static Stream OpenPayload()
        {
            var asm = Assembly.GetExecutingAssembly();
            Stream s = null;
            foreach (string n in asm.GetManifestResourceNames())
            {
                if (n.EndsWith("payload.zip", StringComparison.OrdinalIgnoreCase))
                {
                    s = asm.GetManifestResourceStream(n);
                    break;
                }
            }
            if (s == null)
            {
                s = asm.GetManifestResourceStream("payload.zip");
            }
            if (s == null)
            {
                throw new FileNotFoundException("Embedded payload.zip resource not found.");
            }
            return s;
        }

        // Checked before the running app is closed and before the first file is replaced: a disk
        // that fills up halfway would leave a mix of old and new program files.
        public static void CheckFreeSpace(string targetDir)
        {
            long needed = 20L * 1024 * 1024;
            string root = Path.GetPathRoot(Path.GetFullPath(targetDir));
            using (Stream s = OpenPayload())
            {
                if (string.Equals(root, Path.GetPathRoot(Path.GetTempPath()), StringComparison.OrdinalIgnoreCase)) needed += s.Length;
                using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
                {
                    foreach (var entry in zip.Entries)
                    {
                        var old = new FileInfo(Path.Combine(targetDir, entry.FullName.Replace('/', Path.DirectorySeparatorChar)));
                        needed += Math.Max(0, entry.Length - (old.Exists ? old.Length : 0));
                    }
                }
            }
            long free;
            try { free = new DriveInfo(root).AvailableFreeSpace; }
            catch { return; }  // a network folder: Windows can't say
            if (free < needed)
            {
                throw new IOException(
                    "There is not enough free space on " + root + ". Free up at least " +
                    ((needed - free) / (1024 * 1024) + 1) + " MB and try again.");
            }
        }

        public static void PerformInstall(string targetDir, bool createDesktop, bool createStartMenu, bool registerUninstall = true)
        {
            if (!Directory.Exists(targetDir))
            {
                Directory.CreateDirectory(targetDir);
            }
            CleanupRenamedAside(targetDir);
            HashSet<string> listed = ReadList(targetDir);

            Stream s = OpenPayload();
            string tempZip = Path.Combine(Path.GetTempPath(), "DS_Payload_" + Guid.NewGuid().ToString("N") + ".zip");
            try
            {
                using (var fs = new FileStream(tempZip, FileMode.Create, FileAccess.Write, FileShare.None))
                {
                    byte[] buf = new byte[65536];
                    int r;
                    while ((r = s.Read(buf, 0, buf.Length)) > 0)
                    {
                        fs.Write(buf, 0, r);
                    }
                }

                var written = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                using (var zip = ZipFile.OpenRead(tempZip))
                {
                    // The list goes first, so an install that stops halfway can still be removed.
                    var planned = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                    if (listed != null) planned.UnionWith(listed);
                    else planned.UnionWith(FilesBeforeLists(targetDir));
                    planned.Add(Path.GetFullPath(Path.Combine(targetDir, ListName)));
                    foreach (var entry in zip.Entries)
                    {
                        if (string.IsNullOrEmpty(entry.Name)) continue;
                        planned.Add(Path.GetFullPath(Path.Combine(targetDir, entry.FullName.Replace('/', Path.DirectorySeparatorChar))));
                    }
                    WriteList(targetDir, planned);
                    foreach (var entry in zip.Entries)
                    {
                        if (string.IsNullOrEmpty(entry.Name))
                        {
                            continue;
                        }
                        string relPath = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        string destPath = Path.Combine(targetDir, relPath);
                        written.Add(Path.GetFullPath(destPath));
                        string destDir = Path.GetDirectoryName(destPath);
                        if (!string.IsNullOrEmpty(destDir) && !Directory.Exists(destDir))
                        {
                            Directory.CreateDirectory(destDir);
                        }
                        using (var es = entry.Open())
                        using (var df = CreateWithRetry(destPath))
                        {
                            byte[] b = new byte[65536];
                            int read;
                            while ((read = es.Read(b, 0, b.Length)) > 0)
                            {
                                df.Write(b, 0, read);
                            }
                        }
                    }
                }
                written.Add(Path.GetFullPath(Path.Combine(targetDir, ListName)));
                foreach (string file in RemoveLeftovers(targetDir, written, listed))
                {
                    written.Add(file);  // still on the list, for next time
                }
                WriteList(targetDir, written);
            }
            finally
            {
                try { if (File.Exists(tempZip)) File.Delete(tempZip); } catch { }
            }

            // Files renamed aside during this run are still in use by definition;
            // the next install removes them (CleanupRenamedAside above).
            CreateShortcuts(targetDir, createDesktop, createStartMenu);
            if (registerUninstall)
            {
                RegisterUninstall(targetDir);
                RemoveInnoEntryForSameFolder(targetDir);
            }
        }

        // A setup built with Inno Setup (installer.iss) lists the app under its own entry.
        // When that entry points at the folder this setup just filled, Settings > Apps would
        // show a second, out-of-date Download Sorter, so it is removed. Files are untouched.
        private static void RemoveInnoEntryForSameFolder(string targetDir)
        {
            const string innoKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\{E14A89E2-7634-4C3D-8824-A821946DF944}_is1";
            try
            {
                string location = null;
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(innoKey))
                {
                    if (key == null) return;
                    location = key.GetValue("InstallLocation") as string;
                }
                if (string.IsNullOrEmpty(location)) return;
                string a = Path.GetFullPath(location).TrimEnd('\\', '/');
                string b = Path.GetFullPath(targetDir).TrimEnd('\\', '/');
                if (string.Equals(a, b, StringComparison.OrdinalIgnoreCase))
                {
                    Registry.CurrentUser.DeleteSubKeyTree(innoKey, false);
                }
            }
            catch { }
        }

        private static void CreateShortcuts(string targetDir, bool desktop, bool startMenu)
        {
            try
            {
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                if (shellType == null) return;
                dynamic shell = Activator.CreateInstance(shellType);
                string exeTarget = Path.Combine(targetDir, "DownloadSorter.exe");

                if (desktop)
                {
                    try
                    {
                        string desktopDir = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
                        dynamic sc = shell.CreateShortcut(Path.Combine(desktopDir, "Download Sorter.lnk"));
                        sc.TargetPath = exeTarget;
                        sc.WorkingDirectory = targetDir;
                        if (File.Exists(exeTarget)) sc.IconLocation = exeTarget + ",0";
                        sc.Description = "Download Sorter - Local automated file organizer";
                        sc.Save();
                    }
                    catch { }
                }

                if (startMenu)
                {
                    try
                    {
                        string smPrograms = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.StartMenu), "Programs");
                        if (Directory.Exists(smPrograms))
                        {
                            dynamic sc = shell.CreateShortcut(Path.Combine(smPrograms, "Download Sorter.lnk"));
                            sc.TargetPath = exeTarget;
                            sc.WorkingDirectory = targetDir;
                            if (File.Exists(exeTarget)) sc.IconLocation = exeTarget + ",0";
                            sc.Description = "Download Sorter - Local automated file organizer";
                            sc.Save();
                        }
                    }
                    catch { }
                }
            }
            catch { }
        }

        private static void RegisterUninstall(string targetDir)
        {
            try
            {
                string keyPath = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\DownloadSorter";
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(keyPath))
                {
                    if (key != null)
                    {
                        key.SetValue("DisplayName", AppName);
                        key.SetValue("DisplayVersion", AppVersion);
                        key.SetValue("Publisher", PublisherName);
                        key.SetValue("InstallLocation", targetDir);
                        string exePath = Path.Combine(targetDir, "DownloadSorter.exe");
                        key.SetValue("DisplayIcon", exePath + ",0");
                        string uninstPs1 = Path.Combine(targetDir, "uninstall.ps1");
                        key.SetValue("UninstallString", "powershell.exe -ExecutionPolicy Bypass -File \"" + uninstPs1 + "\"");
                        key.SetValue("QuietUninstallString", "powershell.exe -ExecutionPolicy Bypass -File \"" + uninstPs1 + "\" -Silent");
                        key.SetValue("URLInfoAbout", RepoUrl);
                        key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                        key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                        try
                        {
                            long totalBytes = 0;
                            if (Directory.Exists(targetDir))
                            {
                                foreach (string f in Directory.GetFiles(targetDir, "*.*", SearchOption.AllDirectories))
                                {
                                    totalBytes += new FileInfo(f).Length;
                                }
                            }
                            key.SetValue("EstimatedSize", (int)(totalBytes / 1024), RegistryValueKind.DWord);
                        }
                        catch { }
                    }
                }
            }
            catch { }
        }

        internal class InstallerForm : Form
        {
            // A short four-page wizard: Welcome, Options, Installing, Done.
            private static readonly Color Bg = Color.FromArgb(28, 28, 30);
            private static readonly Color HeaderBg = Color.FromArgb(22, 22, 24);
            private static readonly Color Line = Color.FromArgb(44, 44, 46);
            private static readonly Color Ink = Color.FromArgb(245, 245, 247);
            private static readonly Color Muted = Color.FromArgb(152, 152, 157);
            private static readonly Color Accent = Color.FromArgb(10, 132, 255);
            private static readonly Color Good = Color.FromArgb(48, 209, 88);
            private static readonly Color Bad = Color.FromArgb(255, 69, 58);

            private readonly string _targetDir;
            public int ExitCode { get; private set; }

            private Label _lblStep;
            private Label _lblTitle;
            private Label _lblSub;
            private Panel[] _pages;
            private int _page;
            private Label _lblStatus;
            private ProgressBar _progressBar;
            private CheckBox _chkDesktop;
            private CheckBox _chkStartMenu;
            private CheckBox _chkLaunch;
            private Button _btnNext;
            private Button _btnBack;
            private Button _btnCancel;
            private bool _isFinished;

            public InstallerForm(string targetDir)
            {
                _targetDir = targetDir;
                ExitCode = 0;
                InitializeComponents();
                ShowPage(0);
            }

            private static Label MakeLabel(string text, float size, FontStyle style, Color color, int x, int y, int w, int h)
            {
                return new Label
                {
                    Text = text,
                    Font = new Font("Segoe UI", size, style),
                    ForeColor = color,
                    BackColor = Color.Transparent,
                    Location = new Point(x, y),
                    Size = new Size(w, h)
                };
            }

            private static CheckBox MakeCheck(string text, int y)
            {
                return new CheckBox
                {
                    Text = text,
                    Checked = true,
                    Location = new Point(28, y),
                    AutoSize = true,
                    ForeColor = Ink,
                    Font = new Font("Segoe UI", 10f, FontStyle.Regular)
                };
            }

            private static Button MakeButton(string text, int x, bool primary)
            {
                var b = new Button
                {
                    Text = text,
                    Location = new Point(x, 14),
                    Size = new Size(96, 34),
                    FlatStyle = FlatStyle.Flat,
                    BackColor = primary ? Accent : Color.FromArgb(44, 44, 46),
                    ForeColor = primary ? Color.White : Ink,
                    Font = new Font("Segoe UI", 9.5f, primary ? FontStyle.Bold : FontStyle.Regular),
                    Cursor = Cursors.Hand
                };
                b.FlatAppearance.BorderSize = 0;
                return b;
            }

            private Panel NewPage()
            {
                var p = new Panel
                {
                    Location = new Point(0, 96),
                    Size = new Size(560, 300),
                    BackColor = Bg,
                    Visible = false
                };
                this.Controls.Add(p);
                return p;
            }

            private void AddPoint(Panel page, int y, string title, string body)
            {
                var dot = MakeLabel("●", 9f, FontStyle.Regular, Accent, 28, y + 2, 18, 18);
                page.Controls.Add(dot);
                page.Controls.Add(MakeLabel(title, 10.5f, FontStyle.Bold, Ink, 50, y, 480, 22));
                page.Controls.Add(MakeLabel(body, 9.5f, FontStyle.Regular, Muted, 50, y + 22, 480, 22));
            }

            private void InitializeComponents()
            {
                this.Text = AppName + " Setup";
                this.ClientSize = new Size(560, 460);
                this.StartPosition = FormStartPosition.CenterScreen;
                this.FormBorderStyle = FormBorderStyle.FixedDialog;
                this.MaximizeBox = false;
                this.MinimizeBox = false;
                this.BackColor = Bg;
                this.ForeColor = Ink;
                this.Font = new Font("Segoe UI", 9.5f, FontStyle.Regular);
                try { this.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

                var header = new Panel { Location = new Point(0, 0), Size = new Size(560, 96), BackColor = HeaderBg };
                _lblStep = MakeLabel("", 8.5f, FontStyle.Bold, Accent, 28, 16, 500, 18);
                _lblTitle = MakeLabel("", 16f, FontStyle.Bold, Ink, 26, 34, 510, 32);
                _lblSub = MakeLabel("", 9.5f, FontStyle.Regular, Muted, 28, 66, 510, 22);
                header.Controls.Add(_lblStep);
                header.Controls.Add(_lblTitle);
                header.Controls.Add(_lblSub);
                this.Controls.Add(header);
                this.Controls.Add(new Panel { Location = new Point(0, 96), Size = new Size(560, 1), BackColor = Line });

                // Page 0: Welcome
                var welcome = NewPage();
                AddPoint(welcome, 22, "New downloads go to the right folder", "It watches your Downloads folder and files each new download for you.");
                AddPoint(welcome, 78, "Design your folders on one screen", "Make a folder, say what goes in it, and matching files move in.");
                AddPoint(welcome, 134, "Nothing is ever deleted", "Every move is recorded, so you can undo it at any time.");
                AddPoint(welcome, 190, "Private by design", "Everything happens on this PC. Your files never leave it.");
                welcome.Controls.Add(MakeLabel(CreditText, 8.5f, FontStyle.Italic, Color.FromArgb(99, 99, 102), 28, 256, 500, 20));

                // Page 1: Options
                var options = NewPage();
                options.Controls.Add(MakeLabel("Install to", 10f, FontStyle.Bold, Ink, 28, 22, 500, 22));
                options.Controls.Add(MakeLabel(_targetDir, 9f, FontStyle.Regular, Muted, 28, 46, 500, 36));
                options.Controls.Add(MakeLabel("Only for you. No administrator password is needed.", 9f, FontStyle.Regular, Muted, 28, 84, 500, 20));
                _chkDesktop = MakeCheck("Put a shortcut on the desktop", 128);
                _chkStartMenu = MakeCheck("Add it to the Start menu", 160);
                options.Controls.Add(_chkDesktop);
                options.Controls.Add(_chkStartMenu);

                // Page 2: Installing
                var installing = NewPage();
                _lblStatus = MakeLabel("Getting ready...", 10f, FontStyle.Regular, Ink, 28, 60, 500, 24);
                installing.Controls.Add(_lblStatus);
                _progressBar = new ProgressBar
                {
                    Location = new Point(28, 96),
                    Size = new Size(504, 10),
                    Style = ProgressBarStyle.Marquee,
                    MarqueeAnimationSpeed = 30
                };
                installing.Controls.Add(_progressBar);

                // Page 3: Done
                var done = NewPage();
                done.Controls.Add(MakeLabel("✔", 28f, FontStyle.Bold, Good, 26, 14, 60, 52));
                done.Controls.Add(MakeLabel("When it opens, Sorty shows you around in two short steps.", 10f, FontStyle.Regular, Ink, 28, 76, 500, 22));
                done.Controls.Add(MakeLabel("Then open the Folders screen to design your folders. Press + to make one.", 9.5f, FontStyle.Regular, Muted, 28, 100, 500, 22));
                done.Controls.Add(MakeLabel("It keeps running in the system tray, by the clock.", 9.5f, FontStyle.Regular, Muted, 28, 124, 500, 22));
                _chkLaunch = MakeCheck("Open Download Sorter now", 170);
                done.Controls.Add(_chkLaunch);

                _pages = new Panel[] { welcome, options, installing, done };

                var footer = new Panel { Location = new Point(0, 398), Size = new Size(560, 62), BackColor = HeaderBg };
                _btnCancel = MakeButton("Cancel", 20, false);
                _btnBack = MakeButton("Back", 336, false);
                _btnNext = MakeButton("Continue", 444, true);
                _btnCancel.Click += (s, e) => { ExitCode = 1; this.Close(); };
                _btnBack.Click += (s, e) => { if (_page > 0 && _page < 2) { ShowPage(_page - 1); } };
                _btnNext.Click += OnNextClick;
                footer.Controls.Add(_btnCancel);
                footer.Controls.Add(_btnBack);
                footer.Controls.Add(_btnNext);
                this.Controls.Add(footer);
                this.AcceptButton = _btnNext;
            }

            private void ShowPage(int index)
            {
                _page = index;
                for (int i = 0; i < _pages.Length; i++)
                {
                    _pages[i].Visible = i == index;
                }
                _btnBack.Visible = index == 1;
                _btnCancel.Visible = index < 2;
                _btnNext.Enabled = index != 2;
                if (index == 0)
                {
                    _lblStep.Text = "VERSION " + AppVersion;
                    _lblTitle.Text = "Welcome to " + AppName;
                    _lblSub.Text = "Your Downloads folder, kept tidy on its own.";
                    _btnNext.Text = "Continue";
                }
                else if (index == 1)
                {
                    _lblStep.Text = "STEP 1 OF 2";
                    _lblTitle.Text = "Choose your shortcuts";
                    _lblSub.Text = "You can change these later.";
                    _btnNext.Text = "Install";
                }
                else if (index == 2)
                {
                    _lblStep.Text = "STEP 2 OF 2";
                    _lblTitle.Text = "Installing...";
                    _lblSub.Text = "This takes a few seconds.";
                }
                else
                {
                    _lblStep.Text = "DONE";
                    _lblTitle.Text = "You're all set";
                    _lblSub.Text = AppName + " is installed.";
                    _btnNext.Text = "Finish";
                }
            }

            private void OnNextClick(object sender, EventArgs e)
            {
                if (_page == 0)
                {
                    ShowPage(1);
                    return;
                }
                if (_page == 1)
                {
                    RunInstall();
                    return;
                }
                if (_isFinished)
                {
                    if (_chkLaunch.Checked)
                    {
                        string exePath = Path.Combine(_targetDir, "DownloadSorter.exe");
                        if (File.Exists(exePath))
                        {
                            try
                            {
                                Process.Start(exePath, "--home");
                            }
                            catch { }
                        }
                    }
                    this.Close();
                }
            }

            private void RunInstall()
            {
                ShowPage(2);
                _lblStatus.Text = "Closing Download Sorter if it is running...";
                _lblStatus.ForeColor = Ink;
                Application.DoEvents();

                try
                {
                    CheckFreeSpace(_targetDir);
                    StopRunningApp(_targetDir);
                    _lblStatus.Text = "Copying files and adding shortcuts...";
                    Application.DoEvents();
                    PerformInstall(_targetDir, _chkDesktop.Checked, _chkStartMenu.Checked);
                    _isFinished = true;
                    ShowPage(3);
                }
                catch (Exception ex)
                {
                    _progressBar.Visible = false;
                    _lblTitle.Text = "Something went wrong";
                    _lblSub.Text = "Close anything that is using Download Sorter, then try again.";
                    _lblStatus.Text = "Setup could not finish: " + ex.Message;
                    _lblStatus.ForeColor = Bad;
                    _btnCancel.Visible = true;
                    _btnCancel.Text = "Close";
                    _btnBack.Visible = true;
                    _btnBack.Text = "Try again";
                    _btnBack.Click -= RetryClick;
                    _btnBack.Click += RetryClick;
                }
            }

            private void RetryClick(object sender, EventArgs e)
            {
                if (_page != 2)
                {
                    return;
                }
                _progressBar.Visible = true;
                _btnBack.Text = "Back";
                _btnBack.Click -= RetryClick;
                RunInstall();
            }
        }
    }
}
"""
    replacements = {
        "__APP_NAME__": app_name,
        "__APP_VERSION__": version,
        "__PUBLISHER_NAME__": author,
        "__REPO_URL__": repo_url,
        "__CREDIT_TEXT__": credit,
    }
    for placeholder, val in replacements.items():
        source_template = source_template.replace(placeholder, val)
    return source_template


def build_csharp_installer(
    output_exe: Path | str,
    dist_dir: Path | str,
    version: str | None = None,
    icon_path: Path | str | None = None,
) -> Path:
    """Compile a single-file Windows setup executable using csc.exe."""
    csc = find_csc_compiler()
    if not csc:
        raise RuntimeError("Native Windows C# compiler csc.exe was not found.")

    out_exe = Path(output_exe).resolve()
    out_exe.parent.mkdir(parents=True, exist_ok=True)
    dist = Path(dist_dir).resolve()
    if not dist.exists():
        raise FileNotFoundError(f"Distribution directory does not exist: {dist}")

    ver = version or getattr(about, "__version__", "2.8.0")
    author_str = getattr(about, "AUTHOR", "")
    credit_str = getattr(about, "CREDIT", "")
    repo_url_str = getattr(about, "REPO_URL", "")
    app_name_str = getattr(about, "APP_NAME", "Download Sorter")

    # Icon handling
    ico = Path(icon_path).resolve() if icon_path else (REPO_ROOT / "DownloadSorter.ico")
    if not ico.exists():
        ico = generate_app_icon(ico)

    temp_dir = Path(tempfile.mkdtemp(prefix="ds_installer_"))
    try:
        payload_zip = temp_dir / "payload.zip"
        _create_payload_zip(dist, payload_zip)

        cs_source_file = temp_dir / "Installer.cs"
        cs_code = _generate_csharp_source(
            version=ver,
            author=author_str,
            credit=credit_str,
            repo_url=repo_url_str,
            app_name=app_name_str,
        )
        cs_source_file.write_text(cs_code, encoding="utf-8")

        cmd = [
            str(csc),
            "/nologo",
            "/target:winexe",
            "/optimize+",
            f"/resource:{payload_zip},payload.zip",
            "/r:System.Windows.Forms.dll",
            "/r:System.Drawing.dll",
            "/r:System.IO.Compression.dll",
            "/r:System.IO.Compression.FileSystem.dll",
            "/r:Microsoft.CSharp.dll",
        ]
        if ico.exists():
            cmd.append(f"/win32icon:{ico}")
        cmd.extend([
            f"/out:{out_exe}",
            str(cs_source_file),
        ])

        res = subprocess.run(cmd, capture_output=True, text=True, cwd=str(temp_dir))
        if res.returncode != 0:
            raise RuntimeError(f"csc.exe compilation failed (code {res.returncode}):\n{res.stdout}\n{res.stderr}")

        if not out_exe.exists():
            raise FileNotFoundError(f"Setup executable was not produced at {out_exe}")

        return out_exe
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def build_setup_exe(
    dist_dir: Path | str | None = None,
    version: str | None = None,
    output_exe: Path | str | None = None,
    use_inno: bool = False,
) -> Path:
    """High-level builder producing DownloadSorter-Setup-v{VERSION}-windows-x64.exe.

    The single-file installer is always built unless ``use_inno`` is set, so the
    setup file (and its documented /S and /D= options) does not depend on
    whether Inno Setup happens to be installed on the build machine.
    """
    ver = version or getattr(about, "__version__", "2.8.0")
    dist = Path(dist_dir) if dist_dir else (REPO_ROOT / "dist" / "DownloadSorter")
    target_out_dir = dist.parent if dist.name == "DownloadSorter" else (REPO_ROOT / "dist")
    out = Path(output_exe) if output_exe else (target_out_dir / f"DownloadSorter-Setup-v{ver}-windows-x64.exe")

    # Ensure application icon is generated
    ico_path = REPO_ROOT / "DownloadSorter.ico"
    if not ico_path.exists():
        generate_app_icon(ico_path)
    large_bmp = REPO_ROOT / "packaging" / "wizard-large.bmp"
    small_bmp = REPO_ROOT / "packaging" / "wizard-small.bmp"
    if not (large_bmp.exists() and small_bmp.exists()):
        generate_wizard_images(large_bmp.parent)

    # Optional Inno Setup compilation if ISCC is available and installer.iss exists
    iscc = find_iscc_compiler() if use_inno else None
    iss_file = REPO_ROOT / "installer.iss"
    if iscc and iss_file.exists():
        try:
            cmd = [str(iscc), str(iss_file)]
            res = subprocess.run(cmd, capture_output=True, text=True, cwd=str(REPO_ROOT))
            if res.returncode == 0 and out.exists():
                return out
        except Exception:
            pass

    # Standard fallback: native Windows C# compiler
    return build_csharp_installer(
        output_exe=out,
        dist_dir=dist,
        version=ver,
        icon_path=ico_path,
    )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=f"{about.APP_NAME} Installer Builder")
    parser.add_argument("--icon-only", action="store_true", help="Generate application icon only")
    parser.add_argument("--version", "-V", action="store_true", help="Print version and credit")
    args = parser.parse_args()

    if args.version:
        print(f"{about.APP_NAME} Installer Builder v{about.__version__} - {about.CREDIT}")
        sys.exit(0)

    if args.icon_only:
        p = generate_app_icon()
        print(f"Generated application icon: {p}")
        sys.exit(0)

    setup_exe = build_setup_exe()
    print(f"Built setup executable: {setup_exe}")
