# Changelog

## 1.1.1 - 2026-12-15

- Declared and verified DSH 0.3.0-rc.2 compatibility. The delete path still moves
  the whole session directory, so every stored format generation goes to the
  trash with it.
- Accept legacy bare-UUID session IDs already present in DSH's stored corpus,
  in addition to the current `session-<uuid>` identities.

## 1.1.0

### Fixed

- A deleted session no longer comes back as an archived one. Version 1.0.3 wrote the workspace storage domain directly, which left `ctx.workspaceRegistry` caching the session as archived and still in its workspace: a page reload showed it again, and the next archive or pin of any session wrote it back to disk. All workspace, archive, and pin changes now go through the registry.
- Deleting such a leftover session no longer fails with "not found"; it clears the session from the registry.
- A move that Windows briefly refuses with `EPERM`/`EBUSY`/`EACCES` is retried for about 1.5 s instead of failing at once.

### Changed

- A session opened since DSH started stays archived after the delete and is released on the next start, because DSH keeps its in-memory runtime until the process exits.
- Each delete logs the time of every phase, so a slow delete shows where the time goes.

## 1.0.3

- First release from this repository (2026-12-06).
