# Shared helper, dot-sourced by the other scripts: . (Join-Path $PSScriptRoot 'VegasPath.ps1')
# Locates the VEGAS Pro 23 "App" folder (the one that holds ScriptPortal.Vegas.dll).

function Get-SteamLibraryPaths {
    # Steam library roots from libraryfolders.vdf, plus the Steam install folder itself.
    param([string]$SteamRoot)
    $roots = @()
    if ($SteamRoot) { $roots += $SteamRoot }
    $vdfPath = if ($SteamRoot) { Join-Path $SteamRoot 'steamapps\libraryfolders.vdf' } else { $null }
    if ($vdfPath -and (Test-Path -LiteralPath $vdfPath -PathType Leaf)) {
        $text = [System.IO.File]::ReadAllText($vdfPath, [System.Text.Encoding]::UTF8)
        foreach ($match in [regex]::Matches($text, '"path"\s+"([^"]+)"')) {
            # VDF doubles each backslash ("D:\\Games\\Steam" means D:\Games\Steam).
            $roots += $match.Groups[1].Value.Replace('\\', '\')
        }
    }
    return @($roots | Select-Object -Unique)
}

function Get-SteamRoots {
    $steam = @()
    try {
        $registered = (Get-ItemProperty -Path 'HKCU:\Software\Valve\Steam' -ErrorAction Stop).SteamPath
        if ($registered) { $steam += ([string]$registered).Replace('/', '\') }
    }
    catch { $null = $_ }
    $x86 = [Environment]::GetEnvironmentVariable('ProgramFiles(x86)')
    if ($x86) { $steam += (Join-Path $x86 'Steam') }
    $all = @()
    foreach ($root in ($steam | Select-Object -Unique)) { $all += Get-SteamLibraryPaths -SteamRoot $root }
    return @($all | Select-Object -Unique)
}

# SHA-256 of a file as upper-case hex, like Get-FileHash. .NET directly: Windows PowerShell started from PowerShell 7
# inherits PSModulePath and can fail to autoload Microsoft.PowerShell.Utility ("Get-FileHash is not recognized").
function Get-FileSha256 {
    param([Parameter(Mandatory = $true)][string]$Path)
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try { return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace('-', '') }
        finally { $sha.Dispose() }
    }
    finally { $stream.Dispose() }
}

function Resolve-VegasAppPath {
    # Order: -VegasAppPath, CUTBRIDGE_VEGAS_APP, retail install, Steam libraries.
    # The first folder containing ScriptPortal.Vegas.dll wins. With -Optional, returns $null
    # instead of throwing when nothing matches.
    param([string]$Requested, [switch]$Optional)
    if ($Requested -and -not (Test-Path -LiteralPath (Join-Path $Requested 'ScriptPortal.Vegas.dll') -PathType Leaf)) {
        throw "ScriptPortal.Vegas.dll not found in -VegasAppPath: $Requested"
    }
    $candidates = @()
    if ($Requested) { $candidates += $Requested }
    if ($env:CUTBRIDGE_VEGAS_APP) { $candidates += $env:CUTBRIDGE_VEGAS_APP }
    # Retail path is taken from the README and has not been verified on a retail install.
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'VEGAS\VEGAS Pro 23.0') }
    foreach ($library in (Get-SteamRoots)) {
        $candidates += (Join-Path $library 'steamapps\common\VEGAS Pro 23 Steam Edition\App')
    }
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath (Join-Path $candidate 'ScriptPortal.Vegas.dll') -PathType Leaf) { return $candidate }
    }
    if ($Optional) { return $null }
    $tried = ($candidates | ForEach-Object { '  ' + $_ }) -join [Environment]::NewLine
    throw ('VEGAS scripting API (ScriptPortal.Vegas.dll) not found. Pass -VegasAppPath or set CUTBRIDGE_VEGAS_APP to the VEGAS "App" folder. Paths tried:' +
        [Environment]::NewLine + $tried)
}
