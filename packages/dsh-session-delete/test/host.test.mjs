import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import fs from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { mock, test } from 'node:test'
import { apply, releaseDeletedArchives } from '../index.js'

/** One disposable fixture root; it doubles as the DSH home whose session-trash the plugin scans. */
async function fixture() {
  const root = await fs.mkdtemp(join(tmpdir(), 'dsh-session-delete-'))
  const sessionsRoot = join(root, 'sessions')
  const project = join(sessionsRoot, '--workspace--')
  process.env.DSH_HOME = root
  return { root, sessionsRoot, project }
}

/**
 * A workspace registry with the caching semantics of `@deepseek-ai/dsh-workspace`:
 * the global state is cached and only `setState` refreshes it, and every entity
 * caches its record and only refreshes it through its own mutation. A write that
 * goes around the registry straight into the domain therefore leaves the caches
 * stale, and the next registry write puts the stale state back on disk.
 */
function fakeRegistry(domain, options) {
  let cached = structuredClone(domain.global)
  const entities = new Map()
  for (const id of cached.workspaceIds) {
    const entity = {
      id,
      record: structuredClone(domain.table.get(id)),
      get sessionIds() { return this.record.sessionIds },
      async detachSession(sessionId) {
        if (options.detachFails === true) throw new Error('domain write failed')
        const current = domain.table.get(id)
        if (!current.sessionIds.includes(sessionId)) return
        const next = { ...current, sessionIds: current.sessionIds.filter(candidate => candidate !== sessionId), updatedAt: new Date().toISOString() }
        domain.table.set(id, next)
        this.record = structuredClone(next)
      },
    }
    entities.set(id, entity)
  }
  async function setState(next) {
    domain.global = structuredClone(next)
    cached = next
  }
  return {
    archiveCalls: [],
    unarchiveCalls: [],
    get archivedSessionIds() { return cached.archivedSessionIds },
    get pinnedSessionIds() { return cached.pinnedSessionIds },
    list() { return cached.workspaceIds.map(id => entities.get(id)) },
    async archiveSession(id) {
      this.archiveCalls.push(id)
      if (cached.archivedSessionIds.includes(id)) return
      if (options.active === true) {
        const error = new Error(`cannot archive session '${id}': the session is active (turn)`)
        error.name = 'WorkspaceActiveSessionError'
        error.activity = [{ kind: 'turn' }]
        throw error
      }
      await setState({
        ...cached,
        archivedSessionIds: [...cached.archivedSessionIds, id],
        pinnedSessionIds: cached.pinnedSessionIds.filter(candidate => candidate !== id),
      })
    },
    async unarchiveSession(id) {
      this.unarchiveCalls.push(id)
      if (!cached.archivedSessionIds.includes(id)) return
      await setState({ ...cached, archivedSessionIds: cached.archivedSessionIds.filter(candidate => candidate !== id) })
    },
    async pinSession(id) {
      if (cached.pinnedSessionIds.includes(id)) return
      await setState({ ...cached, pinnedSessionIds: [id, ...cached.pinnedSessionIds] })
    },
    async unpinSession(id) {
      if (!cached.pinnedSessionIds.includes(id)) return
      await setState({ ...cached, pinnedSessionIds: cached.pinnedSessionIds.filter(candidate => candidate !== id) })
    },
  }
}

