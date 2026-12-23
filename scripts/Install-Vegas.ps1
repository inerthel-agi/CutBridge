[CmdletBinding(SupportsShouldProcess = $true)]
param(
    # Empty = detect (CUTBRIDGE_VEGAS_APP, retail path, Steam libraries).
    [string]$VegasAppPath = '',
    # Remove this clone's CutBridge files from the extension folder instead of installing.
    # Combine with -WhatIf for a dry run.
    [switch]$Uninstall,
    # Install the existing bin\ output without rebuilding (it must come from Build-Vegas.ps1).
    [switch]$SkipBuild,
    # Empty = <Documents>\Vegas Application Extensions. Mostly useful for tests.
    [string]$ExtensionDirectory = '',
    # Override the guard when CutBridge.home points to another existing clone.
    [switch]$Force
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot

# Accounts other than you, SYSTEM, Administrators and CREATOR OWNER that an allow entry lets write, delete or change
# permissions in Path (generic write and full rights of inherit-only entries included).
function Get-ForeignWriters([string]$Path) {
    $trusted = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0')
    $mask = [int64]([Security.AccessControl.FileSystemRights]'WriteData, AppendData, Delete, ChangePermissions, TakeOwnership') -bor 0x40000000 -bor 0x10000000
    (Get-Acl -LiteralPath $Path).Access | Where-Object { $_.AccessControlType -eq 'Allow' -and (([int64]$_.FileSystemRights) -band $mask) } | ForEach-Object {
        $sid = try { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value } catch { $_.IdentityReference.Value }
        if ($trusted -notcontains $sid) { $_.IdentityReference.Value }
    } | Sort-Object -Unique
}
. (Join-Path $PSScriptRoot 'VegasPath.ps1')
$utf8 = [System.Text.UTF8Encoding]::new($false)
# Official extension search path, resolved through the Windows known-folder API.
# https://help.magix-hub.com/video/vegas/22/en/content/topics/external/vegasscriptfaq.html
if (-not $ExtensionDirectory) {
    $ExtensionDirectory = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Vegas Application Extensions'
}
$destinationPath = Join-Path $ExtensionDirectory 'CutBridge.Vegas.dll'
$installedDigestPath = Join-Path $ExtensionDirectory 'CutBridge.Vegas.sources.sha256'
$mailboxPath = Join-Path $projectRoot 'work\bridge'
$mailboxSettingPath = Join-Path $ExtensionDirectory 'CutBridge.home'

function Assert-FileNotInUse([string]$Path) {
    # VEGAS keeps the loaded connector open; opening it exclusively proves it can be replaced.
    try {
        $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
        $stream.Dispose()
    }
    catch [System.IO.IOException] {
        throw ((Split-Path -Leaf $Path) + ' is in use. Close VEGAS and retry. Nothing was changed.')
    }
}
function Write-AtomicText([string]$Path, [string]$Text) {
    $temporaryPath = $Path + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    try {
        [System.IO.File]::WriteAllText($temporaryPath, $Text, $utf8)
        if (Test-Path -LiteralPath $Path) { [System.IO.File]::Replace($temporaryPath, $Path, [NullString]::Value) }
        else { [System.IO.File]::Move($temporaryPath, $Path) }
    }
    finally {
        if (Test-Path -LiteralPath $temporaryPath) { Remove-Item -LiteralPath $temporaryPath }
    }
}
function Read-Text([string]$Path) {
    if (Test-Path -LiteralPath $Path -PathType Leaf) { return [System.IO.File]::ReadAllText($Path, $utf8).Trim() }
    return $null
}
function Read-InstalledDigest([string]$Path) {
    $text = Read-Text $Path
    if (-not $text) { return @{ Sources = $null; Dll = $null } }
    $lines = @($text -split "`r?`n")
    $sources = $lines[0].Trim()
    $dll = $null
    if ($lines.Count -ge 2 -and $lines[1].Trim() -match '^dll=([0-9A-Fa-f]{64})$') { $dll = $Matches[1].ToUpperInvariant() }
    return @{ Sources = $sources; Dll = $dll }
}
function Try-FileSha256([string]$Path) {
    try { return Get-FileSha256 $Path }
    catch [System.IO.IOException] { return $null }
}
function Normalize-PathText([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return '' }
    try { return [System.IO.Path]::GetFullPath($Path).TrimEnd('\', '/') }
    catch { return $Path.Trim().TrimEnd('\', '/') }
}
function Test-SamePath([string]$First, [string]$Second) {
    return [string]::Equals((Normalize-PathText $First), (Normalize-PathText $Second), [System.StringComparison]::OrdinalIgnoreCase)
}
function Test-LocalPathExists([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return $false }
    $trimmed = $Path.Trim()
    # Never trigger network probes for UNC or device paths; treat them as existing so -Force is required.
    if ($trimmed.StartsWith('\\') -or $trimmed.StartsWith('//')) { return $true }
    try { return (Test-Path -LiteralPath $trimmed) }
    catch { return $false }
}

$installedHome = Read-Text $mailboxSettingPath
if ($Uninstall) {
    if ($installedHome -and -not (Test-SamePath $installedHome $mailboxPath)) {
        if (Test-LocalPathExists $installedHome) {
            if (-not $Force) {
                throw "The installed extension points to another CutBridge clone ($installedHome). Uninstall from there, or pass -Force to remove it anyway. Nothing was removed."
            }
            Write-Warning "Removing extension installed for another CutBridge clone ($installedHome) because -Force was set."
        }
        else {
            Write-Output "Note: CutBridge.home points to $installedHome, which no longer exists; removing extension files."
        }
    }
    $targets = @($destinationPath, $installedDigestPath, $mailboxSettingPath) | Where-Object { Test-Path -LiteralPath $_ }
    if ($targets.Count -eq 0) { Write-Output "Nothing to remove in $ExtensionDirectory"; return }
    if ((Test-Path -LiteralPath $destinationPath) -and $PSCmdlet.ShouldProcess($destinationPath, 'Check that VEGAS is closed')) {
        Assert-FileNotInUse $destinationPath
    }
    foreach ($target in $targets) {
        if ($PSCmdlet.ShouldProcess($target, 'Remove')) { Remove-Item -LiteralPath $target; Write-Output "Removed $target" }
    }
    Write-Output 'Kept: work\ (mailbox, connector backups), bin\ and the MCP client registrations.'
    Write-Output 'Client entries: codex mcp remove cutbridge; claude mcp remove cutbridge -s project; gemini mcp remove cutbridge -s project.'
    return
}

if ($installedHome -and -not (Test-SamePath $installedHome $mailboxPath)) {
    if (Test-LocalPathExists $installedHome) {
        if (-not $Force) {
            throw "The installed extension points to another CutBridge clone ($installedHome). Uninstall from there first, or pass -Force to switch VEGAS to this clone. Nothing was changed."
        }
        Write-Warning "Switching CutBridge from another clone ($installedHome) to $mailboxPath because -Force was set."
    }
    else {
        Write-Output "Note: CutBridge.home points to $installedHome, which no longer exists; updating it to $mailboxPath."
    }
}

if (-not $SkipBuild) {
    & (Join-Path $PSScriptRoot 'Build-Vegas.ps1') -VegasAppPath (Resolve-VegasAppPath -Requested $VegasAppPath)
}
$assemblyPath = Join-Path $projectRoot 'bin\CutBridge.Vegas.dll'
$newDigest = Read-Text (Join-Path $projectRoot 'bin\CutBridge.Vegas.sources.sha256')
if (-not (Test-Path -LiteralPath $assemblyPath) -or -not $newDigest) {
    throw 'bin\CutBridge.Vegas.dll or its .sources.sha256 is missing. Run scripts\Build-Vegas.ps1 first.'
}
New-Item -ItemType Directory -Path $ExtensionDirectory -Force | Out-Null
$backupPath = $null
if (Test-Path -LiteralPath $destinationPath) {
    # The compiler output differs from build to build, so compare the build-input digest,
    # the recorded hash of the installed DLL itself (to catch corruption or replacement), and CutBridge.home.
    $installed = Read-InstalledDigest $installedDigestPath
    $currentDllHash = if ($installed.Sources -eq $newDigest -and $installed.Dll -and (Test-SamePath (Read-Text $mailboxSettingPath) $mailboxPath)) {
        Try-FileSha256 $destinationPath
    } else { $null }
    if ($currentDllHash -and $currentDllHash -eq $installed.Dll) {
        New-Item -ItemType Directory -Path $mailboxPath -Force | Out-Null
        Write-Output "Already installed: $destinationPath"
        return
    }
    Assert-FileNotInUse $destinationPath
    $backupDirectory = Join-Path $projectRoot 'work'
    New-Item -ItemType Directory -Path $backupDirectory -Force | Out-Null
    $backupPath = Join-Path $backupDirectory ('connector-backup-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfff') + 'Z.dll')
    Copy-Item -LiteralPath $destinationPath -Destination $backupPath
    # Keep the five most recent backups; older ones only accumulate. Names without a UTC time come from early versions: they are
    # the oldest, whatever their letters (sorted by name alone, five of them deleted the backup just made).
    Get-ChildItem -LiteralPath $backupDirectory -Filter 'connector-backup-*.dll' -File |
        Sort-Object { $_.Name -match '^connector-backup-\d{8}T\d{9}Z\.dll$' }, Name -Descending | Select-Object -Skip 5 | Remove-Item
}
$temporaryPath = $destinationPath + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
$installedDllHash = $null
try {
    Copy-Item -LiteralPath $assemblyPath -Destination $temporaryPath
    $installedDllHash = Get-FileSha256 $assemblyPath
    if ($installedDllHash -ne (Get-FileSha256 $temporaryPath)) {
        throw 'Copied connector hash does not match the build.'
    }
    if (Test-Path -LiteralPath $destinationPath) { [System.IO.File]::Replace($temporaryPath, $destinationPath, [NullString]::Value) }
    else { [System.IO.File]::Move($temporaryPath, $destinationPath) }
}
catch {
    $hint = if ($backupPath) { " The previous connector is saved at $backupPath." } else { '' }
    throw ("Installing the connector failed: $($_.Exception.Message)$hint")
}
finally {
    if (Test-Path -LiteralPath $temporaryPath) { Remove-Item -LiteralPath $temporaryPath }
}
New-Item -ItemType Directory -Path $mailboxPath -Force | Out-Null
# Whoever can write the mailbox drives VEGAS (requests are not authenticated), and whoever can write the extension folder or
# this project replaces code that runs with your rights. Warn (never change ACLs) for any other account allowed to write.
foreach ($guarded in @($mailboxPath, $ExtensionDirectory, $projectRoot)) {
    try {
        $writers = @(Get-ForeignWriters $guarded)
        if ($writers.Count -gt 0) {
            Write-Warning ("Other accounts can modify $guarded (" + ($writers -join ', ') + "). They could drive VEGAS or replace the code it runs with your rights. Make the folder private to your account (see SECURITY.md).")
        }
    }
    catch { Write-Verbose "Permission check of $guarded skipped: $($_.Exception.Message)" }
}
Write-AtomicText $installedDigestPath ($newDigest + "`ndll=" + $installedDllHash)
Write-AtomicText $mailboxSettingPath $mailboxPath
Write-Output "Installed $destinationPath"
if ($backupPath) { Write-Output "Previous connector saved at $backupPath" }
Write-Output "Shared mailbox: $mailboxPath"
Write-Output 'Next: start or restart VEGAS, then open Tools > Extensions > CutBridge (in a VEGAS in another language the menu is translated; the entry is named CutBridge).'
Write-Output 'If the menu entry is missing, run scripts\Start-Vegas.ps1 instead.'
Write-Output "The window footer shows the mailbox path; it must match: $mailboxPath"
Write-Output 'Then run: python -m cutbridge --status   (it should report the same home).'
Write-Output 'Reinstall after every VEGAS update. Built and tested against VEGAS 23.0.0.302.'
