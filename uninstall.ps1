# FaceLock Credential Provider prototype uninstaller.
# Run from an elevated PowerShell.

param(
    [string]$NssmPath = "nssm.exe"
)

$ErrorActionPreference = "SilentlyContinue"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Run this script as Administrator."
}

Write-Host "Stopping and removing FaceLock pipe service..."
$nssm = Get-Command $NssmPath -ErrorAction SilentlyContinue
if ($nssm) {
    & $nssm.Source stop FaceLockPipe
    & $nssm.Source remove FaceLockPipe confirm
    & $nssm.Source stop FaceLockPipeServer
    & $nssm.Source remove FaceLockPipeServer confirm
} else {
    $serviceScript = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "pipe_windows_service.py"
    if (Test-Path $serviceScript) {
        python $serviceScript stop
        python $serviceScript remove
    } else {
        sc.exe stop FaceLockPipe | Out-Null
        sc.exe delete FaceLockPipe | Out-Null
        sc.exe stop FaceLockPipeServer | Out-Null
        sc.exe delete FaceLockPipeServer | Out-Null
    }
}

Write-Host "Unregistering DLL..."
$dll = Join-Path $env:SystemRoot "System32\FaceLockCP.dll"
if (Test-Path $dll) {
    Start-Process -FilePath "regsvr32.exe" -ArgumentList "/s /u `"$dll`"" -Wait
}

Write-Host "Removing DLL from System32..."
Remove-Item -Path $dll -Force

Write-Host "Done. FaceLock Credential Provider prototype removed."
