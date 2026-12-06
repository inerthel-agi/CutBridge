[CmdletBinding()]
param(
    # Clients to register. When omitted, every client found on PATH is used and missing ones
    # only produce a warning. When given, a missing client is an error. antigravity uses the agy CLI.
    [ValidateSet('codex', 'claude', 'gemini', 'antigravity')]
    [string[]]$Agents = @('codex', 'claude', 'gemini', 'antigravity'),
    [switch]$Apply,
    # Python interpreter to register. Empty = first python on PATH that is not the Microsoft
    # Store alias. Must be Python 3.10 or newer.
    [string]$PythonPath = ''
)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$serverPath = Join-Path $projectRoot 'cutbridge\__main__.py'
if (-not (Test-Path -LiteralPath $serverPath)) { throw 'CutBridge server source is missing.' }
$utf8 = [System.Text.UTF8Encoding]::new($false)

function Invoke-Native {
    # Runs a native command; its stderr or exit code never terminates the script.
    # Returns the exit code and stdout lines (decoded as UTF-8).
    param([string]$Command, [string[]]$Arguments)
    $previousPreference = $ErrorActionPreference
    $previousEncoding = $null
    $ErrorActionPreference = 'Continue'
    try {
        try { $previousEncoding = [Console]::OutputEncoding; [Console]::OutputEncoding = $utf8 } catch { $previousEncoding = $null }
        $output = & $Command @Arguments 2>$null
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
        if ($null -ne $previousEncoding) { try { [Console]::OutputEncoding = $previousEncoding } catch { $null = $_ } }
    }
    return [pscustomobject]@{ ExitCode = $code; Output = @($output) }
}