/** Build the fake Host context the production `apply` registers on. */
function hostContext(fixture, sessionId, state = {}) {
  const sessionDir = join(fixture.project, sessionId)
  const artifacts = new Map(state.artifacts ?? [[sessionId, join(sessionDir, 'session.v4.jsonl.zstd')]])
  const live = new Set(state.live ?? [])
  const domain = {
    table: new Map(state.workspaces ?? [
      ['ws-a', { path: 'D:\\work', title: 'work', sessionIds: [sessionId, 'session-other'], createdAt: 'x', updatedAt: 'x' }],
      ['ws-b', { path: 'D:\\other', title: 'other', sessionIds: ['session-other'], createdAt: 'x', updatedAt: 'x' }],
    ]),
    global: state.global ?? {
      initialized: true,
      workspaceIds: ['ws-a', 'ws-b'],
      archivedSessionIds: ['session-other'],
      pinnedSessionIds: [sessionId],
    },
  }
  const registry = fakeRegistry(domain, state)
  const deleted = []
  const routes = []
  const logs = { info: [], warn: [] }
  const directWrites = []
  const ctx = {
    effect(fn) { return fn() },
    get(name) {
      if (name !== 'sessions') return undefined
      return { get: id => (live.has(id) ? { header: { id } } : undefined) }
    },
    logger: {
      info: message => logs.info.push(message),
      warn: message => logs.warn.push(message),
      error: message => logs.warn.push(message),
    },
    connection: { fetch: { register(route) { routes.push(route); return async () => {} } } },
    workspaceRegistry: registry,
    sessionPersistence: {
      async stat(id) {
        // An unmaterialized Session exists only in memory; it is gone once the process lets it go.
        if (state.unmaterialized === true && id === sessionId) return live.has(id) ? { header: { id }, revision: 'r' } : undefined
        const path = artifacts.get(id)
        if (path === undefined || !existsSync(path)) return undefined
        return { header: { id }, revision: 'r', location: { kind: 'jsonl', path } }
      },
    },
    storageDomain: {
      get(name) {
        if (name === 'session_projcache') {
          return { table: () => ({ async delete(id) { deleted.push(id); return true } }) }
        }
        if (name !== 'workspace') return undefined
        // The raw domain: writes here bypass the registry caches, exactly like the real facility.
        return {
          table: () => ({
            entries: () => domain.table.entries(),
            async update(id, change) {
              directWrites.push(`table:${id}`)
              domain.table.set(id, change(domain.table.get(id)))
              return domain.table.get(id)
            },
          }),
          global: {
            get: () => domain.global,
            async set(next) {
              directWrites.push('global')
              domain.global = next
            },
          },
        }
      },
    },
  }
  apply(ctx)
  return { ctx, routes, registry, domain, deleted, logs, live, directWrites, sessionDir }
}

/** POST one delete request through the registered route. */
async function post(routes, body) {
  const route = routes.find(candidate => candidate.path === '/api/session-delete/delete')
  assert.ok(route, 'delete route registered')
  const response = await route.fetch(new Request('http://127.0.0.1:1/api/session-delete/delete', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  }))
  return { status: response.status, body: await response.json() }
}

/** Write one stored Session log into the fixture. */
async function writeSession(sessionDir) {
  await fs.mkdir(sessionDir, { recursive: true })
  await fs.writeFile(join(sessionDir, 'session.v4.jsonl.zstd'), 'log')
}

/** Whether any workspace the registry lists still accounts for the session. */
function accounted(registry, sessionId) {
  return registry.list().some(workspace => workspace.sessionIds.includes(sessionId))
}

