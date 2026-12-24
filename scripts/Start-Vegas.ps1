[CmdletBinding()]
param(
    # Empty = detect (CUTBRIDGE_VEGAS_APP, retail path, Steam libraries).
    [string]$VegasAppPath = '',
    # Seconds to wait for the VEGAS process and a fresh CutBridge heartbeat; 0 = do not wait.
    [int]$WaitSeconds = 90,
    # Pass the bootstrap script on the VEGAS command line (connectors before 1.5.0). Steam then asks the user to confirm it.
    [switch]$ViaScript
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'VegasPath.ps1')
if (Get-Process -Name 'vegas230' -ErrorAction SilentlyContinue) {
    throw 'VEGAS is already running. Open Tools > Extensions > CutBridge in that instance.'
}
$VegasAppPath = Resolve-VegasAppPath -Requested $VegasAppPath
$steamLauncherPath = Join-Path $VegasAppPath 'launch_vegas230.exe'
$executablePath = if (Test-Path -LiteralPath $steamLauncherPath) { $steamLauncherPath } else { Join-Path $VegasAppPath 'vegas230.exe' }
if (-not (Test-Path -LiteralPath $executablePath)) { throw "VEGAS executable not found: $executablePath" }
$bootstrapPath = Join-Path $PSScriptRoot 'Start-CutBridge.cs'
$projectRoot = Split-Path -Parent $PSScriptRoot
$mailbox = $env:CUTBRIDGE_HOME
if (-not $mailbox) {
    $homeFile = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Vegas Application Extensions\CutBridge.home'
    if (Test-Path -LiteralPath $homeFile) { $mailbox = [System.IO.File]::ReadAllText($homeFile, [System.Text.UTF8Encoding]::new($false)).Trim() }
}
if (-not $mailbox) { $mailbox = Join-Path $projectRoot 'work\bridge' }
# A heartbeat written before this launch (a VEGAS that was just closed or killed) must not count as fresh.
$launchedUtc = [DateTime]::UtcNow
# This opens the requested editor and its connector as an interactive application.
# Steam may need to be running for the Steam edition's license check.
if ($ViaScript) {
    Start-Process -FilePath $executablePath -WorkingDirectory $VegasAppPath -ArgumentList @('/SCRIPT', ('"' + $bootstrapPath + '"')) -WindowStyle Normal
}
else {
    # The installed extension opens its panel once for this file, then deletes it (vegas/Module.cs).
    New-Item -ItemType Directory -Path $mailbox -Force | Out-Null
    [System.IO.File]::WriteAllText((Join-Path $mailbox 'open-panel.request'), '')
    Start-Process -FilePath $executablePath -WorkingDirectory $VegasAppPath -WindowStyle Normal
}
if ($WaitSeconds -le 0) { Write-Output 'VEGAS launch requested (not waiting).'; return }
# The Steam launcher exits quickly (its exit code is not meaningful), so watch the VEGAS
# process and the connector heartbeat instead.
$heartbeatPath = Join-Path $mailbox 'heartbeat.json'
$deadline = [DateTime]::UtcNow.AddSeconds($WaitSeconds)
$running = $false
$fresh = $false
while ([DateTime]::UtcNow -lt $deadline) {
    $running = [bool](Get-Process -Name 'vegas230' -ErrorAction SilentlyContinue)
    $fresh = (Test-Path -LiteralPath $heartbeatPath) -and ((Get-Item -LiteralPath $heartbeatPath).LastWriteTimeUtc -gt $launchedUtc)
    if ($running -and $fresh) { break }
    Start-Sleep -Seconds 2
}
if ($running -and $fresh) { Write-Output "VEGAS is running and the CutBridge connector is online. Mailbox: $mailbox" }
elseif ($running) { throw "VEGAS is running but no fresh heartbeat appeared in $WaitSeconds s. Mailbox checked: $heartbeatPath. Check the CutBridge window and the mailbox path in its footer; with a connector older than 1.5.0, close VEGAS and use -ViaScript." }
else { throw "No vegas230 process seen within $WaitSeconds s. Check Steam and the VEGAS license, then retry." }