# Python: refuse the Microsoft Store alias (it fails to start from an MCP client), require 3.10+.
if ($PythonPath) {
    if (-not (Test-Path -LiteralPath $PythonPath -PathType Leaf)) { throw "-PythonPath does not exist: $PythonPath" }
    $pythonCandidates = @((Resolve-Path -LiteralPath $PythonPath).Path)
}
else {
    $pythonCandidates = @(Get-Command python -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
}
$pythonPath = $null
foreach ($candidate in $pythonCandidates) {
    if ($candidate -like '*\WindowsApps\*') { continue }
    $pythonPath = $candidate
    break
}
if (-not $pythonPath) {
    throw ('No usable Python found. python on PATH is missing or is the Microsoft Store alias (...\WindowsApps\python.exe). ' +
        'Install Python 3.10 or newer from python.org, or pass -PythonPath <full path to python.exe>.')
}
$versionCheck = Invoke-Native $pythonPath @('-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)')
if ($versionCheck.ExitCode -ne 0) {
    throw "$pythonPath is not Python 3.10 or newer (or does not run). Install a newer Python or pass -PythonPath."
}

$commands = @{
    codex = @('mcp', 'add', 'cutbridge', '--', $pythonPath, $serverPath)
    claude = @('mcp', 'add', '--transport', 'stdio', '--scope', 'project', 'cutbridge', '--', $pythonPath, $serverPath)
    gemini = @('mcp', 'add', '--transport', 'stdio', '--scope', 'project', 'cutbridge', $pythonPath, $serverPath)
    antigravity = @('mcp', 'add', 'cutbridge', '--', $pythonPath, $serverPath)
}
$cliNames = @{ codex = 'codex'; claude = 'claude'; gemini = 'gemini'; antigravity = 'agy' }
$explicitAgents = $PSBoundParameters.ContainsKey('Agents')
$found = [ordered]@{}
foreach ($agentName in $Agents) {
    $agentCommand = Get-Command $cliNames[$agentName] -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($agentCommand) { $found[$agentName] = $agentCommand; continue }
    if ($explicitAgents) { throw "$agentName was requested with -Agents but its CLI is not on PATH." }
    Write-Warning "$agentName CLI not found on PATH; skipped."
}
if ($found.Count -eq 0) {
    throw ('No MCP client CLI found. Looked for: ' + ($Agents -join ', ') +
        '. Install at least one (Codex, Claude Code, Gemini CLI or Antigravity with its agy CLI) and make sure it is on PATH.')
}

Push-Location $projectRoot
try {
    foreach ($agentName in $found.Keys) {
        $agentCommand = $found[$agentName]
        $arguments = $commands[$agentName]
        if (-not $Apply) {
            $displayArguments = $arguments | ForEach-Object { "'" + $_.Replace("'", "''") + "'" }
            Write-Output ($agentName + ' ' + ($displayArguments -join ' '))
            continue
        }
        $existingServer = $null
        if ($agentName -eq 'codex') {
            # "mcp get" writes to stderr and exits non-zero when the server is unknown; branch on the exit code only.
            $lookup = Invoke-Native $agentCommand.Source @('mcp', 'get', '--json', 'cutbridge')
            if ($lookup.ExitCode -eq 0) {
                $existingServer = ($lookup.Output -join [Environment]::NewLine | ConvertFrom-Json).transport
            }
        }
        else {
            $settingsPath = switch ($agentName) {
                'claude' { Join-Path $projectRoot '.mcp.json' }
                'gemini' { Join-Path $projectRoot '.gemini\settings.json' }
                # Where "agy mcp add" writes: the user's global Antigravity MCP config.
                default { Join-Path $env:USERPROFILE '.gemini\config\mcp_config.json' }
            }
            if (Test-Path -LiteralPath $settingsPath) {
                # Explicit UTF-8: Windows PowerShell 5.1 would read the file as ANSI and mangle accented paths.
                $existingServer = ([System.IO.File]::ReadAllText($settingsPath, $utf8) | ConvertFrom-Json).mcpServers.cutbridge
            }
        }
        if ($null -ne $existingServer) {
            $sameCommand = [string]::Equals([string]$existingServer.command, $pythonPath, [StringComparison]::OrdinalIgnoreCase)
            $storedArguments = @($existingServer.args)
            $sameArguments = $storedArguments.Count -eq 1 -and [string]::Equals([string]$storedArguments[0], $serverPath, [StringComparison]::OrdinalIgnoreCase)
            if (-not ($sameCommand -and $sameArguments)) {
                throw ("$agentName already has a different server named cutbridge. It was not replaced. Found: " +
                    "$($existingServer.command) $($storedArguments -join ' '). Expected: $pythonPath $serverPath")
            }
            Write-Output "$agentName already registered: cutbridge"
            continue
        }
        # Use each client's supported registration command; no authentication files are read.
        & $agentCommand.Source @arguments
        if ($LASTEXITCODE -ne 0) { throw "$agentName registration failed with exit code $LASTEXITCODE." }
        Write-Output "$agentName registered: cutbridge"
    }
}
finally { Pop-Location }

if (-not $Apply) {
    Write-Output 'Dry run only: nothing was registered. Re-run with -Apply to register.'
    return
}
# Same status the server reports. 0 = connector online, 2 = no VEGAS connector yet (expected before VEGAS is open).
$status = Invoke-Native $pythonPath @($serverPath, '--status')
if ($status.ExitCode -ne 0 -and $status.ExitCode -ne 2) {
    throw "Registered, but 'python $serverPath --status' failed with exit code $($status.ExitCode). The server may not start from a client."
}
Write-Output ('Server status check: ' + $(if ($status.ExitCode -eq 0) { 'connector online' } else { 'no VEGAS connector yet (open the CutBridge window in VEGAS)' }))
Write-Output "Python: $pythonPath"
Write-Output 'Scope: Claude Code and Gemini CLI entries are project-scoped (.mcp.json / .gemini\settings.json in this folder): start the client from'
Write-Output "  $projectRoot"
Write-Output '  Codex and Antigravity (~\.gemini\config\mcp_config.json) are registered for your user, so they work from any folder.'
Write-Output 'Next: restart the client, then ask it to call cutbridge_status.'
