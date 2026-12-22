<#
  Fenced owner-mode session (docs/OWNER-MODE.md, option B).
  Starts Claude Code with QP_OWNER_MODE=1 in a NEW git worktree on a NEW branch, so protected-zone
  work never happens on main or in your everyday checkout. Nothing reaches main except through a
  pull request that carries the verifier's and the risk reviewer's sign-offs (docs/TEAM.md).
  Owner mode is switched on only while claude runs: a try/finally clears it and returns to the
  folder you started from, even if you press Ctrl+C.
  Usage:  .\scripts\windows\owner_session.ps1 -Ticket P1-03 [-Slug validation-harness]
#>
param(
    [Parameter(Mandatory = $true)][string]$Ticket,
    [string]$Slug = "protected"
)
$ErrorActionPreference = "Stop"
foreach ($v in @($Ticket, $Slug)) {
    if ($v -notmatch '^[A-Za-z0-9][A-Za-z0-9-]*$') { throw "Only letters, digits and '-' are allowed in -Ticket and -Slug: '$v'" }
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$branch = "ticket/$Ticket-$Slug"
$tree = Join-Path (Split-Path $repo -Parent) ("qp-owner-" + $Ticket)
git -C $repo fetch origin
if ($LASTEXITCODE) { throw "git fetch failed; not starting owner mode" }
if (-not (Test-Path $tree)) {
    git -C $repo worktree add -b $branch $tree origin/main
    if ($LASTEXITCODE) { throw "could not create the worktree; not starting owner mode" }
}
$current = (git -C $tree branch --show-current)
if ($LASTEXITCODE -or -not $current -or $current -notlike "ticket/*") {
    throw "$tree is not a worktree on a ticket/* branch (found '$current'); refusing to start owner mode there"
}
$start = Get-Location
try {
    Set-Location $tree
    $env:QP_OWNER_MODE = "1"
    if (-not $env:QP_DATA_DIR) { $env:QP_DATA_DIR = Join-Path (Split-Path $repo -Parent) "qp-data" }
    Write-Host "OWNER MODE ON for $tree (branch $current). It is switched off again when claude exits."
    claude "Work ticket $Ticket in owner mode. Follow docs/TEAM.md: verifier and risk-security-reviewer sign-offs go in the PR description. Do not merge."
}
finally {
    Remove-Item Env:QP_OWNER_MODE -ErrorAction SilentlyContinue
    Set-Location $start
}
