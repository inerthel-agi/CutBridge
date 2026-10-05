[CmdletBinding()]
param(
    # Empty = detect (CUTBRIDGE_VEGAS_APP, retail path, Steam libraries).
    [string]$VegasAppPath = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'VegasPath.ps1')
$projectRoot = Split-Path -Parent $PSScriptRoot
$compilerPath = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $compilerPath -PathType Leaf)) {
    throw 'The Windows .NET Framework 4.x C# compiler is missing. No dependency was installed.'
}
$VegasAppPath = Resolve-VegasAppPath -Requested $VegasAppPath
$apiPath = Join-Path $VegasAppPath 'ScriptPortal.Vegas.dll'
$sourcePaths = @(Get-ChildItem -LiteralPath (Join-Path $projectRoot 'vegas') -Filter '*.cs' -File |
    Where-Object { $_.Name -notlike '*Tests.cs' } | Sort-Object Name | Select-Object -ExpandProperty FullName)
if ($sourcePaths.Count -eq 0) { throw 'No VEGAS connector source files found.' }
$outputDirectory = Join-Path $projectRoot 'bin'
New-Item -ItemType Directory -Path $outputDirectory -Force | Out-Null
$outputPath = Join-Path $outputDirectory 'CutBridge.Vegas.dll'
$logoPath = Join-Path $projectRoot 'assets\cutbridge-mark.png'
# The path is quoted: a comma in it would otherwise end the resource file name (error CS1906).
$compilerArguments = @('/nologo', '/target:library', '/platform:x64', '/optimize+',
    "/out:$outputPath", "/reference:$apiPath", '/reference:System.Windows.Forms.dll',
    '/reference:System.Drawing.dll', '/reference:System.Web.Extensions.dll',
    ('/resource:"' + $logoPath + '",CutBridge.Logo.png')) + $sourcePaths
& $compilerPath @compilerArguments
if ($LASTEXITCODE -ne 0) { throw "VEGAS connector compilation failed with exit code $LASTEXITCODE." }
# csc output is not deterministic, so Install-Vegas.ps1 compares this digest of the inputs
# (connector sources, logo, VEGAS API assembly, compiler version) instead of the DLL hash.
$parts = @()
foreach ($path in $sourcePaths + @($logoPath, $apiPath)) {
    $parts += ((Split-Path -Leaf $path) + '=' + (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash)
}
$parts += ('csc=' + (Get-Item -LiteralPath $compilerPath).VersionInfo.FileVersion)
$sha = [System.Security.Cryptography.SHA256]::Create()
$digest = ([BitConverter]::ToString($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($parts -join "`n")))).Replace('-', '')
[System.IO.File]::WriteAllText((Join-Path $outputDirectory 'CutBridge.Vegas.sources.sha256'), $digest, [System.Text.UTF8Encoding]::new($false))
Write-Output "Built $outputPath"
