/**
 * Host half of session-delete: one authenticated POST route that moves a
 * Session's stored log into the session-trash folder next to the sessions
 * root, then removes the Session from the workspace registry.
 *
 * The persistence seam has no deletion API ("pruning stored sessions is
 * out-of-band backend maintenance"), so this route moves the stored directory
 * itself. Every workspace, archive, and pin change goes through
 * `ctx.workspaceRegistry`: the registry caches its global state and each
 * workspace record, the sidebar baseline reads those caches, and the next
 * registry write persists them. A write that bypassed the registry would be
 * undone by that write and would show again after a reload.
 *
 * Web Sessions stay in the process store after their view closes and there is
 * no eviction API, so a deleted Session that is still live keeps its archive
 * entry: archival hides it and blocks its steps. The startup pass releases
 * that entry once the Session is gone for good.
 */
import fs from 'node:fs/promises'
import { homedir } from 'node:os'
import { basename, dirname, join } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'

/** The browser authentication fence, stored logs, the projection cache, and the workspace owner. */
export const inject = ['connection', 'sessionPersistence', 'storageDomain', 'workspaceRegistry']

const DELETE_PATH = '/api/session-delete/delete'
/** Current `session-<uuid>` identities and legacy bare UUIDs already in the stored corpus. */
const SESSION_ID = /^(?:session-[A-Za-z0-9-]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/i
const TRASH = 'session-trash'
/** Trash entry name: `<timestamp>-<session id>`, see {@link timestamp}. */
const TRASH_ENTRY = /^\d{8}T\d{9}Z-((?:session-[A-Za-z0-9-]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}))$/i
/** Antivirus and search indexers briefly hold a freshly written log on Windows, so `rename` fails fast. */
const TRANSIENT_MOVE_CODES = new Set(['EPERM', 'EBUSY', 'EACCES'])
const MOVE_RETRY_DELAYS_MS = [100, 200, 400, 800]

/**
 * Register the delete route inside the Connection authentication fence and
 * release archive entries left by Sessions deleted while they were live.
 * @param ctx - Host context providing the route carrier and the stores it edits.
 */
export function apply(ctx) {
  ctx.effect(() => ctx.connection.fetch.register({
    path: DELETE_PATH,
    methods: ['POST'],
    requestBody: 'buffered',
    fetch: request => handleDelete(ctx, request),
  }), 'session-delete: delete route')
  releaseDeletedArchives(ctx).catch((error) => {
    ctx.logger.error(`session-delete: releasing archive entries of deleted sessions failed: ${messageOf(error)}`)
  })
}

/**
 * Validate one request and run the deletion, reporting failures with the phase they happened in.
 * @param ctx - Host context.
 * @param request - JSON body `{ sessionId, title }` from the Client.
 * @returns `{ ok: true, alreadyGone? }`, or `{ ok: false, code, detail? }` with its HTTP status.
 */
async function handleDelete(ctx, request) {
  let body
  try { body = await request.json() } catch { return refusal(400, 'bad-request') }
  const sessionId = body?.sessionId
  if (typeof sessionId !== 'string' || !SESSION_ID.test(sessionId)) return refusal(400, 'bad-request')
  const title = typeof body.title === 'string' ? body.title.slice(0, 500) : ''

  const timer = phaseTimer()
  try {
    const response = await deleteSession(ctx, sessionId, title, request.signal, timer)
    ctx.logger.info(`session-delete ${sessionId}: ${timer.summary()}`)
    return response
  } catch (error) {
    ctx.logger.warn(`session-delete ${sessionId}: failed during ${timer.current()}: ${messageOf(error)} (${timer.summary()})`)
    return refusal(500, 'failed', messageOf(error))
  }
}

/**
 * Move one Session out of the sidebar and into the trash folder.
 * @param ctx - Host context.
 * @param sessionId - Validated Session id.
 * @param title - Row title kept in the trash manifest.
 * @param signal - Request cancellation.
 * @param timer - Phase timer for the log line.
 * @returns The response to send.
 */
