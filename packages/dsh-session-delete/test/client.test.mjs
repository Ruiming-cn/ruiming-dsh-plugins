import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import vm from 'node:vm'

/** Minimal React surface the bundle calls without rendering. */
function reactStub() {
  return {
    createElement: (type, props, ...children) => ({ type, props: props ?? {}, children }),
    useState: initial => [initial, () => {}],
    useRef: initial => ({ current: initial ?? null }),
    useEffect: () => {},
    useSyncExternalStore: (_subscribe, getSnapshot) => getSnapshot(),
  }
}

/** Load client.js as the classic script the page executes and return its registration. */
async function loadBundle() {
  const source = await readFile(new URL('../client.js', import.meta.url), 'utf8')
  let registration
  vm.runInNewContext(source, {
    window: { __ModuleLoader__: { load(value) { registration = value } } },
    document: { baseURI: 'http://127.0.0.1:1/' },
  }, { filename: 'client.js' })
  assert.ok(registration, 'bundle registers a factory')
  return registration
}

/** Apply the bundle against recording slot and locale services. */
async function mount() {
  const registration = await loadBundle()
  const bundle = registration.factory(spec => {
    assert.equal(spec, 'react')
    return reactStub()
  })
  const registrations = []
  const injected = []
  const ctx = {
    effect(fn) { return fn() },
    locale: { register: () => () => {}, bind: () => key => key },
    slots: {
      inject(key, callback) { injected.push(key); callback(); return () => {} },
      register(options, component) { registrations.push({ options, component }); return () => {} },
    },
  }
  bundle.apply(ctx)
  return { bundle, registrations, injected }
}

test('registers the session menu row and the frame-wide dialog', async () => {
  const { bundle, registrations, injected } = await mount()
  assert.deepEqual([...bundle.inject], ['slots', 'locale'])
  assert.deepEqual(injected, ['sidebar.workspaces.session.menu.item', 'shell.overlay'])
  const menu = registrations.find(entry => entry.options.name === 'sidebar.workspaces.session.menu.item')
  assert.ok(menu, 'menu row registered')
  assert.equal(menu.options.id, 'session-delete')
  assert.equal(menu.options.order, 100)
  const dialog = registrations.find(entry => entry.options.name === 'shell.overlay')
  assert.ok(dialog, 'dialog seat registered')
  assert.equal(dialog.options.id, 'session-delete-dialog')
})

test('clicking the row dismisses the menu and raises the confirmation', async () => {
  const { registrations } = await mount()
  const menu = registrations.find(entry => entry.options.name === 'sidebar.workspaces.session.menu.item')
  const dialog = registrations.find(entry => entry.options.name === 'shell.overlay')
  const t = key => key

  assert.equal(dialog.component({ t }), null, 'no dialog until a request exists')

  let menuOpen
  const row = menu.component({
    sessionId: 'session-x',
    displayTitle: 'Example session',
    useMenuOpenState: () => [true, open => { menuOpen = open }],
    t,
  })
  assert.equal(row.props.role, 'menuitem')
  row.props.onClick({ stopPropagation() {} })
  assert.equal(menuOpen, false, 'menu dismissed')

  const seated = dialog.component({ t })
  assert.equal(typeof seated.type, 'function', 'request reaches the dialog')
  const backdrop = seated.type(seated.props)
  const card = backdrop.children[0]
  assert.equal(card.props.role, 'dialog')
  assert.equal(card.props['aria-modal'], 'true')

  const actions = card.children[4]
  const cancel = actions.children[0]
  cancel.props.onClick()
  assert.equal(dialog.component({ t }), null, 'cancel clears the request')
})
