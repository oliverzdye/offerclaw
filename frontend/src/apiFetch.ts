const cloud = import.meta.env.VITE_CLOUD_APPLY_UNAVAILABLE === 'true'
const base = new URL(import.meta.env.BASE_URL + 'api/', location.href)
const me = base.pathname + 'auth/me'
export const sessionEnded = 'mistfold:session-ended'

// This marker identifies the account view mounted in this document. Only the
// session cookie authenticates a request. Never persist or rotate the marker
// while drafts from the previous session can still exist.
let view: string | undefined
let ended = false

export function workspaceProtocols() {
  return view ? ['mistfold.' + view] : []
}

export function resetWorkspace(explicitChange = false) {
  if (ended) return
  ended = true
  window.dispatchEvent(new Event(sessionEnded))
  if (!cloud) return location.reload()

  // A misconfigured gateway might serve the app even at the signed-out root.
  // Leave an explicit retry link instead of repeatedly loading that page.
  if (!explicitChange) {
    try {
      const key = 'mistfold:last-redirect:' + base.pathname
      const previous = Number(sessionStorage.getItem(key))
      if (Date.now() - previous < 5000) return
      sessionStorage.setItem(key, String(Date.now()))
    } catch {
      // A retry link is also available when browser storage is disabled.
      return
    }
  }
  location.replace(import.meta.env.BASE_URL)
}

export async function apiFetch(input: string, init: RequestInit = {}) {
  const url = new URL(input, location.href)
  if (url.origin !== location.origin || !url.pathname.startsWith(base.pathname)) return fetch(input, init)
  // Invalid credentials belong on the form. A protected request returning
  // 401 instead means the mounted workspace must be discarded.
  if (!cloud && (url.pathname === base.pathname + 'auth/login' || url.pathname === base.pathname + 'auth/register')) {
    return fetch(input, init)
  }
  if (ended || (view === undefined && url.pathname !== me)) throw new Error()

  const headers = new Headers(init.headers)
  if (view) headers.set('X-Mistfold-View', view)
  const response = await fetch(url, { ...init, headers, mode: 'same-origin', redirect: 'error' })
  if (ended) throw new Error()
  if (response.status === 401) {
    // A tagged identity recheck or user-initiated write cannot run at
    // bootstrap. Allow rapid account switches without reloading in a loop.
    resetWorkspace(!!view && (url.pathname === me || (init.method ?? 'GET') !== 'GET'))
    throw new Error()
  }
  if (url.pathname === me && response.ok) {
    const marker = response.headers.get('X-Mistfold-Session') ?? ''
    // Local preview servers without a gateway have no marker.
    if ((marker && !/^[0-9a-f]{32}$/.test(marker)) || (view !== undefined && view !== marker)) {
      resetWorkspace()
      throw new Error()
    }
    view = marker
  }
  return response
}
