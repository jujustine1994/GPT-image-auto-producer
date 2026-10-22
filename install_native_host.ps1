$ErrorActionPreference = 'Stop'
# Registers the Chrome Native Messaging host so the extension popup can open the desktop window.
# Current user only (HKCU); no administrator rights.
$projectPath = $PSScriptRoot
$hostName = 'com.cth.gpt_image_producer'
$hostBat = Join-Path $projectPath 'native\gpt_image_producer_host.bat'
$manifestPath = Join-Path $projectPath "native\$hostName.json"
if (-not (Test-Path -LiteralPath $hostBat)) { throw 'host bat missing.' }

# Unpacked extension IDs depend on the folder; prefer the paired origin, fall back to the known ID.
$extensionId = 'hkgecmjhhciimfaolbinckfkokmjlacl'
$pairPath = Join-Path $projectPath 'runtime\extension-pair.json'
if (Test-Path -LiteralPath $pairPath) {
    $origin = (Get-Content -LiteralPath $pairPath -Raw -Encoding UTF8 | ConvertFrom-Json).origin
    if ($origin -match '^chrome-extension://([a-p]{32})$') { $extensionId = $Matches[1] }
}

$manifest = [ordered]@{
    name = $hostName
    description = 'Open the desktop window'
    path = $hostBat
    type = 'stdio'
    allowed_origins = @("chrome-extension://$extensionId/")
}
# UTF-8 without BOM: Chrome rejects a manifest that starts with a BOM.
[System.IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json), (New-Object System.Text.UTF8Encoding $false))

$key = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$hostName"
New-Item -Path $key -Force | Out-Null
Set-ItemProperty -Path $key -Name '(default)' -Value $manifestPath
"Native host registered for extension $extensionId"
