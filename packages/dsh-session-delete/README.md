# dsh-session-delete

Adds a **Delete session** row to every session's `…` menu in the DeepSeek Harness sidebar, with a confirmation dialog.

## What deleting does

1. Archives the session first: the sidebar closes an open view of a session that becomes archived, and a session with running work (a turn, subagent job, or schedule) is refused here.
2. Moves the session's stored directory `<sessions root>/<project>/<session-id>/` into `<dsh home>/session-trash/<timestamp>-<session-id>/`. A move that Windows briefly refuses (`EPERM`/`EBUSY`/`EACCES`, typically an antivirus or indexer holding the log) is retried for about 1.5 s.
3. Removes the session from every workspace and from the archive through `ctx.workspaceRegistry`. The registry caches its state and the sidebar baseline reads that cache, so the plugin never writes the workspace storage domain behind it.
4. Writes `manifest.json` into the trash entry with the original directory, title, and deletion time.
5. Drops the derived projection-cache record. The session search index reconciles itself against the stored sessions.
6. Logs one line per delete with the time each phase took, for example `session-delete session-…: stat 2ms, archive 35ms, move 4ms, detach 12ms, archive-entry 9ms, projection-cache 3ms, total 70ms`.

A session that was opened since DSH started is still held in the process (DSH has no API to unload it). Such a session stays **archived** after the delete, so it is hidden from the default view and cannot run steps. The next time DSH starts, the plugin releases the archive entry of every deleted session that has a trash entry and is gone for good.

Deleting a session whose log is already gone but which the sidebar still shows (what version 1.0.3 left behind) clears it from the registry and succeeds.

## Usage

1. Hover a session row in the sidebar and open its `…` menu.
2. Choose **删除会话** / **Delete session**.
3. Confirm in the dialog.

A session whose work is still running is refused: stop the turn or job and delete it again. An idle session is deletable even if it was opened earlier, including the one currently displayed — its view closes first.

## Limitations

- **Recovery is manual.** Move `<dsh home>/session-trash/<timestamp>-<session-id>/` back to the `sourceDir` recorded in its `manifest.json`; the plugin has no restore UI and does not prune the trash folder.
- **Attachments and rewind snapshots stay on disk.** They are not part of the session log and are not cleaned up here.
- **JSONL persistence only.** The delete needs the stored log's location from `ctx.sessionPersistence.stat()`; a backend without one reports an unsupported layout instead of guessing.
- **An opened session stays archived until DSH restarts.** DSH keeps an opened session's in-memory runtime until the process exits; the plugin removes the stored log and the workspace entry, not that process-local object.
- **The startup cleanup assumes the default layout.** It scans `<dsh home>/session-trash` (`DSH_HOME`, or `~/.dsh`). With a sessions root outside the DSH home, a deleted session that was live keeps a harmless archive entry.

## Layout

| File | Role |
|---|---|
| `index.js` | Host half: the authenticated `POST /api/session-delete/delete` route. |
| `client.js` | Client half: the menu row, the confirmation dialog, and the request. |
| `cordis.patch.yml` | Inserts the `session-delete` row. |
| `locale/*.json` | Plugin Manager title and description. |
| `test/*.test.mjs` | `node --test test/host.test.mjs test/client.test.mjs` |

## Install

From the prebuilt release tarball:

```powershell
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-session-delete-v1.1.0/dsh-session-delete-1.1.0.tgz
```

From a monorepo checkout:

```powershell
dsh plugin --profile <profile> add D:\path\to\ruiming-dsh-plugins\packages\dsh-session-delete
```

The package installs into the profile (`<profile>/node_modules/dsh-session-delete`). To update it, bump `version` here, cut the matching `<package>-v<version>` tag, and reinstall the new tarball with the plugin manager.
