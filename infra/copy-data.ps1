<#
.SYNOPSIS
  One-time copy of the local Voice Coach database (data\voice_coach.db) to the Azure web app.

.DESCRIPTION
  Run by hand, once, after the first successful deploy (never by the workflow), signed in with `az login`:
      powershell -ExecutionPolicy Bypass -File infra\copy-data.ps1
  1. Makes a clean, self-contained copy of the local database with SQLite's backup API (this folds in the WAL
     file, so nothing is lost) and switches the copy to DELETE journal mode (safe on Azure's network storage).
  2. Downloads the cloud database (if any) and counts its sessions. If it already has sessions it stops, unless
     -Force is given, so a second run can never wipe history that only exists in the cloud.
  3. Stops the web app, uploads the copy to /home/data/voice_coach.db, starts the app, and checks the upload.
  Only the database is copied: the speaker model downloads itself, the voice cache rebuilds itself.
  Uses the Kudu file API with your Microsoft Entra sign-in (password-based publishing is disabled on purpose).
#>
[CmdletBinding()]
param(
    [string]$SubscriptionId = "1ed4c94a-d658-422a-ac4e-5859fd1d023c",
    [string]$ResourceGroup = "rg-voicecoach",
    [string]$AppName = "app-voicecoach",
    [switch]$Force
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }
$local = Join-Path $repoRoot "data\voice_coach.db"
if (-not (Test-Path $local)) { throw "No local database at $local" }
$work = Join-Path $env:TEMP "voicecoach-copy"
New-Item -ItemType Directory -Force $work | Out-Null
$copy = Join-Path $work "upload.db"
$cloud = Join-Path $work "cloud.db"
$fileUrl = "https://$AppName.scm.azurewebsites.net/api/vfs/data/voice_coach.db"

$tool = Join-Path $PSScriptRoot "sqlite_tool.py"

function Get-Sessions($path) {
    # number of sessions in a SQLite file (0 if the table doesn't exist yet)
    $n = & $python $tool count $path
    if ($LASTEXITCODE -ne 0) { throw "Could not read $path" }
    return [int]$n
}

Write-Host "== Clean copy of the local database"
Remove-Item $copy -Force -ErrorAction SilentlyContinue
& $python $tool backup $local $copy
if ($LASTEXITCODE -ne 0) { throw "Backup of the local database failed" }
$localSessions = Get-Sessions $copy
Write-Host "local sessions: $localSessions  ($([math]::Round((Get-Item $copy).Length / 1KB)) KB)"

& az account set --subscription $SubscriptionId
$token = & az account get-access-token --resource https://management.azure.com --query accessToken -o tsv
if ($LASTEXITCODE -ne 0 -or -not $token) { throw "az: could not get an access token (run az login)" }
$auth = @{ Authorization = "Bearer $token" }

Write-Host "== Cloud database"
$cloudSessions = 0
try {
    Invoke-WebRequest -Uri $fileUrl -Headers $auth -OutFile $cloud -UseBasicParsing -TimeoutSec 120
    $cloudSessions = Get-Sessions $cloud
    Write-Host "cloud sessions: $cloudSessions"
} catch {
    if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 404) { Write-Host "no cloud database yet" }
    else { throw }
}
if ($cloudSessions -gt 0 -and -not $Force) {
    Write-Host "Cloud database already has data ($cloudSessions sessions); use -Force to overwrite. Nothing was changed." -ForegroundColor Yellow
    exit 2
}
if ($cloudSessions -gt 0) {
    # -Force: keep the cloud database we are about to replace, so nothing that only existed in the cloud is lost
    $backup = Join-Path $repoRoot ("data\cloud-backup-{0}.db" -f (Get-Date -Format "yyyyMMdd-HHmmss"))
    Copy-Item $cloud $backup
    Write-Host "backed up the cloud database ($cloudSessions sessions) to $backup" -ForegroundColor Yellow
}

Write-Host "== Upload (app stopped meanwhile)"
& az webapp stop --resource-group $ResourceGroup --name $AppName -o none
if ($LASTEXITCODE -ne 0) { throw "az: could not stop the app" }
try {
    Invoke-WebRequest -Uri $fileUrl -Method Put -Headers ($auth + @{ "If-Match" = "*" }) -InFile $copy `
        -ContentType "application/octet-stream" -UseBasicParsing -TimeoutSec 300 | Out-Null
    foreach ($extra in "voice_coach.db-journal", "voice_coach.db-wal", "voice_coach.db-shm") {
        try { Invoke-WebRequest -Uri "https://$AppName.scm.azurewebsites.net/api/vfs/data/$extra" -Method Delete `
                -Headers ($auth + @{ "If-Match" = "*" }) -UseBasicParsing -TimeoutSec 60 | Out-Null } catch { }
    }
} finally {
    & az webapp start --resource-group $ResourceGroup --name $AppName -o none
}

Write-Host "== Check"
$check = Join-Path $work "check.db"   # a separate file: never reuse the pre-upload download's name
Invoke-WebRequest -Uri $fileUrl -Headers $auth -OutFile $check -UseBasicParsing -TimeoutSec 120
$after = Get-Sessions $check
Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
if ($after -ne $localSessions) { throw "Uploaded database has $after sessions, expected $localSessions" }
Write-Host "Done: the cloud app now has your $after local sessions. Open https://$AppName.azurewebsites.net/#sessions"
