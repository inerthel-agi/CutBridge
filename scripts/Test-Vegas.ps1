[CmdletBinding()]
param(
    # Empty = detect (CUTBRIDGE_VEGAS_APP, retail path, Steam libraries).
    [string]$VegasAppPath = '',
    # Run only the checks that need no VEGAS installation (Protocol, Session, Rules and Forecast);
    # the mailbox checks are reported as SKIPPED.
    [switch]$OfflineOnly
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'VegasPath.ps1')
$projectRoot = Split-Path -Parent $PSScriptRoot
$compilerPath = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compilerPath -PathType Leaf)) { throw 'The Windows .NET Framework 4.x C# compiler is missing.' }
$apiPath = $null
if (-not $OfflineOnly) {
    $apiDirectory = Resolve-VegasAppPath -Requested $VegasAppPath -Optional
    if ($apiDirectory) { $apiPath = Join-Path $apiDirectory 'ScriptPortal.Vegas.dll' }
}
$testDirectory = Join-Path $projectRoot 'work\connector-tests'
New-Item -ItemType Directory -Path $testDirectory -Force | Out-Null
$results = [ordered]@{}

$protocolSource = Join-Path $projectRoot 'vegas\Protocol.cs'
$protocolTests = Join-Path $projectRoot 'vegas\ProtocolTests.cs'
$protocolExecutable = Join-Path $testDirectory 'ProtocolTests.exe'
& $compilerPath /nologo /target:exe /platform:x64 /reference:System.Web.Extensions.dll "/out:$protocolExecutable" $protocolSource $protocolTests
if ($LASTEXITCODE -ne 0) { throw 'Protocol test harness compilation failed.' }
& $protocolExecutable
if ($LASTEXITCODE -ne 0) { throw 'Protocol checks failed.' }
$results['Protocol'] = 'PASS'

