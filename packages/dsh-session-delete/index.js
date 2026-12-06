/**
 * Host half of session-delete: one authenticated POST route that moves a
 * Session's stored log into the session-trash folder next to the sessions
 * root, then removes the Session from the workspace registry.
 *
 * The persistence seam has no deletion API ("pruning stored sessions is
 * out-of-band backend maintenance"), so this route performs that maintenance
 * through the backend-resolved artifact location and the live Workspace
 * storage domain, whose write chain also publishes the resulting sidebar
 * updates. Web Sessions stay in the process store after their view closes, so
 * "open in a view" cannot be the liveness test; running work is, and archiving
 * first both proves the Session idle and closes any open view of it.
 */
import { mkdir, rename, writeFile } from 'node:fs/promises'
import { basename, dirname, join } from 'node:path'

/** The browser authentication fence, stored logs, Workspace domain, and archive/activity owner. */
export const inject = ['connection', 'sessionPersistence', 'storageDomain', 'workspaceRegistry']

const DELETE_PATH = '/api/session-delete/delete'
/** Sidebar Session identity; also a safe single path segment after `encodeSegment`. */
const SESSION_ID = /^session-[A-Za-z0-9-]+$/

/**
 * Register the delete route inside the Connection authentication fence.
 * @param ctx - Host context providing the route carrier and the stores it edits.
 */
export function apply(ctx) {
  ctx.effect(() => ctx.connection.fetch.register({
    path: DELETE_PATH,
    methods: ['POST'],
    requestBody: 'buffered',
    fetch: request => deleteSession(ctx, request),
  }), 'session-delete: delete route')
}

/**
 * Move one Session out of the sidebar and into the trash folder.
 * @param ctx - Host context.
 * @param request - JSON body `{ sessionId, title }` from the Client.
 * @returns `{ ok: true }`, or `{ ok: false, code, detail? }` with its HTTP status.
 */
async function deleteSession(ctx, request) {
  let body
  try { body = await request.json() } catch { return refusal(400, 'bad-request') }
  const sessionId = body?.sessionId
  if (typeof sessionId !== 'string' || !SESSION_ID.test(sessionId)) return refusal(400, 'bad-request')
  const title = typeof body.title === 'string' ? body.title.slice(0, 500) : ''

  let snapshot
  try {
    snapshot = await ctx.sessionPersistence.stat(sessionId, { signal: request.signal })
  } catch (error) {
    return refusal(500, 'failed', messageOf(error))
  }
  if (snapshot === undefined) return refusal(404, 'not-found')

  // An unmaterialized blank Session has no directory yet; it still leaves the registry.
  const artifact = snapshot.location?.path
  const sessionDir = artifact === undefined ? undefined : dirname(artifact)
  // The backend resolves the artifact; refuse anything that is not exactly one Session directory.
  if (sessionDir !== undefined && basename(sessionDir) !== sessionId) {
    return refusal(409, 'unsupported-layout')
  }

  // Archiving first is the activity gate: the registry refuses while a turn, subagent,
  // job, or schedule still runs. It also closes an open view, because the sidebar clears
  // a current Session that becomes archived; the deletion then drops the archive entry.
  const wasArchived = ctx.workspaceRegistry.archivedSessionIds.includes(sessionId)
  if (!wasArchived) {
    try {
      await ctx.workspaceRegistry.archiveSession(sessionId)
    } catch (error) {
      if (error instanceof Error && error.name === 'WorkspaceActiveSessionError') {
        return refusal(409, 'active', activityKinds(error))
      }
      return refusal(500, 'failed', messageOf(error))
    }
  }

  let moved
  if (sessionDir !== undefined) {
    const sessionsRoot = dirname(dirname(sessionDir))
    const trashRoot = join(dirname(sessionsRoot), 'session-trash')
    const trashDir = join(trashRoot, `${timestamp()}-${sessionId}`)
    try {
      await mkdir(trashRoot, { recursive: true })
      await rename(sessionDir, trashDir)
    } catch (error) {
      await restoreArchive(ctx, sessionId, wasArchived)
      return refusal(500, 'failed', messageOf(error))
    }
    moved = { trashDir, sessionDir }
  }

  try {
    await detachFromWorkspaces(ctx, sessionId)
  } catch (error) {
    if (moved !== undefined) {
      // The sidebar must never list a Session whose log is gone: restore it and report the failure.
      await rename(moved.trashDir, moved.sessionDir).catch((restoreError) => {
        ctx.logger.error(`session-delete: could not restore "${moved.sessionDir}" after a failed workspace detach: ${messageOf(restoreError)}`)
      })
    }
    await restoreArchive(ctx, sessionId, wasArchived)
    return refusal(500, 'failed', messageOf(error))
  }

  if (moved !== undefined) {
    // Recovery metadata only: a failed write must not undo the deletion.
    await writeFile(join(moved.trashDir, 'manifest.json'), `${JSON.stringify({
      schemaVersion: 1,
      sessionId,
      title,
      sourceDir: moved.sessionDir,
      deletedAt: new Date().toISOString(),
    }, null, 2)}\n`).catch((error) => {
      ctx.logger.warn(`session-delete: could not write the trash manifest for "${sessionId}": ${messageOf(error)}`)
    })
  }

  // Derived data: the projection cache and the search index both discard a record whose log is absent.
  await dropProjectionCache(ctx, sessionId).catch((error) => {
    ctx.logger.warn(`session-delete: could not drop the projection cache for "${sessionId}": ${messageOf(error)}`)
  })
  return Response.json({ ok: true })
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
 * The activity families a running Session reported.
 * @param error - The registry's WorkspaceActiveSessionError.
 * @returns Comma-separated kinds, for the failure's detail field.
 */
function activityKinds(error) {
  const activity = Array.isArray(error.activity) ? error.activity : []
  return activity.map(entry => typeof entry.kind === 'string' ? entry.kind : 'activity').join(',')
}

/**
 * Remove the Session from every Workspace's membership and from the archive/pin sets.
 * @param ctx - Host context exposing the open Workspace domain.
 * @param sessionId - Session leaving the sidebar.
 */
async function detachFromWorkspaces(ctx, sessionId) {
  const domain = ctx.storageDomain.get('workspace')
  if (domain === undefined) return
  const table = domain.table('workspaces')
  for (const [workspaceId, record] of table.entries()) {
    if (!record.sessionIds.includes(sessionId)) continue
    await table.update(workspaceId, current => ({
      ...current,
      sessionIds: current.sessionIds.filter(id => id !== sessionId),
      updatedAt: new Date().toISOString(),
    }))
  }
  const state = domain.global.get()
  const archivedSessionIds = state.archivedSessionIds.filter(id => id !== sessionId)
  const pinnedSessionIds = state.pinnedSessionIds.filter(id => id !== sessionId)
  if (archivedSessionIds.length === state.archivedSessionIds.length
    && pinnedSessionIds.length === state.pinnedSessionIds.length) return
  await domain.global.set({ ...state, archivedSessionIds, pinnedSessionIds })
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
