<#
  One-time setup for the quant platform on native Windows (ADR 0008).
  Run from the repo folder in PowerShell as your normal user:
    Set-ExecutionPolicy -Scope Process Bypass; .\scripts\windows\setup.ps1
  It asks before each change. Safe to re-run.
#>
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$dataDir = Join-Path (Split-Path $repo -Parent) "qp-data"     # the folder next to the repo, outside it
Write-Host "Repo: $repo"
Write-Host "Data: $dataDir"

function Ask($q) { return ((Read-Host "$q (y/n)") -eq "y") }

# 1. Git for Windows (git itself, and Git Bash for Claude Code's Bash tool and hooks)
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    if (Ask "Git is not installed. Install Git for Windows with winget?") {
        winget install --id Git.Git -e --source winget
        Write-Host "Open a new PowerShell window after this script so git is on PATH."
    }
}

# 2. uv and Python 3.12
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    if (Ask "Install uv (Python manager) for your user?") {
        powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
        $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    }
}
uv python install 3.12

# 3. Project dependencies, data folder and .env
Push-Location $repo
uv sync --all-groups
uv run pre-commit install
Pop-Location
New-Item -ItemType Directory -Force -Path (Join-Path $dataDir "logs") | Out-Null
$envFile = Join-Path $repo ".env"
if (-not (Test-Path $envFile)) {
    (Get-Content (Join-Path $repo ".env.example")) -replace "^QP_DATA_DIR=.*", "QP_DATA_DIR=$dataDir" |
        Set-Content $envFile
    Write-Host "Created .env. Fill in your keys yourself in an editor; never paste them into Claude."
}

# 4. Windows Defender exclusions (big speed-up for installs and tests; needs Administrator)
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
$uvCache = Join-Path $env:LOCALAPPDATA "uv"
if ($isAdmin) {
    if (Ask "Add Defender exclusions for $repo, $dataDir and $uvCache?") {
        Add-MpPreference -ExclusionPath $repo, $dataDir, $uvCache
    }
} else {
    Write-Host "Optional speed-up: in an Administrator PowerShell run:"
    Write-Host "  Add-MpPreference -ExclusionPath '$repo','$dataDir','$uvCache'"
}

# 5. Scheduled task: the daily run (weekdays 19:30, 07:30, at log-on; catches up missed starts)
$taskName = "QuantPlatform Daily Run"
$runner = Join-Path $repo "scripts\windows\run_daily.ps1"
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`""
$weekdays = @("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
$triggers = @(
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At 7:30PM),
    (New-ScheduledTaskTrigger -Weekly -DaysOfWeek $weekdays -At 7:30AM),
    (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME)
)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 45) -Priority 7
if (Ask "Register the scheduled task '$taskName'?") {
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers -Settings $settings `
        -Description "Quant platform daily run (exits in seconds if nothing is pending)" -Force | Out-Null
    Write-Host "Registered. Test with:  Start-ScheduledTask -TaskName '$taskName'"
}

Write-Host ""
Write-Host "Manual steps (one time):"
Write-Host "  - Docker Desktop > Settings > General: turn OFF 'Start Docker Desktop when you sign in'."
Write-Host "  - WSL2 is not used by this project; it uses no memory unless another tool starts it."
Write-Host "  - Battery: turn on your laptop's charge limit (often 80%) if its utility offers one."
Write-Host "  - Install Claude Code for Windows (code.claude.com docs), then in this folder run: claude"
