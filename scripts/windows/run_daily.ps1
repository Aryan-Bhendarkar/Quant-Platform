<#
  The one daily job (ADRs 0006, 0008). Task Scheduler runs this; you can also run it by hand.
  Below-normal priority, 4 threads, 30-minute limit. qp itself holds the lock and does catch-up.
#>
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $repo
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"

# Settings from .env (simple KEY=VALUE lines; secrets never printed)
$envFile = Join-Path $repo ".env"
if (Test-Path $envFile) {
    Get-Content $envFile | Where-Object { $_ -match "^\s*[A-Za-z_][A-Za-z0-9_]*=" } | ForEach-Object {
        $k, $v = $_ -split "=", 2
        [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim(), "Process")
    }
}
$siblingData = Join-Path (Split-Path $repo -Parent) "qp-data"
# The data folder next to the repo wins over a different QP_DATA_DIR in .env: after the 2026-12-21 move
# a stale .env value made a run start a brand-new empty data folder. Logged below when it applies.
$envOverridden = $env:QP_DATA_DIR -and (Test-Path $siblingData) -and ($env:QP_DATA_DIR.TrimEnd("\") -ne $siblingData.TrimEnd("\"))
$ignoredValue = $env:QP_DATA_DIR
if (-not $env:QP_DATA_DIR -or $envOverridden) { $env:QP_DATA_DIR = $siblingData }
$logDir = Join-Path $env:QP_DATA_DIR "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("daily-" + (Get-Date -Format "yyyy-MM-dd") + ".log")
function Log($m) { Add-Content -Path $log -Value ((Get-Date -Format "s") + " " + $m) }

# Keep the laptop responsive
foreach ($v in "POLARS_MAX_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS") {
    [Environment]::SetEnvironmentVariable($v, "4", "Process")
}

function Ping-Health($suffix) {
    if ($env:HEALTHCHECK_URL) {
        try { Invoke-WebRequest -Uri ($env:HEALTHCHECK_URL + $suffix) -TimeoutSec 10 -UseBasicParsing | Out-Null } catch { }
    }
}

# Set on this process first, so uv and Python inherit it
try { (Get-Process -Id $PID).PriorityClass = [System.Diagnostics.ProcessPriorityClass]::BelowNormal } catch { }

Log "start"
if ($envOverridden) { Log "WARNING: QP_DATA_DIR in .env ($ignoredValue) ignored; using $siblingData. Fix .env." }
$p = Start-Process -FilePath "uv" -ArgumentList "run", "--frozen", "qp", "run", "daily" `
    -NoNewWindow -PassThru -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
$null = $p.Handle   # makes ExitCode available after exit
if (-not $p.WaitForExit(30 * 60 * 1000)) {
    & taskkill.exe /PID $p.Id /T /F | Out-Null   # the whole tree: uv and the Python it started
    Log "timeout after 30 minutes"
    Ping-Health "/fail"
    exit 1
}
Get-Content "$log.out", "$log.err" -ErrorAction SilentlyContinue | Add-Content -Path $log
Remove-Item "$log.out", "$log.err" -ErrorAction SilentlyContinue
Log ("end status=" + $p.ExitCode)
# Exit codes from qp: 0 done, 1 failed, 2 halted, 3 deferred (Eco), 4 another run holds the lock
if ($p.ExitCode -eq 3 -or $p.ExitCode -eq 4) { exit 0 }   # nothing ran: no success or failure ping
if ($p.ExitCode -eq 0) { Ping-Health "" } else { Ping-Health "/fail" }
exit $p.ExitCode
