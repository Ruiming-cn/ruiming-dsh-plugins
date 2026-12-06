import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { apply } from '../index.js'

/** One disposable fixture root. */
async function fixture() {
  const root = await mkdtemp(join(tmpdir(), 'dsh-session-delete-'))
  const sessionsRoot = join(root, 'sessions')
  const project = join(sessionsRoot, '--workspace--')
  return { root, sessionsRoot, project }
}

/** Build the fake Host context the production `apply` registers on. */
function hostContext(fixture, sessionId, state = {}) {
  const sessionDir = join(fixture.project, sessionId)
  const artifacts = new Map(state.artifacts ?? [[sessionId, join(sessionDir, 'session.v4.jsonl.zstd')]])
  const workspaces = new Map(state.workspaces ?? [
    ['ws-a', { path: 'D:\\work', title: 'work', sessionIds: [sessionId, 'session-other'], createdAt: 'x', updatedAt: 'x' }],
    ['ws-b', { path: 'D:\\other', title: 'other', sessionIds: ['session-other'], createdAt: 'x', updatedAt: 'x' }],
  ])
  const globalState = state.global ?? {
    initialized: true,
    workspaceIds: ['ws-a', 'ws-b'],
    archivedSessionIds: ['session-other'],
    pinnedSessionIds: [sessionId],
  }
  const deleted = []
  const routes = []
  const warnings = []
  const registry = {
    get archivedSessionIds() { return globalState.archivedSessionIds },
    archiveCalls: [],
    unarchiveCalls: [],
    async archiveSession(id) {
      this.archiveCalls.push(id)
      if (state.active === true) {
        const error = new Error(`cannot archive session '${id}': the session is active (turn)`)
        error.name = 'WorkspaceActiveSessionError'
        error.activity = [{ kind: 'turn' }]
        throw error
      }
      if (!globalState.archivedSessionIds.includes(id)) {
        globalState.archivedSessionIds = [...globalState.archivedSessionIds, id]
      }
    },
    async unarchiveSession(id) {
      this.unarchiveCalls.push(id)
      globalState.archivedSessionIds = globalState.archivedSessionIds.filter(candidate => candidate !== id)
    },
  }
  const ctx = {
    effect(fn) { return fn() },
    logger: { warn: message => warnings.push(message), error: message => warnings.push(message) },
    connection: { fetch: { register(route) { routes.push(route); return async () => {} } } },
    workspaceRegistry: registry,
    sessionPersistence: {
      async stat(id) {
        if (state.unmaterialized === true) {
          return id === sessionId ? { header: { id }, revision: 'r' } : undefined
        }
        const path = artifacts.get(id)
        return path === undefined ? undefined : { header: { id }, revision: 'r', location: { kind: 'jsonl', path } }
      },
    },
    storageDomain: {
      get(name) {
        if (name === 'session_projcache') {
          return { table: () => ({ async delete(id) { deleted.push(id); return true } }) }
        }
        if (name !== 'workspace') return undefined
        return {
          table: () => ({
            entries: () => workspaces.entries(),
            async update(id, change) {
              if (state.detachFails === true) throw new Error('domain write failed')
              const current = workspaces.get(id)
              if (current === undefined) throw Object.assign(new Error('missing key'), { code: 'missing-key' })
              workspaces.set(id, change(current))
              return workspaces.get(id)
            },
          }),
          global: {
            get: () => globalState,
            async set(next) {
              if (state.detachFails === true) throw new Error('domain write failed')
              Object.assign(globalState, next)
            },
          },
        }
      },
    },
  }
  apply(ctx)
  return { ctx, routes, registry, workspaces, globalState, deleted, warnings, sessionDir }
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
  await mkdir(sessionDir, { recursive: true })
  await writeFile(join(sessionDir, 'session.v4.jsonl.zstd'), 'log')
}

