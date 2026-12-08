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
if (-not $env:QP_DATA_DIR) { $env:QP_DATA_DIR = Join-Path (Split-Path $repo -Qualifier) "qp-data" }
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

# Until ticket P0-09 builds `qp run daily`, do nothing.
# Windows PowerShell turns redirected stderr into a terminating error under "Stop", so relax it here.
$ErrorActionPreference = "Continue"
& uv run --frozen qp run --help *> $null
$built = $LASTEXITCODE -eq 0
$ErrorActionPreference = "Stop"
if (-not $built) { Log "'qp run daily' is not built yet (ticket P0-09); nothing to do"; exit 0 }

Log "start"
$p = Start-Process -FilePath "uv" -ArgumentList "run", "--frozen", "qp", "run", "daily" `
    -NoNewWindow -PassThru -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
$null = $p.Handle   # makes ExitCode available after exit
try { $p.PriorityClass = [System.Diagnostics.ProcessPriorityClass]::BelowNormal } catch { }
if (-not $p.WaitForExit(30 * 60 * 1000)) {
    Stop-Process -Id $p.Id -Force
    Log "timeout after 30 minutes"
    Ping-Health "/fail"
    exit 1
}
Get-Content "$log.out", "$log.err" -ErrorAction SilentlyContinue | Add-Content -Path $log
Remove-Item "$log.out", "$log.err" -ErrorAction SilentlyContinue
Log ("end status=" + $p.ExitCode)
if ($p.ExitCode -eq 0) { Ping-Health "" } else { Ping-Health "/fail" }
exit $p.ExitCode
