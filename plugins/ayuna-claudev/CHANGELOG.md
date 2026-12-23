# Changelog

## 1.0.0

First release.

- Three tiers: `ayuna-claudev:fast-scout`, `ayuna-claudev:medium-builder`, `ayuna-claudev:heavy-architect`.
- `/ayuna-claudev:routing` with modes `normal`, `budget`, `quality` and enforcement `advisory` (default),
  `enforced`, `off`.
- Per-project settings, shared by all worktrees of a repository, and the `AYUNA_CLAUDEV_ROUTING_MODE` / `AYUNA_CLAUDEV_ROUTING_ENFORCEMENT` overrides.
- Off until enabled for a project.
- Requires Claude Code 2.1.339 or later and Python 3.10 or later.
