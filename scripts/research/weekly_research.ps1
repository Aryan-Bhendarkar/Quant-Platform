<#
  Weekly self-improvement run (ticket P2-08). Schedule for Sunday evening once phases 0-1 are done.
  Runs Claude Code headless on a fresh research branch. It cannot touch the protected zone (hook),
  cannot merge, and only proposes. Review the branch and proposals on Monday.
#>
$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path (Join-Path $PSScriptRoot "..\.."))
$date = Get-Date -Format "yyyy-MM-dd"
New-Item -ItemType Directory -Force -Path "logs" | Out-Null

git switch main; git pull --ff-only
git switch -c "research/$date"

claude -p "Follow .claude/commands/weekly-research.md exactly for today's run." `
  --allowedTools "Read" "Grep" "Glob" "Write" "Edit" `
    "Bash(uv run qp validate:*)" "Bash(uv run pytest:*)" `
    "Bash(git add:*)" "Bash(git commit:*)" "Bash(git status)" "Bash(git diff:*)" `
  --max-turns 80 --output-format json | Out-File -Encoding utf8 "logs/research-$date.json"

git push -u origin "research/$date"
Write-Host "Research run done: branch research/$date"