async function deleteSession(ctx, sessionId, title, signal, timer) {
  const registry = ctx.workspaceRegistry
  const snapshot = await timer.run('stat', () => ctx.sessionPersistence.stat(sessionId, { signal }))
  if (snapshot === undefined) return releaseGone(ctx, sessionId, title, timer)

  // An unmaterialized blank Session has no directory yet; it still leaves the registry.
  const artifact = snapshot.location?.path
  const sessionDir = artifact === undefined ? undefined : dirname(artifact)
  // The backend resolves the artifact; refuse anything that is not exactly one Session directory.
  if (sessionDir !== undefined && basename(sessionDir) !== sessionId) return refusal(409, 'unsupported-layout')

  // Archiving first is the activity gate: the registry refuses while a turn, subagent,
  // job, or schedule still runs. It also closes an open view, because the sidebar clears
  // a current Session that becomes archived.
  const wasArchived = registry.archivedSessionIds.includes(sessionId)
  try {
    await timer.run('archive', () => registry.archiveSession(sessionId))
  } catch (error) {
    if (error instanceof Error && error.name === 'WorkspaceActiveSessionError') {
      return refusal(409, 'active', activityKinds(error))
    }
    throw error
  }

  const trashDir = sessionDir === undefined
    ? join(defaultTrashRoot(), `${timestamp()}-${sessionId}`)
    : join(dirname(dirname(dirname(sessionDir))), TRASH, `${timestamp()}-${sessionId}`)
  if (sessionDir !== undefined) {
    try {
      await timer.run('move', () => moveDirectory(sessionDir, trashDir))
    } catch (error) {
      await restoreArchive(ctx, sessionId, wasArchived)
      throw error
    }
  }

  try {
    await timer.run('detach', () => detachFromWorkspaces(registry, sessionId))
  } catch (error) {
    // The sidebar must never list a Session whose log is gone: restore it and report the failure.
    if (sessionDir !== undefined) {
      await fs.rename(trashDir, sessionDir).catch((restoreError) => {
        ctx.logger.error(`session-delete: could not restore "${sessionDir}" after a failed workspace detach: ${messageOf(restoreError)}`)
      })
    }
    await restoreArchive(ctx, sessionId, wasArchived)
    throw error
  }

  await timer.run('archive-entry', () => settleArchiveEntry(ctx, sessionId))
  await writeManifest(ctx, trashDir, { sessionId, title, sourceDir: sessionDir ?? null })
  // Derived data: the projection cache and the search index both discard a record whose log is absent.
  await timer.run('projection-cache', () => dropProjectionCache(ctx, sessionId))
  return Response.json({ ok: true })
}

/**
 * Finish a Session whose stored log is already gone but which the registry or
 * the process still holds — what an earlier delete left behind.
 * @param ctx - Host context.
 * @param sessionId - Session without a stored log.
 * @param title - Row title kept in the trash manifest.
 * @param timer - Phase timer for the log line.
 * @returns `alreadyGone` success, or `not-found` when nothing references the Session.
 */
async function releaseGone(ctx, sessionId, title, timer) {
  const registry = ctx.workspaceRegistry
  const live = isLive(ctx, sessionId)
  const referenced = registry.archivedSessionIds.includes(sessionId)
    || registry.pinnedSessionIds.includes(sessionId)
    || registry.list().some(workspace => workspace.sessionIds.includes(sessionId))
  if (!live && !referenced) return refusal(404, 'not-found')

  await timer.run('detach', () => detachFromWorkspaces(registry, sessionId))
  if (live) {
    await timer.run('archive', () => registry.archiveSession(sessionId))
    // The startup pass only releases archive entries that have a trash entry.
    await writeManifest(ctx, join(defaultTrashRoot(), `${timestamp()}-${sessionId}`), { sessionId, title, sourceDir: null })
  } else {
    await timer.run('archive-entry', async () => {
      await registry.unpinSession(sessionId)
      await registry.unarchiveSession(sessionId)
    })
  }
  return Response.json({ ok: true, alreadyGone: true })
}

/**
 * Release the archive entries of deleted Sessions that are no longer live: a
 * Session deleted while live stays archived until the process lets it go.
 * Only Sessions with a trash entry are touched, so archived Sessions this
 * plugin never deleted keep their state.
 * @param ctx - Host context.
 */
export async function releaseDeletedArchives(ctx) {
  const registry = ctx.workspaceRegistry
  if (registry.archivedSessionIds.length === 0) return
  let entries
  try {
    entries = await fs.readdir(defaultTrashRoot())
  } catch (error) {
    if (error.code === 'ENOENT') return
    throw error
  }
  const trashed = new Set(entries.map(entry => TRASH_ENTRY.exec(entry)?.[1]).filter(id => id !== undefined))
  const released = []
  for (const sessionId of [...registry.archivedSessionIds]) {
    if (!trashed.has(sessionId) || isLive(ctx, sessionId)) continue
    if (await ctx.sessionPersistence.stat(sessionId) !== undefined) continue
    await registry.unarchiveSession(sessionId)
    released.push(sessionId)
  }
  if (released.length > 0) ctx.logger.info(`session-delete: released the archive entries of deleted sessions ${released.join(', ')}`)
}

/**
 * Leave the archive set unless the Session is still live in this process.
 * @param ctx - Host context.
 * @param sessionId - Session whose log is already in the trash.
 */
async function settleArchiveEntry(ctx, sessionId) {
  if (isLive(ctx, sessionId)) return
  await ctx.workspaceRegistry.unarchiveSession(sessionId)
}

/**
 * Put the Session back into its pre-delete archive state after a failed delete.
 * @param ctx - Host context.
 * @param sessionId - Session whose archive entry this request wrote.
 * @param wasArchived - Whether it was already archived before this request.
 */
