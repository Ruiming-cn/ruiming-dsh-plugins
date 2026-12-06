/**
 * Client half of session-delete: a "Delete session" row in every Session
 * menu and the confirmation dialog that drives the Host route.
 */
window.__ModuleLoader__.load({
  id: 'dsh-session-delete',
  factory(require) {
    const React = require('react')
    const h = React.createElement
    const NS = 'session-delete'

    const zh = {
      'menu.delete': '删除会话',
      'dialog.title': '删除会话',
      'dialog.desc': '「{title}」将从侧边栏移除，会话日志会被移入会话回收站（.dsh/session-trash），需要时可由人工恢复。本次运行中打开过的会话会暂留在“已归档”里，重启 DSH 后消失。',
      'dialog.cancel': '取消',
      'dialog.confirm': '删除',
      'dialog.pending': '正在删除…',
      'error.active': '该会话仍有进行中的工作（对话轮次、子代理、任务或定时任务），请先停止后再删除。',
      'error.not-found': '找不到这个会话，它可能已经被删除。',
      'error.unsupported-layout': '该会话的存储位置与预期不符，已取消删除。',
      'error.bad-request': '请求无效，已取消删除。',
      'error.failed': '删除失败：{detail}',
      'error.network': '无法连接到 Harness：{detail}',
    }
    const en = {
      'menu.delete': 'Delete session',
      'dialog.title': 'Delete session',
      'dialog.desc': '“{title}” leaves the sidebar and its log moves to the session trash folder (.dsh/session-trash), where it can be restored by hand. A session opened since DSH started stays under Archived until DSH restarts.',
      'dialog.cancel': 'Cancel',
      'dialog.confirm': 'Delete',
      'dialog.pending': 'Deleting…',
      'error.active': 'This session still has running work (a turn, subagent, job, or schedule). Stop it, then delete the session.',
      'error.not-found': 'This session no longer exists; it may already be deleted.',
      'error.unsupported-layout': 'This session is stored somewhere unexpected; nothing was deleted.',
      'error.bad-request': 'The request was refused; nothing was deleted.',
      'error.failed': 'Delete failed: {detail}',
      'error.network': 'Could not reach the Harness: {detail}',
    }

    // One pending request shared by the menu row and the frame-wide dialog.
    let pending = null
    const listeners = new Set()
    function setPending(next) {
      pending = next
      for (const listener of listeners) listener()
    }
    function subscribe(listener) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    }
    function readPending() {
      return pending
    }
    function usePending() {
      return React.useSyncExternalStore(subscribe, readPending, readPending)
    }

    const ROW = {
      display: 'flex', alignItems: 'center', width: '100%', boxSizing: 'border-box',
      padding: '7px 8px', border: '0', borderRadius: '6px', background: 'transparent',
      color: 'var(--dsw-alias-state-error-primary)', font: 'inherit', fontSize: '13px',
      lineHeight: '20px', textAlign: 'left', cursor: 'pointer',
    }
    const BACKDROP = {
      position: 'fixed', inset: '0', zIndex: 1000, display: 'flex', alignItems: 'center',
      justifyContent: 'center', padding: '16px', background: 'rgba(0, 0, 0, 0.35)',
    }
    const CARD = {
      boxSizing: 'border-box', width: '420px', maxWidth: '100%', padding: '20px',
      borderRadius: '14px', border: '1px solid var(--dsw-alias-border-l1)',
      background: 'var(--dsw-alias-bg-overlay)', boxShadow: '0 16px 48px rgba(0, 0, 0, 0.28)',
      color: 'var(--dsw-alias-label-primary)',
    }
    const TITLE = { margin: '0 0 8px', fontSize: '15px', lineHeight: '22px', fontWeight: 600 }
    const DESC = {
      margin: '0', fontSize: '13px', lineHeight: '20px',
      color: 'var(--dsw-alias-label-secondary)', overflowWrap: 'anywhere',
    }
    const ALERT = {
      margin: '12px 0 0', fontSize: '12px', lineHeight: '18px',
      color: 'var(--dsw-alias-state-error-primary)',
    }
    const STATUS = {
      margin: '12px 0 0', fontSize: '12px', lineHeight: '18px',
      color: 'var(--dsw-alias-label-secondary)',
    }
    const ACTIONS = { display: 'flex', justifyContent: 'flex-end', gap: '8px', marginTop: '20px' }
    const BUTTON = {
      padding: '6px 14px', borderRadius: '8px', font: 'inherit', fontSize: '13px',
      lineHeight: '20px', cursor: 'pointer',
      border: '1px solid var(--dsw-alias-border-l2)', background: 'transparent',
      color: 'var(--dsw-alias-label-primary)',
    }
    const DANGER = {
      ...BUTTON, border: '1px solid var(--dsw-alias-state-error-primary)',
      background: 'var(--dsw-alias-state-error-primary)', color: '#fff',
    }

    /**
     * One `role="menuitem"` row; the shared menu supplies keyboard navigation.
     * @param props - row owner props, the menu-open hook, and the locale seat.
     * @returns the row button.
     */
    function DeleteMenuItem({ sessionId, displayTitle, useMenuOpenState, t }) {
      const [, setMenuOpen] = useMenuOpenState()
      const [hovered, setHovered] = React.useState(false)
      return h('button', {
        type: 'button',
        role: 'menuitem',
        style: hovered ? { ...ROW, background: 'var(--dsw-alias-bg-layer-2)' } : ROW,
        onMouseEnter: () => { setHovered(true) },
        onMouseLeave: () => { setHovered(false) },
        onClick: (event) => {
          event.stopPropagation()
          setMenuOpen(false)
          setPending({ sessionId, title: displayTitle })
        },
      }, t('menu.delete'))
    }

    /**
     * The frame-wide dialog seat: nothing while no request is pending.
     * @param props - the locale seat.
     * @returns the dialog, or null.
     */
    function DeleteDialog({ t }) {
      const request = usePending()
      if (request === null) return null
      return h(DeleteConfirm, { key: request.sessionId, request, t })
    }

    /**
     * One request's dialog, with in-flight and error state scoped to it.
     * @param props - the captured Session, the locale seat.
     * @returns the modal.
     */
    function DeleteConfirm({ request, t }) {
      const [busy, setBusy] = React.useState(false)
      const [error, setError] = React.useState(null)
      const cardRef = React.useRef(null)
      const cancelRef = React.useRef(null)
      const close = () => { if (!busy) setPending(null) }

      React.useEffect(() => {
        const onKeyDown = (event) => {
          if (event.key === 'Escape') { close(); return }
          if (event.key !== 'Tab' || cardRef.current === null) return
          // Keep Tab inside the dialog, the way the shell's modal does.
          const focusable = cardRef.current.querySelectorAll('button:not([disabled])')
          if (focusable.length === 0) return
          const first = focusable[0]
          const last = focusable[focusable.length - 1]
          if (event.shiftKey && document.activeElement === first) {
            event.preventDefault()
            last.focus()
          } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault()
            first.focus()
          }
        }
        window.addEventListener('keydown', onKeyDown)
        return () => { window.removeEventListener('keydown', onKeyDown) }
      }, [busy])
      React.useEffect(() => { if (cancelRef.current !== null) cancelRef.current.focus() }, [])

      const confirm = async () => {
        if (busy) return
        setBusy(true)
        setError(null)
        try {
          await requestDeletion(request.sessionId, request.title)
          setPending(null)
        } catch (reason) {
          setBusy(false)
          setError(describeFailure(reason, t))
        }
      }

      return h('div', {
        style: BACKDROP,
        onMouseDown: (event) => { if (event.target === event.currentTarget) close() },
      }, h('div', {
        ref: cardRef,
        role: 'dialog',
        'aria-modal': 'true',
        'aria-labelledby': 'dsh-session-delete-title',
        'aria-describedby': 'dsh-session-delete-desc',
        style: CARD,
      },
        h('h2', { id: 'dsh-session-delete-title', style: TITLE }, t('dialog.title')),
        h('p', { id: 'dsh-session-delete-desc', style: DESC }, t('dialog.desc', {
          title: request.title === '' ? request.sessionId : request.title,
        })),
        error === null ? null : h('p', { role: 'alert', style: ALERT }, error),
        busy ? h('p', { role: 'status', style: STATUS }, t('dialog.pending')) : null,
        h('div', { style: ACTIONS },
          h('button', {
            type: 'button', ref: cancelRef, disabled: busy, style: BUTTON, onClick: close,
          }, t('dialog.cancel')),
          h('button', {
            type: 'button', disabled: busy,
            style: busy ? { ...DANGER, opacity: '0.6', cursor: 'default' } : DANGER,
            onClick: () => { void confirm() },
          }, t('dialog.confirm')),
        ),
      ))
    }

    /**
     * Ask the Host to delete one Session.
     * @param sessionId - Session to delete.
     * @param title - Row title, kept in the trash manifest.
     */
    async function requestDeletion(sessionId, title) {
      const url = new URL('api/session-delete/delete', document.baseURI)
      let response
      try {
        response = await fetch(url, {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ sessionId, title }),
        })
      } catch (reason) {
        throw { kind: 'network', detail: describe(reason) }
      }
      let payload = null
      try { payload = await response.json() } catch { payload = null }
      if (payload !== null && payload.ok === true) return
      throw {
        kind: payload !== null && typeof payload.code === 'string' ? payload.code : 'failed',
        detail: payload !== null && typeof payload.detail === 'string' ? payload.detail : `HTTP ${response.status}`,
      }
    }

    /**
     * Localized failure text for one refusal.
     * @param reason - The failure object built by requestDeletion.
     * @param t - Locale translator bound to this plugin's namespace.
     * @returns The message the dialog shows.
     */
    function describeFailure(reason, t) {
      const detail = reason !== null && typeof reason === 'object' && typeof reason.detail === 'string'
        ? reason.detail
        : describe(reason)
      switch (reason !== null && typeof reason === 'object' ? reason.kind : undefined) {
        case 'active': return t('error.active')
        case 'not-found': return t('error.not-found')
        case 'unsupported-layout': return t('error.unsupported-layout')
        case 'bad-request': return t('error.bad-request')
        case 'network': return t('error.network', { detail })
        default: return t('error.failed', { detail })
      }
    }

    /**
     * The message of a thrown value.
     * @param value - Anything thrown or rejected with.
     * @returns Its message, or the stringified value.
     */
    function describe(value) {
      return value instanceof Error ? value.message : String(value)
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => ctx.locale.register(NS, { zh, en }), 'session-delete: dictionaries')
        const t = ctx.locale.bind(NS)
        ctx.slots.inject('sidebar.workspaces.session.menu.item', () => ctx.slots.register({
          name: 'sidebar.workspaces.session.menu.item',
          id: 'session-delete',
          order: 100,
          locale: NS,
          inject: () => ({ t }),
        }, DeleteMenuItem))
        ctx.slots.inject('shell.overlay', () => ctx.slots.register({
          name: 'shell.overlay',
          id: 'session-delete-dialog',
          locale: NS,
          inject: () => ({ t }),
        }, DeleteDialog))
      },
    }
  },
})
