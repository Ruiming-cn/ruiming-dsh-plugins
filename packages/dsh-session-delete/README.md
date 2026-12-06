# dsh-session-delete

Adds a **Delete session** row to every session's `…` menu in the DeepSeek Harness sidebar, with a confirmation dialog.

## What deleting does

1. Archives the session first: the sidebar closes an open view of a session that becomes archived, and a session with running work (a turn, subagent job, or schedule) is refused here.
2. Moves the session's stored directory `<sessions root>/<project>/<session-id>/` into `<dsh home>/session-trash/<timestamp>-<session-id>/`.
3. Writes `manifest.json` next to the moved log with the original directory, title, and deletion time.
4. Removes the session from every workspace, from the archived set, and from the pinned set, so the sidebar refreshes without a reload.
5. Drops the derived projection-cache record. The session search index reconciles itself against the stored sessions.

## Usage

1. Hover a session row in the sidebar and open its `…` menu.
2. Choose **删除会话** / **Delete session**.
3. Confirm in the dialog.

A session whose work is still running is refused: stop the turn or job and delete it again. An idle session is deletable even if it was opened earlier, including the one currently displayed — its view closes first.

## Limitations

- **Recovery is manual.** Move `<dsh home>/session-trash/<timestamp>-<session-id>/` back to the `sourceDir` recorded in its `manifest.json`; the plugin has no restore UI and does not prune the trash folder.
- **Attachments and rewind snapshots stay on disk.** They are not part of the session log and are not cleaned up here.
- **JSONL persistence only.** The delete needs the stored log's location from `ctx.sessionPersistence.stat()`; a backend without one reports an unsupported layout instead of guessing.
- DSH keeps an opened session's in-memory runtime until the process restarts; the plugin removes the stored log and the sidebar entry, not that process-local object.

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
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-session-delete-v1.0.3/dsh-session-delete-1.0.3.tgz
```

From a monorepo checkout:

```powershell
dsh plugin --profile <profile> add D:\path\to\ruiming-dsh-plugins\packages\dsh-session-delete
```

The package installs into the profile (`<profile>/node_modules/dsh-session-delete`). To update it, bump `version` here, cut the matching `<package>-v<version>` tag, and reinstall the new tarball with the plugin manager.