$sessionExecutable = Join-Path $testDirectory 'AgentSessionsTests.exe'
$sessionSources = @('Protocol.cs', 'AgentSessions.cs', 'SvgIcons.cs', 'AgentSessionsTests.cs') |
    ForEach-Object { Join-Path $projectRoot ('vegas\' + $_) }
& $compilerPath /nologo /target:exe /platform:x64 /reference:System.Web.Extensions.dll /reference:System.Drawing.dll "/out:$sessionExecutable" @sessionSources
if ($LASTEXITCODE -ne 0) { throw 'Session test harness compilation failed.' }
& $sessionExecutable
if ($LASTEXITCODE -ne 0) { throw 'Session checks failed.' }
$results['Session'] = 'PASS'

# Pure output/keyframe/path/culture rules: no VEGAS DLL, so -OfflineOnly runs them too.
$rulesExecutable = Join-Path $testDirectory 'OutputRulesTests.exe'
$rulesSources = @('OutputRules.cs', 'OutputRulesTests.cs') | ForEach-Object { Join-Path $projectRoot ('vegas\' + $_) }
& $compilerPath /nologo /target:exe /platform:x64 "/out:$rulesExecutable" @rulesSources
if ($LASTEXITCODE -ne 0) { throw 'Rules test harness compilation failed.' }
& $rulesExecutable
if ($LASTEXITCODE -ne 0) { throw 'Rules checks failed.' }
$results['Rules'] = 'PASS'

# The vegas_batch forecast: plain values and the same step rules as the edits, no VEGAS DLL.
$previewExecutable = Join-Path $testDirectory 'PreviewTests.exe'
$previewSources = @('OutputRules.cs', 'Protocol.cs', 'StepRules.cs', 'Preview.cs', 'PreviewTests.cs') | ForEach-Object { Join-Path $projectRoot ('vegas\' + $_) }
& $compilerPath /nologo /target:exe /platform:x64 /reference:System.Web.Extensions.dll "/out:$previewExecutable" @previewSources
if ($LASTEXITCODE -ne 0) { throw 'Forecast test harness compilation failed.' }
& $previewExecutable
if ($LASTEXITCODE -ne 0) { throw 'Forecast checks failed.' }
$results['Forecast'] = 'PASS'

# Sequence protection: the policy over the forecast, the canonical steps hash and the binding store (no VEGAS DLL).
$protectionExecutable = Join-Path $testDirectory 'ProtectionTests.exe'
$protectionSources = @('OutputRules.cs', 'Protocol.cs', 'StepRules.cs', 'Preview.cs', 'Protection.cs', 'ProtectionTests.cs') | ForEach-Object { Join-Path $projectRoot ('vegas\' + $_) }
& $compilerPath /nologo /target:exe /platform:x64 /reference:System.Web.Extensions.dll "/out:$protectionExecutable" @protectionSources
if ($LASTEXITCODE -ne 0) { throw 'Protection test harness compilation failed.' }
& $protectionExecutable
if ($LASTEXITCODE -ne 0) { throw 'Protection checks failed.' }
$results['Protection'] = 'PASS'

if (-not $apiPath) {
    $results['Mailbox'] = 'SKIPPED'
    $reason = if ($OfflineOnly) { '-OfflineOnly requested' } else { 'ScriptPortal.Vegas.dll not found' }
    Write-Output "SKIPPED: mailbox checks ($reason)"
}
else {
    # A request exactly as the Python server writes it (Bridge.submit + write_json), already
    # expired, so the .NET side must recognise the filename and reject it without VEGAS.
    $fixtureDirectory = Join-Path ([System.IO.Path]::GetTempPath()) ('cutbridge-fixture-' + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $fixtureDirectory | Out-Null
    try {
        $fixturePath = $null
        $pythonCandidates = @(Get-Command python -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
        $pythonPath = $null
        foreach ($candidate in $pythonCandidates) {
            if ($candidate -like '*\WindowsApps\*') { continue }
            $pythonPath = $candidate
            break
        }
        if ($pythonPath) {
            $generator = @'
import sys, uuid
from datetime import timedelta
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cutbridge.bridge import write_json, timestamp, utc_now
job_id = uuid.uuid4().hex
now = utc_now()
request = {"id": job_id, "created_utc": timestamp(now - timedelta(seconds=240)),
           "expires_utc": timestamp(now - timedelta(seconds=120)), "action": "get_project", "params": {}}
target = Path(sys.argv[2]) / (job_id + ".json")
write_json(target, request, replace=False)
print(target)
'@
            $previousPreference = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                $fixtureOutput = $generator | & $pythonPath - $projectRoot $fixtureDirectory
                $fixtureCode = $LASTEXITCODE
            }
            catch {
                $fixtureOutput = $null
                $fixtureCode = 1
            }
            finally {
                $ErrorActionPreference = $previousPreference
            }
            if ($fixtureCode -eq 0 -and $fixtureOutput) {
                $candidatePath = [string]($fixtureOutput | Select-Object -Last 1)
                if ($candidatePath -and (Test-Path -LiteralPath $candidatePath -PathType Leaf)) { $fixturePath = $candidatePath }
            }
        }
        if (-not $fixturePath) { Write-Output 'NOTE: Python fixture not generated; the .NET filename check is not exercised.' }
        $mailboxExecutable = Join-Path $testDirectory 'MailboxTests.exe'
        $mailboxSources = @('Actions.cs', 'OutputRules.cs', 'StepRules.cs', 'Preview.cs', 'Protection.cs', 'Bridge.cs', 'Protocol.cs', 'MailboxTests.cs') |
            ForEach-Object { Join-Path $projectRoot ('vegas\' + $_) }
        & $compilerPath /nologo /target:exe /platform:x64 /main:CutBridge.VegasConnector.MailboxTests "/reference:$apiPath" /reference:System.Web.Extensions.dll "/out:$mailboxExecutable" @mailboxSources
        if ($LASTEXITCODE -ne 0) { throw 'Mailbox test harness compilation failed.' }
        $mailboxArguments = @($apiPath)
        if ($fixturePath) { $mailboxArguments += $fixturePath }
        & $mailboxExecutable @mailboxArguments
        if ($LASTEXITCODE -ne 0) { throw 'Mailbox checks failed.' }
        $results['Mailbox'] = if ($fixturePath) { 'PASS' } else { 'INCOMPLETE' }
    }
    finally { Remove-Item -LiteralPath $fixtureDirectory -Recurse -Force -ErrorAction SilentlyContinue }
}
# Review panel state and typed answers: parsing, bounds, staleness, the answer gate and write-once files (no VEGAS DLL).
$panelExecutable = Join-Path $testDirectory 'PanelStateTests.exe'
$panelSources = @('PanelState.cs', 'PanelStateTests.cs') | ForEach-Object { Join-Path $projectRoot ('vegas\' + $_) }
& $compilerPath /nologo /target:exe /platform:x64 /reference:System.Web.Extensions.dll "/out:$panelExecutable" @panelSources
if ($LASTEXITCODE -ne 0) { throw 'Panel state test harness compilation failed.' }
& $panelExecutable
if ($LASTEXITCODE -ne 0) { throw 'Panel state checks failed.' }
$results['PanelState'] = 'PASS'
$summary = ($results.Keys | ForEach-Object { "$_ $($results[$_])" }) -join ', '
Write-Output "RESULT: $summary (simulated connector tests, not run inside VEGAS)"
if ($results['Mailbox'] -eq 'SKIPPED' -and -not $OfflineOnly) {
    Write-Error 'Mailbox checks need ScriptPortal.Vegas.dll. Supply -VegasAppPath, or use -OfflineOnly to accept the skip.'
    exit 1
}
if ($results['Mailbox'] -eq 'INCOMPLETE') {
    Write-Error 'Mailbox checks did not exercise the Python request fixture (no usable Python on PATH, or fixture generation failed). Install Python 3.10+ (not the Microsoft Store WindowsApps alias).'
    exit 1
}