async function restoreArchive(ctx, sessionId, wasArchived) {
  if (wasArchived) return
  await ctx.workspaceRegistry.unarchiveSession(sessionId).catch((error) => {
    ctx.logger.warn(`session-delete: could not unarchive "${sessionId}" after a failed delete: ${messageOf(error)}`)
  })
}

/**
 * Remove the Session from every workspace account through the registry entities,
 * which keep their cached record in step with the domain.
 * @param registry - The workspace registry.
 * @param sessionId - Session leaving the sidebar.
 */
async function detachFromWorkspaces(registry, sessionId) {
  for (const workspace of registry.list()) {
    if (workspace.sessionIds.includes(sessionId)) await workspace.detachSession(sessionId)
  }
}

/**
 * Move a Session directory, retrying the brief locks Windows reports as EPERM/EBUSY/EACCES.
 * @param from - The Session directory.
 * @param to - Its trash entry.
 */
async function moveDirectory(from, to) {
  await fs.mkdir(dirname(to), { recursive: true })
  for (const wait of [...MOVE_RETRY_DELAYS_MS, undefined]) {
    try {
      await fs.rename(from, to)
      return
    } catch (error) {
      if (wait === undefined || !TRANSIENT_MOVE_CODES.has(error.code)) throw error
      await delay(wait)
    }
  }
}

/**
 * Write the recovery manifest of one trash entry. Recovery metadata only: a
 * failed write must not undo the deletion.
 * @param ctx - Host context.
 * @param trashDir - The trash entry.
 * @param entry - Session id, title, and original directory (`null` when it had none).
 */
async function writeManifest(ctx, trashDir, entry) {
  try {
    await fs.mkdir(trashDir, { recursive: true })
    await fs.writeFile(join(trashDir, 'manifest.json'), `${JSON.stringify({
      schemaVersion: 1,
      ...entry,
      deletedAt: new Date().toISOString(),
    }, null, 2)}\n`)
  } catch (error) {
    ctx.logger.warn(`session-delete: could not write the trash manifest for "${entry.sessionId}": ${messageOf(error)}`)
  }
}

/**
 * Drop the Session's derived projection checkpoint when that domain is open.
 * @param ctx - Host context exposing the open domain facility.
 * @param sessionId - Session whose cache record is stale.
 */
async function dropProjectionCache(ctx, sessionId) {
  const domain = ctx.storageDomain.get('session_projcache')
  if (domain === undefined) return
  await domain.table('sessions').delete(sessionId)
}

/**
 * Whether the process store still holds the Session.
 * @param ctx - Host context; the `sessions` store is optional in a composition.
 * @param sessionId - Session to look up.
 * @returns Whether it is live.
 */
function isLive(ctx, sessionId) {
  return ctx.get('sessions')?.get(sessionId) !== undefined
}

/**
 * Trash folder of the default layout, `<dsh home>/session-trash`, for Sessions
 * without a stored directory and for the startup pass.
 * @returns Its absolute path.
 */
function defaultTrashRoot() {
  const dshHome = process.env.DSH_HOME?.trim() || join(homedir(), '.dsh')
  return join(dshHome, TRASH)
}

/**
 * The activity families a running Session reported.
 * @param error - The registry's WorkspaceActiveSessionError.
 * @returns Comma-separated kinds, for the failure's detail field.
 */
function activityKinds(error) {
  const activity = Array.isArray(error.activity) ? error.activity : []
  return activity.map(entry => typeof entry.kind === 'string' ? entry.kind : 'activity').join(',')
}

/**
 * Times the phases of one delete for its log line.
 * @returns `run(phase, fn)`, the phase in progress, and a `phase Nms, …, total Nms` summary.
 */
function phaseTimer() {
  const started = performance.now()
  const phases = []
  let current = 'request'
  return {
    async run(phase, fn) {
      current = phase
      const begin = performance.now()
      try {
        return await fn()
      } finally {
        phases.push(`${phase} ${Math.round(performance.now() - begin)}ms`)
      }
    },
    current: () => current,
    summary: () => [...phases, `total ${Math.round(performance.now() - started)}ms`].join(', '),
  }
}

/**
 * Trash entry prefix: one lexical timestamp, `20261123T133541887Z`.
 * @returns The current UTC instant in that form.
 */
function timestamp() {
  return new Date().toISOString().replace(/[-:.]/g, '')
}

/**
 * One refusal body carrying a stable code the Client localizes.
 * @param status - HTTP status.
 * @param code - Machine-readable refusal kind.
 * @param detail - Optional underlying failure text.
 * @returns The JSON response.
 */
function refusal(status, code, detail) {
  return Response.json(detail === undefined ? { ok: false, code } : { ok: false, code, detail }, { status })
}

/**
 * The message of a thrown value.
 * @param error - Anything a promise rejected with.
 * @returns Its message, or the stringified value.
 */
function messageOf(error) {
  return error instanceof Error ? error.message : String(error)
}