test('deletes an idle session through the registry so its caches never keep it', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-abc'
  const { routes, registry, domain, deleted, logs, directWrites, sessionDir } = hostContext(fixtureRoot, sessionId)
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId, title: 'Example' })
  assert.equal(result.status, 200)
  assert.deepEqual(result.body, { ok: true })

  assert.deepEqual(registry.archiveCalls, [sessionId], 'idle session is archived first')
  assert.equal(existsSync(sessionDir), false)
  const entries = await fs.readdir(join(fixtureRoot.root, 'session-trash'))
  assert.equal(entries.length, 1)
  assert.match(entries[0], new RegExp(`^\\d{8}T\\d{9}Z-${sessionId}$`))
  const manifest = JSON.parse(await fs.readFile(join(fixtureRoot.root, 'session-trash', entries[0], 'manifest.json'), 'utf8'))
  assert.equal(manifest.sessionId, sessionId)
  assert.equal(manifest.title, 'Example')
  assert.equal(manifest.sourceDir, sessionDir)

  // What a reloaded sidebar reads: the registry's own projection.
  assert.equal(accounted(registry, sessionId), false, 'no workspace lists the deleted session')
  assert.deepEqual(registry.archivedSessionIds, ['session-other'], 'the deleted session left the archive set')
  assert.deepEqual(registry.pinnedSessionIds, [])
  assert.deepEqual(domain.table.get('ws-a').sessionIds, ['session-other'])
  assert.deepEqual(directWrites, [], 'nothing writes the workspace domain behind the registry')
  assert.deepEqual(deleted, [sessionId])
  assert.ok(logs.info.some(line => line.includes(sessionId) && /total \d+ms/.test(line)), 'one timing line per delete')

  // Regression: the next unrelated registry write used to put the stale archive set back on disk.
  await registry.pinSession('session-third')
  assert.equal(domain.global.archivedSessionIds.includes(sessionId), false)
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deletes an already archived session and leaves no archive entry', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-archived'
  const { routes, registry, sessionDir } = hostContext(fixtureRoot, sessionId, {
    global: { initialized: true, workspaceIds: ['ws-a'], archivedSessionIds: [sessionId], pinnedSessionIds: [] },
    workspaces: [['ws-a', { path: 'D:\\work', title: 'work', sessionIds: [sessionId], createdAt: 'x', updatedAt: 'x' }]],
  })
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.deepEqual(registry.archiveCalls, [sessionId])
  assert.deepEqual(registry.archivedSessionIds, [])
  assert.equal(accounted(registry, sessionId), false)
  assert.equal(existsSync(sessionDir), false)
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deletes a legacy session stored under a bare UUID', async () => {
  const fixtureRoot = await fixture()
  const sessionId = '27c4ba36-9acf-4559-849d-0636f9de4ade'
  const { routes, registry, sessionDir } = hostContext(fixtureRoot, sessionId)
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.deepEqual(result.body, { ok: true })
  assert.equal(existsSync(sessionDir), false)
  assert.equal(accounted(registry, sessionId), false)
  assert.equal(registry.archivedSessionIds.includes(sessionId), false)
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('moves every format generation out with the session directory', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-generations'
  const { routes, sessionDir } = hostContext(fixtureRoot, sessionId)
  await writeSession(sessionDir)
  await fs.writeFile(join(sessionDir, 'session.jsonl'), 'old generation')
  await fs.writeFile(join(sessionDir, 'session.v3.jsonl'), 'older generation')

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.equal(existsSync(sessionDir), false)
  const entries = await fs.readdir(join(fixtureRoot.root, 'session-trash'))
  assert.equal(entries.length, 1)
  const moved = join(fixtureRoot.root, 'session-trash', entries[0])
  assert.deepEqual((await fs.readdir(moved)).sort(), ['manifest.json', 'session.jsonl', 'session.v3.jsonl', 'session.v4.jsonl.zstd'])
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('keeps a session that is still live in this process archived until DSH restarts', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-live'
  const { ctx, routes, registry, live, sessionDir } = hostContext(fixtureRoot, sessionId, { live: [sessionId] })
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.equal(existsSync(sessionDir), false)
  assert.equal(accounted(registry, sessionId), false, 'detached from every workspace')
  assert.ok(registry.archivedSessionIds.includes(sessionId), 'still archived: hidden and blocked from running steps')

  // After a restart the session is no longer live and its log is gone: the startup pass releases it.
  live.delete(sessionId)
  await releaseDeletedArchives(ctx)
  assert.deepEqual(registry.archivedSessionIds, ['session-other'])
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('the startup pass leaves archived sessions it did not delete alone', async () => {
  const fixtureRoot = await fixture()
  const { ctx, registry } = hostContext(fixtureRoot, 'session-unused', {
    global: { initialized: true, workspaceIds: [], archivedSessionIds: ['session-gone-elsewhere'], pinnedSessionIds: [] },
    workspaces: [],
  })
  await releaseDeletedArchives(ctx)
  assert.deepEqual(registry.archivedSessionIds, ['session-gone-elsewhere'], 'no trash entry, so not ours to release')
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deleting a session whose log is already gone cleans the registry instead of failing', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-ghost'
  // What v1.0.3 left behind: the log moved away, yet the session is archived and accounted.
  const { routes, registry } = hostContext(fixtureRoot, sessionId, {
    global: { initialized: true, workspaceIds: ['ws-a'], archivedSessionIds: [sessionId], pinnedSessionIds: [] },
    workspaces: [['ws-a', { path: 'D:\\work', title: 'work', sessionIds: [sessionId], createdAt: 'x', updatedAt: 'x' }]],
  })
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.deepEqual(result.body, { ok: true, alreadyGone: true })
  assert.deepEqual(registry.archivedSessionIds, [])
  assert.equal(accounted(registry, sessionId), false)
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('reports an unknown session that nothing references', async () => {
  const fixtureRoot = await fixture()
  const { routes, registry } = hostContext(fixtureRoot, 'session-missing', {
    artifacts: new Map(),
    workspaces: [],
    global: { initialized: true, workspaceIds: [], archivedSessionIds: [], pinnedSessionIds: [] },
  })
  const result = await post(routes, { sessionId: 'session-missing' })
  assert.equal(result.status, 404)
  assert.equal(result.body.code, 'not-found')
  assert.deepEqual(registry.archiveCalls, [])
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('refuses a session whose work is still running', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-running'
  const { routes, registry, sessionDir } = hostContext(fixtureRoot, sessionId, { active: true })
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 409)
  assert.equal(result.body.code, 'active')
  assert.equal(result.body.detail, 'turn')
  assert.deepEqual(registry.archiveCalls, [sessionId])
  assert.deepEqual(registry.unarchiveCalls, [])
  assert.equal(existsSync(sessionDir), true)
  assert.equal(existsSync(join(fixtureRoot.root, 'session-trash')), false)
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('refuses an artifact outside a session directory before archiving', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-weird'
  const artifact = join(fixtureRoot.root, 'elsewhere', 'not-a-session-dir', 'log.zstd')
  await fs.mkdir(join(fixtureRoot.root, 'elsewhere', 'not-a-session-dir'), { recursive: true })
  await fs.writeFile(artifact, 'log')
  const { routes, registry } = hostContext(fixtureRoot, sessionId, { artifacts: new Map([[sessionId, artifact]]) })
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 409)
  assert.equal(result.body.code, 'unsupported-layout')
  assert.deepEqual(registry.archiveCalls, [])
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('rejects malformed session ids', async () => {
  const fixtureRoot = await fixture()
  const { routes } = hostContext(fixtureRoot, 'session-ok')
  for (const sessionId of ['', '../escape', 'session-..', 'other-1']) {
    const result = await post(routes, { sessionId })
    assert.equal(result.status, 400, sessionId)
    assert.equal(result.body.code, 'bad-request')
  }
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('retries a move that Windows briefly refuses', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-locked-briefly'
  const { routes, sessionDir } = hostContext(fixtureRoot, sessionId)
  await writeSession(sessionDir)
  const realRename = fs.rename
  let calls = 0
  const renameMock = mock.method(fs, 'rename', async (from, to) => {
    calls += 1
    if (calls <= 2) throw Object.assign(new Error('EPERM: operation not permitted, rename'), { code: 'EPERM' })
    return realRename(from, to)
  })
  try {
    const result = await post(routes, { sessionId })
    assert.equal(result.status, 200)
    assert.equal(calls, 3)
    assert.equal(existsSync(sessionDir), false)
  } finally {
    renameMock.mock.restore()
  }
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('restores the archive state when the move keeps failing', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-move-fails'
  const { routes, registry, sessionDir } = hostContext(fixtureRoot, sessionId)
  await writeSession(sessionDir)
  const renameMock = mock.method(fs, 'rename', async () => {
    throw Object.assign(new Error('EPERM: operation not permitted, rename'), { code: 'EPERM' })
  })
  try {
    const result = await post(routes, { sessionId })
    assert.equal(result.status, 500)
    assert.equal(result.body.code, 'failed')
    assert.match(result.body.detail, /EPERM/)
    assert.equal(renameMock.mock.callCount(), 5)
  } finally {
    renameMock.mock.restore()
  }
  assert.deepEqual(registry.unarchiveCalls, [sessionId])
  assert.deepEqual(registry.archivedSessionIds, ['session-other'])
  assert.ok(accounted(registry, sessionId), 'still in its workspace')
  assert.equal(existsSync(sessionDir), true)
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('restores the log and the archive state when the workspace detach fails', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-detach-fails'
  const { routes, registry, sessionDir } = hostContext(fixtureRoot, sessionId, { detachFails: true })
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 500)
  assert.equal(result.body.code, 'failed')
  assert.equal(existsSync(sessionDir), true)
  assert.deepEqual(await fs.readdir(join(fixtureRoot.root, 'session-trash')), [])
  assert.deepEqual(registry.unarchiveCalls, [sessionId])
  assert.deepEqual(registry.archivedSessionIds, ['session-other'])
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deletes an unmaterialized blank session and releases it after a restart', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-blank'
  // A blank session exists only in memory, so it is always live when deleted.
  const { ctx, routes, registry, live, deleted } = hostContext(fixtureRoot, sessionId, { unmaterialized: true, live: [sessionId] })
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.equal(accounted(registry, sessionId), false)
  assert.ok(registry.archivedSessionIds.includes(sessionId))
  assert.deepEqual(deleted, [sessionId])
  const entries = await fs.readdir(join(fixtureRoot.root, 'session-trash'))
  assert.equal(entries.length, 1, 'a manifest-only trash entry records the deletion')

  live.delete(sessionId)
  await releaseDeletedArchives(ctx)
  assert.deepEqual(registry.archivedSessionIds, ['session-other'])
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deletes a session that belongs to no workspace', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-orphan'
  const { routes, registry, deleted, sessionDir } = hostContext(fixtureRoot, sessionId, {
    workspaces: [],
    global: { initialized: true, workspaceIds: [], archivedSessionIds: [], pinnedSessionIds: [] },
  })
  await writeSession(sessionDir)
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.equal(existsSync(sessionDir), false)
  assert.deepEqual(registry.archivedSessionIds, [])
  assert.deepEqual(deleted, [sessionId])
  await fs.rm(fixtureRoot.root, { recursive: true, force: true })
})
