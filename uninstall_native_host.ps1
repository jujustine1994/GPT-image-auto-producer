$ErrorActionPreference = 'Stop'
# Removes the Chrome Native Messaging registration made by install_native_host.ps1 (this project only).
$hostKey = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.cth.gpt_image_producer'
if (Test-Path $hostKey) {
    $registered = (Get-ItemProperty -Path $hostKey).'(default)'
    if ($registered -and $registered.StartsWith($PSScriptRoot)) { Remove-Item -Path $hostKey -Recurse -Force; 'Native host removed.' }
}
