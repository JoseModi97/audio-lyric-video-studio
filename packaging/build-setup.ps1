#Requires -Version 7
[CmdletBinding()]
param(
    [Parameter(Mandatory)] [string] $Iscc,
    [Parameter(Mandatory)] [string] $Msi,
    [string] $OutputDirectory = (Join-Path (Split-Path -Parent $PSScriptRoot) 'release')
)

$ErrorActionPreference = 'Stop'
$compiler = (Get-Command -Name $Iscc -CommandType Application).Source
$package = (Resolve-Path -LiteralPath $Msi).Path
$windowsInstaller = New-Object -ComObject WindowsInstaller.Installer
$database = $windowsInstaller.OpenDatabase($package, 0)
$view = $database.OpenView('SELECT `Property`, `Value` FROM `Property`')
$view.Execute()
$properties = @{}
while ($record = $view.Fetch()) {
    $properties[$record.StringData(1)] = $record.StringData(2)
}
$view.Close()

$version = $properties['ProductVersion']
$productCode = $properties['ProductCode']
if ($properties['UpgradeCode'] -ne '{6CD58B8B-F011-43BA-83BF-AC7518CD76AD}' -or
    $version -notmatch '^\d+\.\d+\.\d+$' -or
    $productCode -notmatch '^\{[0-9A-F-]{36}\}$') {
    throw 'The input must be an Audio & Lyric Video Studio MSI with valid product metadata.'
}

$root = Split-Path -Parent $PSScriptRoot
$stage = New-Item -ItemType Directory -Path (Join-Path $root ".packaging-cache/setup/$([Guid]::NewGuid().ToString('N'))")
$release = New-Item -ItemType Directory -Path $OutputDirectory -Force
& $compiler "/DMsiPath=$package" "/DProductCode=$productCode" "/DAppVersion=$version" `
    "/DOutputDir=$($stage.FullName)" (Join-Path $PSScriptRoot 'windows.iss')
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup exited with code $LASTEXITCODE."
}

$fileName = "AudioLyricVideoStudio-$version-win-x64-setup.exe"
$candidate = Join-Path $stage.FullName $fileName
$installer = Join-Path $release.FullName $fileName
$hash = (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::Move($candidate, $installer, $true)
"$hash  $fileName" | Set-Content -LiteralPath "$installer.sha256" -Encoding ascii
Remove-Item -LiteralPath $stage.FullName
Write-Host "Windows installer: $installer"
