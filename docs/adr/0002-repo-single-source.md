# ADR 0002: One Git repository is the single source of truth (no Notion)

- Status: accepted
- Date: 2026-12-08

## Context
Claude Code builds the system and needs every spec, ticket and decision as files it can read.
A separate Notion space would drift out of sync with code.

## Decision
Specs, ADRs, tickets, research notes, journals and proposals live in `docs/` in the repo, kept at
`A:\Quant Platform` (native Windows, ADR 0008) and pushed to a private GitHub repo. The Claude Doc stays as the
human-readable overview.

## Consequences
Everything is versioned and reviewable. The owner reads docs in the editor or on GitHub.

## Alternatives considered
- Notion workspace: nicer to browse, but out of sync with code and not versioned with it.
