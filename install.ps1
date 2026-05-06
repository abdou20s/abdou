# FaceLock Credential Provider prototype installer.
# Run from an elevated PowerShell after building FaceLockCP.dll.

param(
    [string]$DllPath = ".\FaceLockCP\x64\Release\FaceLockCP.dll",
    [string]$ProjectDir = (Split-Path -Parent $MyInvocation.MyCommand.Path),
    [string]$PythonExe = "python",
    [string]$NssmPath = "nssm.exe"
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Run this script as Administrator."
}

if (-not (Test-Path $DllPath)) {
    throw "DLL not found: $DllPath"
}
if (-not (Test-Path (Join-Path $ProjectDir "pipe_server.py"))) {
    throw "pipe_server.py not found in ProjectDir: $ProjectDir"
}

Write-Host "[1/4] Copying DLL to System32..."
$dest = Join-Path $env:SystemRoot "System32\FaceLockCP.dll"
Copy-Item -Path $DllPath -Destination $dest -Force
Write-Host "      Copied to $dest"

Write-Host "[2/4] Registering DLL..."
Start-Process -FilePath "regsvr32.exe" -ArgumentList "/s `"$dest`"" -Wait
Write-Host "      Registered FaceLock Credential Provider prototype."

Write-Host "[3/4] Installing pipe_server as Windows service..."
$svcName = "FaceLockPipeServer"
$scriptPath = Join-Path $ProjectDir "pipe_server.py"
$legacySvcName = "FaceLockPipe"

$nssm = Get-Command $NssmPath -ErrorAction SilentlyContinue
if ($nssm) {
    & $nssm.Source stop $legacySvcName 2>$null
    & $nssm.Source remove $legacySvcName confirm 2>$null
    & $nssm.Source stop $svcName 2>$null
    & $nssm.Source remove $svcName confirm 2>$null

    & $nssm.Source install $svcName $PythonExe "`"$scriptPath`""
    & $nssm.Source set $svcName AppDirectory $ProjectDir
    & $nssm.Source set $svcName DisplayName "FaceLock Face Recognition Pipe Server"
    & $nssm.Source set $svcName Description "Named-pipe bridge between FaceLockCP and the Python recognition pipeline."
    & $nssm.Source set $svcName Start SERVICE_AUTO_START
    & $nssm.Source set $svcName ObjectName LocalSystem
} else {
    Write-Host "      NSSM not found; using pywin32 service wrapper."
    $pythonCmd = Get-Command $PythonExe -ErrorAction Stop
    $pythonPath = $pythonCmd.Source
    $serviceScript = Join-Path $ProjectDir "pipe_windows_service.py"
    if (-not (Test-Path $serviceScript)) {
        throw "pipe_windows_service.py not found in ProjectDir: $ProjectDir"
    }

    & $pythonPath -m pip show pywin32 *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "pywin32 is not installed. Run: python -m pip install -r requirements.txt"
    }

    $legacy = Get-Service $legacySvcName -ErrorAction SilentlyContinue
    if ($legacy) {
        Write-Host "      Removing old service '$legacySvcName'..."
        Stop-Service $legacySvcName -Force -ErrorAction SilentlyContinue
        sc.exe delete $legacySvcName | Out-Null
        Start-Sleep -Seconds 1
    }

    & $pythonPath $serviceScript stop 2>$null
    & $pythonPath $serviceScript remove 2>$null
    & $pythonPath $serviceScript --startup auto install
}

Write-Host "[4/4] Starting service..."
Start-Service -Name $svcName

Write-Host ""
Write-Host "Installation complete."
Write-Host "This prototype tile verifies face recognition through the pipe."
Write-Host "It does not bypass Windows credentials or unlock with an empty password."
