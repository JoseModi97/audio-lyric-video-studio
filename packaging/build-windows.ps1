#Requires -Version 7
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Python,
    [Parameter(Mandatory)] [string] $WixDll,
    [Parameter(Mandatory)] [string] $WixUiDll,
    [Parameter(Mandatory)] [string] $FfmpegDirectory,
    [Parameter(Mandatory)] [string] $ModelDirectory,
    [ValidatePattern('^\d+\.\d+\.\d+$')] [string] $ProductVersion = '0.1.3',
    [string] $OutputDirectory
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pythonExecutable = (Get-Command -Name $Python -CommandType Application).Source
$wixAssembly = (Resolve-Path -LiteralPath $WixDll).Path
$wixUiAssembly = (Resolve-Path -LiteralPath $WixUiDll).Path
$ffmpegPath = (Resolve-Path -LiteralPath $FfmpegDirectory).Path
$modelPath = (Resolve-Path -LiteralPath $ModelDirectory).Path
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $root 'release'
}
$release = New-Item -ItemType Directory -Path $OutputDirectory -Force
$buildName = [Guid]::NewGuid().ToString('N').Substring(0, 10)
$build = New-Item -ItemType Directory -Path (Join-Path $root ".packaging-cache/build/$buildName") -Force
$packageInputs = Join-Path $build.FullName 'inputs'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $build.FullName 'pyinstaller-cache'
$env:HF_HOME = Join-Path $build.FullName 'huggingface-cache'
$env:HF_HUB_OFFLINE = '1'
$env:HF_HUB_DISABLE_TELEMETRY = '1'
$env:HF_HUB_DISABLE_XET = '1'

function Invoke-BuildTool {
    param([string] $Program, [string[]] $Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Program exited with code $LASTEXITCODE."
    }
}

Invoke-BuildTool $pythonExecutable @(
    '-B', (Join-Path $PSScriptRoot 'stage-inputs.py'), $packageInputs, $ffmpegPath, $modelPath
)

$dist = Join-Path $build.FullName 'dist'
Invoke-BuildTool $pythonExecutable @(
    '-B', '-m', 'PyInstaller', '--noconfirm', '--distpath', $dist,
    '--workpath', (Join-Path $build.FullName 'work'), (Join-Path $PSScriptRoot 'windows.spec')
)
$bundle = Join-Path $dist 'AudioLyricVideoStudio'
Invoke-BuildTool $pythonExecutable @(
    '-B', (Join-Path $PSScriptRoot 'verify-frozen-code.py'), $bundle
)
$noticeFolder = Join-Path $packageInputs 'THIRD-PARTY-LICENSES'
$runtimeSource = (Resolve-Path -LiteralPath (Join-Path $packageInputs 'runtime')).Path
$runtimeDestination = (Resolve-Path -LiteralPath (Join-Path $bundle '_internal')).Path
$buildPrefix = $build.FullName + [IO.Path]::DirectorySeparatorChar
if (-not $runtimeSource.StartsWith($buildPrefix, [StringComparison]::OrdinalIgnoreCase) -or
    -not $runtimeDestination.StartsWith($buildPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Runtime staging paths escaped the build directory.'
}
Move-Item -LiteralPath $runtimeSource -Destination $runtimeDestination
Copy-Item -LiteralPath $noticeFolder -Destination $bundle -Recurse
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'THIRD-PARTY-NOTICES.txt') -Destination $bundle

$fileName = "AudioLyricVideoStudio-$ProductVersion-win-x64.msi"
$candidate = Join-Path $build.FullName $fileName
Invoke-BuildTool 'dotnet' @(
    '--roll-forward', 'Major', $wixAssembly, 'build',
    '-ext', $wixUiAssembly,
    '-arch', 'x64', '-d', "ProductVersion=$ProductVersion", '-d', "BundleDir=$bundle",
    '-pdbtype', 'none', '-out', $candidate, (Join-Path $PSScriptRoot 'installer.wxs')
)
Write-Host "Frozen application: $bundle"
$installer = Join-Path $release.FullName $fileName
$pendingInstaller = "$installer.part"
Copy-Item -LiteralPath $candidate -Destination $pendingInstaller
$hash = (Get-FileHash -LiteralPath $pendingInstaller -Algorithm SHA256).Hash.ToLowerInvariant()
Move-Item -LiteralPath $pendingInstaller -Destination $installer -Force
"$hash  $fileName" | Set-Content -LiteralPath "$installer.sha256" -Encoding ascii
Write-Host "Windows installer: $installer"
