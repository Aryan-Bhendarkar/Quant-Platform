<#
  Fenced owner-mode session (docs/OWNER-MODE.md, option B).
  Starts Claude Code with QP_OWNER_MODE=1 in a NEW git worktree on a NEW branch, so protected-zone
  work never happens on main or in your everyday checkout. Nothing reaches main except through a
  pull request that carries the verifier's and the risk reviewer's sign-offs (docs/TEAM.md).
  Usage:  .\scripts\windows\owner_session.ps1 -Ticket P1-03 [-Slug validation-harness]
#>
param(
    [Parameter(Mandatory = $true)][string]$Ticket,
    [string]$Slug = "protected"
)
$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$branch = "ticket/$Ticket-$Slug"
$tree = Join-Path (Split-Path $repo -Parent) ("qp-owner-" + $Ticket)
git -C $repo fetch origin
if (-not (Test-Path $tree)) { git -C $repo worktree add -b $branch $tree origin/main }
Set-Location $tree
$env:QP_OWNER_MODE = "1"           # this process and its children only; never set it globally
if (-not $env:QP_DATA_DIR) { $env:QP_DATA_DIR = Join-Path (Split-Path $repo -Parent) "qp-data" }
Write-Host "OWNER MODE ON for $tree (branch $branch). Close this window to turn it off."
claude "Work ticket $Ticket in owner mode. Follow docs/TEAM.md: verifier and risk-security-reviewer sign-offs go in the PR description. Do not merge."
