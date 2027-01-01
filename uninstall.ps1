<#
.SYNOPSIS
    Complete uninstallation script for Download Sorter.
.DESCRIPTION
    1. Stops running Download Sorter processes (tray, watch, quick switcher).
    2. Removes the Windows Scheduled Task (logon startup).
    3. Removes Explorer context menus from HKCU.
    4. Optionally purges user data in %LOCALAPPDATA%\download-sorter-v3
       (and %LOCALAPPDATA%\download-sorter, left by version 2).
#>

param(
    [Alias("purge", "p")]
    [switch]$PurgeUserData,

    [Alias("keep", "k")]
    [switch]$KeepUserData,

    [Alias("y", "yes", "s", "quiet")]
    [switch]$Silent
)

$ErrorActionPreference = "SilentlyContinue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host "=======================================================" -ForegroundColor Cyan
Write-Host "       Download Sorter - Clean Uninstaller" -ForegroundColor Cyan
Write-Host "=======================================================" -ForegroundColor Cyan
Write-Host ""

# 1. Stop running processes
Write-Host "[*] Stopping running processes..." -ForegroundColor Yellow
$killed = 0
Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -match "pythonw?\.exe" -and ($_.CommandLine -match "tray\.py" -or $_.CommandLine -match "watch\.py" -or $_.CommandLine -match "download-sorter" -or $_.CommandLine -match "Download-Sorter")) -or
    ($_.Name -eq "DownloadSorter.exe") -or
    ($_.Name -eq "DownloadSorter-cli.exe")
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    $killed++
}
if ($killed -gt 0) {
    Write-Host "[OK] Stopped $killed process(es)." -ForegroundColor Green
} else {
    Write-Host "[OK] No active sorter processes were running." -ForegroundColor Gray
}

# 2. Remove scheduled task
Write-Host "[*] Removing Windows Scheduled Task..." -ForegroundColor Yellow
$startupUninstaller = Join-Path $root "uninstall_startup.ps1"
if (Test-Path -LiteralPath $startupUninstaller) {
    & powershell.exe -ExecutionPolicy Bypass -File $startupUninstaller | Out-Null
} else {
    Unregister-ScheduledTask -TaskName "DownloadSorter" -Confirm:$false -ErrorAction SilentlyContinue
}
# The welcome wizard and the Home dashboard register startup through the
# per-user Run key instead of a scheduled task; remove that too.
Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "DownloadSorter" -ErrorAction SilentlyContinue
Write-Host "[OK] Startup entries removed." -ForegroundColor Green

# 3. Remove context menus
Write-Host "[*] Removing Explorer context menus..." -ForegroundColor Yellow
$menuUninstaller = Join-Path $root "uninstall_context_menu.ps1"
if (Test-Path -LiteralPath $menuUninstaller) {
    & powershell.exe -ExecutionPolicy Bypass -File $menuUninstaller | Out-Null
}
Write-Host "[OK] Context menus removed from HKCU." -ForegroundColor Green

# 4. Handle user AppData
# Version 3 keeps its rules, settings and history in download-sorter-v3; a
# download-sorter folder is left over from version 2.
foreach ($appDataDir in @((Join-Path $env:LOCALAPPDATA "download-sorter-v3"), (Join-Path $env:LOCALAPPDATA "download-sorter"))) {
if (Test-Path -LiteralPath $appDataDir) {
    $shouldPurge = $false
    if ($PurgeUserData) {
        $shouldPurge = $true
    } elseif (-not $KeepUserData -and -not $Silent) {
        $reply = Read-Host "Do you want to delete personal rule configs and history in $appDataDir? [y/N]"
        if ($reply -match "^[yY]") { $shouldPurge = $true }
    }

    if ($shouldPurge) {
        Write-Host "[*] Removing personal data at $appDataDir..." -ForegroundColor Yellow
        # Older programs open several picked files from "Open window files", and may have
        # saved work there. A second name of a file kept elsewhere is a hard link; anything
        # else could be the only copy, so then that folder stays.
        $picked = Join-Path $appDataDir "Open window files"
        $saved = @(Get-ChildItem -LiteralPath $picked -Directory -Force -ErrorAction SilentlyContinue |
            Get-ChildItem -Recurse -File -Force -ErrorAction SilentlyContinue | Where-Object { $_.LinkType -ne "HardLink" })
        $stays = @()
        if ($saved.Count -gt 0) {
            $stays += "Open window files"
            Write-Host "[INFO] Kept $picked because files were saved there." -ForegroundColor Yellow
        }
        # Second copies put aside when two folders were combined. They are the person's files.
        $copies = Join-Path $appDataDir "Kept copies"
        if (@(Get-ChildItem -LiteralPath $copies -Recurse -File -Force -ErrorAction SilentlyContinue).Count -gt 0) {
            $stays += "Kept copies"
            Write-Host "[INFO] Kept $copies. Those are your own files: delete that folder yourself if you don't need them." -ForegroundColor Yellow
        }
        if ($stays.Count -gt 0) {
            foreach ($item in @(Get-ChildItem -LiteralPath $appDataDir -Force | Where-Object { $stays -notcontains $_.Name })) {
                Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction SilentlyContinue
            }
        } else {
            Remove-Item -LiteralPath $appDataDir -Recurse -Force -ErrorAction SilentlyContinue
        }
        Write-Host "[OK] Settings and history deleted." -ForegroundColor Green
    } else {
        Write-Host "[INFO] Preserved personal data at $appDataDir." -ForegroundColor Gray
    }
}
}