test('archives, moves the log to the trash folder, and detaches the session everywhere', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-abc'
  const { routes, registry, workspaces, globalState, deleted, sessionDir } = hostContext(fixtureRoot, sessionId)
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId, title: 'Example' })
  assert.equal(result.status, 200)
  assert.deepEqual(result.body, { ok: true })

  assert.deepEqual(registry.archiveCalls, [sessionId], 'idle session is archived first')
  assert.deepEqual(registry.unarchiveCalls, [])
  assert.equal(existsSync(sessionDir), false)
  const entries = await readdir(join(fixtureRoot.root, 'session-trash'))
  assert.equal(entries.length, 1)
  assert.match(entries[0], new RegExp(`^\\d{8}T\\d{9}Z-${sessionId}$`))
  const manifest = JSON.parse(await readFile(join(fixtureRoot.root, 'session-trash', entries[0], 'manifest.json'), 'utf8'))
  assert.equal(manifest.sessionId, sessionId)
  assert.equal(manifest.title, 'Example')
  assert.equal(manifest.sourceDir, sessionDir)

  assert.deepEqual(workspaces.get('ws-a').sessionIds, ['session-other'])
  assert.deepEqual(workspaces.get('ws-b').sessionIds, ['session-other'])
  assert.notEqual(workspaces.get('ws-a').updatedAt, 'x')
  assert.deepEqual(globalState.archivedSessionIds, ['session-other'])
  assert.deepEqual(globalState.pinnedSessionIds, [])
  assert.deepEqual(deleted, [sessionId])
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deletes an already archived session without touching the archive state', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-archived'
  const { routes, registry, globalState, sessionDir } = hostContext(fixtureRoot, sessionId, {
    global: {
      initialized: true,
      workspaceIds: ['ws-a'],
      archivedSessionIds: [sessionId],
      pinnedSessionIds: [],
    },
  })
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.deepEqual(registry.archiveCalls, [])
  assert.deepEqual(registry.unarchiveCalls, [])
  assert.deepEqual(globalState.archivedSessionIds, [])
  assert.equal(existsSync(sessionDir), false)
  await rm(fixtureRoot.root, { recursive: true, force: true })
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
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('reports a missing stored log instead of archiving anything', async () => {
  const fixtureRoot = await fixture()
  const { routes, registry } = hostContext(fixtureRoot, 'session-missing', { artifacts: new Map() })
  const result = await post(routes, { sessionId: 'session-missing' })
  assert.equal(result.status, 404)
  assert.equal(result.body.code, 'not-found')
  assert.deepEqual(registry.archiveCalls, [])
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('refuses an artifact outside a session directory before archiving', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-weird'
  const artifact = join(fixtureRoot.root, 'elsewhere', 'not-a-session-dir', 'log.zstd')
  const { routes, registry } = hostContext(fixtureRoot, sessionId, { artifacts: new Map([[sessionId, artifact]]) })
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 409)
  assert.equal(result.body.code, 'unsupported-layout')
  assert.deepEqual(registry.archiveCalls, [])
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('rejects malformed session ids', async () => {
  const fixtureRoot = await fixture()
  const { routes } = hostContext(fixtureRoot, 'session-ok')
  for (const sessionId of ['', '../escape', 'session-..', 'other-1']) {
    const result = await post(routes, { sessionId })
    assert.equal(result.status, 400, sessionId)
    assert.equal(result.body.code, 'bad-request')
  }
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('unarchives again when the stored log cannot be moved', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-move-fails'
  const { routes, registry, globalState } = hostContext(fixtureRoot, sessionId)
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 500)
  assert.equal(result.body.code, 'failed')
  assert.deepEqual(registry.archiveCalls, [sessionId])
  assert.deepEqual(registry.unarchiveCalls, [sessionId])
  assert.deepEqual(globalState.archivedSessionIds, ['session-other'])
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('restores the log and the archive state when the workspace detach fails', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-detach-fails'
  const { routes, registry, globalState, sessionDir } = hostContext(fixtureRoot, sessionId, { detachFails: true })
  await writeSession(sessionDir)

  const result = await post(routes, { sessionId })
  assert.equal(result.status, 500)
  assert.equal(result.body.code, 'failed')
  assert.equal(existsSync(sessionDir), true)
  assert.deepEqual(await readdir(join(fixtureRoot.root, 'session-trash')), [])
  assert.deepEqual(registry.unarchiveCalls, [sessionId])
  assert.deepEqual(globalState.archivedSessionIds, ['session-other'])
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deletes an unmaterialized blank session from the registry', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-blank'
  const { routes, registry, workspaces, globalState, deleted } = hostContext(fixtureRoot, sessionId, { unmaterialized: true })
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.deepEqual(registry.archiveCalls, [sessionId])
  assert.deepEqual(workspaces.get('ws-a').sessionIds, ['session-other'])
  assert.deepEqual(globalState.archivedSessionIds, ['session-other'])
  assert.deepEqual(deleted, [sessionId])
  assert.equal(existsSync(join(fixtureRoot.root, 'session-trash')), false)
  await rm(fixtureRoot.root, { recursive: true, force: true })
})

test('deletes a session that belongs to no workspace', async () => {
  const fixtureRoot = await fixture()
  const sessionId = 'session-orphan'
  const { routes, deleted, sessionDir } = hostContext(fixtureRoot, sessionId, {
    workspaces: [],
    global: { initialized: true, workspaceIds: [], archivedSessionIds: [], pinnedSessionIds: [] },
  })
  await writeSession(sessionDir)
  const result = await post(routes, { sessionId })
  assert.equal(result.status, 200)
  assert.equal(existsSync(sessionDir), false)
  assert.deepEqual(deleted, [sessionId])
  await rm(fixtureRoot.root, { recursive: true, force: true })
})
