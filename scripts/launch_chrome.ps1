<#
.SYNOPSIS
    Launch a DEDICATED automation Chrome with the remote-debugging port
    enabled, so JobSprout can attach to it and pre-fill apply forms WITHOUT
    touching your everyday Chrome.

.DESCRIPTION
    A normal Chrome can only expose the debug port if it is started fresh with
    the flag — and forcing that on your MAIN browser means killing all your
    tabs (which felt like a crash). Instead this launches a SECOND Chrome
    instance with its own profile directory (default
    %LOCALAPPDATA%\JobSprout\ChromeDebug) plus the debug port. Your everyday
    browser is never closed or touched.

    The dedicated profile is persistent, so any sign-ins you do in the
    automation window (if a form ever needs one) are remembered next time.
    Most ATS application forms (Greenhouse / Lever / Ashby) need no login at
    all.

.PARAMETER Port
    Debug port to expose. Default 9222 (the port JobSprout looks for).

.PARAMETER UserDataDir
    Profile directory for the automation Chrome. Default a dedicated JobSprout
    folder — deliberately NOT your main "User Data".

.PARAMETER Force
    Close ONLY a previously-launched automation Chrome (matched by this profile
    dir) before relaunching. Your main Chrome is never matched, never touched.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\launch_chrome.ps1
    powershell -ExecutionPolicy Bypass -File scripts\launch_chrome.ps1 -Force
#>
param(
    [int]$Port = 9222,
    [string]$UserDataDir = "$env:LOCALAPPDATA\JobSprout\ChromeDebug",
    [switch]$Force
)

$ChromePaths = @(
    "C:\Program Files\Google\Chrome\Application\chrome.exe",
    "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
)
$Chrome = $ChromePaths | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Chrome) {
    throw "chrome.exe not found in standard locations. Set the path manually in this script."
}

# Dedicated profile dir (created on first run). Keeping it separate from your
# main "User Data" is what lets us avoid ever closing your everyday Chrome.
if (-not (Test-Path $UserDataDir)) {
    New-Item -ItemType Directory -Force -Path $UserDataDir | Out-Null
}

# With -Force, close ONLY a previously-launched automation Chrome, identified
# by this dedicated profile dir on its command line. Your main Chrome uses a
# different profile, so it never matches and is never stopped.
if ($Force) {
    $marker = [System.IO.Path]::GetFileName($UserDataDir.TrimEnd('\'))
    try {
        Get-CimInstance Win32_Process -Filter "Name = 'chrome.exe'" -ErrorAction Stop |
            Where-Object { $_.CommandLine -and $_.CommandLine -like "*--user-data-dir*$marker*" } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 1
    } catch {
        # Win32_Process query unavailable — fine; first launch has nothing to close.
    }
}

Write-Output "Launching a dedicated automation Chrome on debug port $Port (your main browser is untouched)..."
Start-Process -FilePath $Chrome -ArgumentList @(
    "--remote-debugging-port=$Port",
    "--user-data-dir=`"$UserDataDir`"",
    "--no-first-run",
    "--no-default-browser-check"
)
Write-Output "Automation Chrome started. JobSprout's Apply page will open pre-fill tabs here."