# 5. Remove the installed program itself (only for a copy installed by the
#    single-file setup, which registers itself under this Uninstall key).
#    A source checkout or portable folder is never deleted.
$uninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\DownloadSorter"
$installLocation = (Get-ItemProperty -Path $uninstallKey -ErrorAction SilentlyContinue).InstallLocation
$isInstalledCopy = $false
if ($installLocation) {
    $registered = [System.IO.Path]::GetFullPath($installLocation).TrimEnd('\')
    $current = [System.IO.Path]::GetFullPath($root).TrimEnd('\')
    $isInstalledCopy = ($registered -ieq $current) -and (Test-Path -LiteralPath (Join-Path $root "DownloadSorter.exe"))
}
if ($isInstalledCopy) {
    Write-Host "[*] Removing shortcuts and the Installed Apps entry..." -ForegroundColor Yellow
    $desktopLink = Join-Path ([Environment]::GetFolderPath("DesktopDirectory")) "Download Sorter.lnk"
    $startLink = Join-Path ([Environment]::GetFolderPath("StartMenu")) "Programs\Download Sorter.lnk"
    Remove-Item -Path $desktopLink, $startLink -Force -ErrorAction SilentlyContinue
    Remove-Item -Path $uninstallKey -Recurse -Force -ErrorAction SilentlyContinue

    # Only the files the setup put here are removed, from the list it keeps beside the
    # app. Anything else in this folder is the person's own and stays, with the folder.
    $rootFull = [System.IO.Path]::GetFullPath($root).TrimEnd('\', '/')
    $inside = $rootFull + [System.IO.Path]::DirectorySeparatorChar
    $listPath = Join-Path $rootFull "installed-files.txt"
    if (Test-Path -LiteralPath $listPath) {
        $names = @(Get-Content -LiteralPath $listPath -Encoding UTF8)
    } else {
        $names = @("DownloadSorter.exe", "DownloadSorter-cli.exe", "uninstall.ps1", "uninstall.bat", "uninstall_startup.ps1", "uninstall_context_menu.ps1")
    }
    $files = @()
    foreach ($name in $names) {
        if (-not "$name".Trim()) { continue }
        $full = [System.IO.Path]::GetFullPath((Join-Path $rootFull "$name".Trim()))
        if ($full.StartsWith($inside, [System.StringComparison]::OrdinalIgnoreCase)) { $files += $full }
    }
    # Program files an update renamed because they were in use.
    foreach ($folder in @($files | ForEach-Object { Split-Path -Parent $_ } | Sort-Object -Unique)) {
        Get-ChildItem -LiteralPath $folder -File -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '\.old_[0-9a-fA-F]{32}$' } | ForEach-Object { $files += $_.FullName }
    }

    # This script lives inside the folder being removed, so a short-lived background
    # script in the temp folder does it once this one has exited.
    Write-Host "[*] Removing program files from $root..." -ForegroundColor Yellow
    $temp = [System.IO.Path]::GetTempPath()
    $mark = [System.Guid]::NewGuid().ToString("N")
    $todo = Join-Path $temp "DownloadSorter-uninstall-$mark.txt"
    $worker = Join-Path $temp "DownloadSorter-uninstall-$mark.ps1"
    [System.IO.File]::WriteAllLines($todo, [string[]](@($rootFull) + $files))
    $steps = @'
param([string]$Todo)
$ErrorActionPreference = "SilentlyContinue"
Start-Sleep -Seconds 3
$lines = [System.IO.File]::ReadAllLines($Todo)
$root = $lines[0]
$dirs = @{ $root = $true }
foreach ($file in ($lines | Select-Object -Skip 1)) {
    Remove-Item -LiteralPath $file -Force
    $dir = [System.IO.Path]::GetDirectoryName($file)
    while ($dir -and $dir.Length -gt $root.Length) { $dirs[$dir] = $true; $dir = [System.IO.Path]::GetDirectoryName($dir) }
}
# Deepest first, and only when nothing is left inside.
foreach ($dir in ($dirs.Keys | Sort-Object -Property Length -Descending)) {
    try { [System.IO.Directory]::Delete($dir, $false) } catch { }
}
Remove-Item -LiteralPath $Todo, $MyInvocation.MyCommand.Path -Force
'@
    [System.IO.File]::WriteAllText($worker, $steps)
    $psArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$worker`" -Todo `"$todo`""
    Start-Process -FilePath "powershell.exe" -ArgumentList $psArgs -WindowStyle Hidden -WorkingDirectory $temp
}

Write-Host ""
Write-Host "=======================================================" -ForegroundColor Green
Write-Host "  Download Sorter has been completely uninstalled." -ForegroundColor Green
Write-Host "=======================================================" -ForegroundColor Green
