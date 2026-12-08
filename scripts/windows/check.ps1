# Same as `make check` on Linux/CI: lint, format check, types, tests. Must pass before every PR.
$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path (Join-Path $PSScriptRoot "..\.."))
uv run ruff check src pipelines tests;          if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run ruff format --check src pipelines tests; if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run mypy;                            if ($LASTEXITCODE) { exit $LASTEXITCODE }
uv run pytest -q @args;                 exit $LASTEXITCODE
