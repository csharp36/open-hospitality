// Tab-scoped support session store (Sprint 3: Consent-Gated Support Access).
// Stored in sessionStorage so a support engineer's grant is strictly confined
// to the current browser tab and automatically clears on tab close or expiry.
// Uses a plain module store (matching auth/activeOrg.ts) so api/client.ts can
// attach X-Support-Grant + X-Active-Org at the single header seam while
// Layout.tsx and SupportPage.tsx stay reactively in sync via
// useSyncExternalStore without a page reload.

export type SupportSessionScope = 'read_only' | 'read_write'

export interface ActiveSupportSession {
  token: string
  grant_id: number
  org_alias: string
  org_name: string
  scope: SupportSessionScope
  reason: string
  expires_at: string
}

const STORAGE_KEY = 'oh.support-session'
export const SUPPORT_SESSION_CHANGE_EVENT = 'oh-support-session-change'

// Cache keyed by raw sessionStorage string so getSupportSession() returns a
// referentially stable snapshot for React's useSyncExternalStore while still
// reflecting external sessionStorage mutations/clears immediately.
let cachedRaw: string | null | undefined = undefined
let cachedSession: ActiveSupportSession | null = null

function isValidSession(value: unknown): value is ActiveSupportSession {
  if (!value || typeof value !== 'object') return false
  const v = value as Record<string, unknown>
  return (
    typeof v.token === 'string' &&
    v.token.length > 0 &&
    typeof v.grant_id === 'number' &&
    typeof v.org_alias === 'string' &&
    v.org_alias.length > 0 &&
    typeof v.org_name === 'string' &&
    (v.scope === 'read_only' || v.scope === 'read_write') &&
    typeof v.reason === 'string' &&
    typeof v.expires_at === 'string'
  )
}

function isExpired(expiresAt: string): boolean {
  const ms = Date.parse(expiresAt)
  return Number.isNaN(ms) || ms <= Date.now()
}

function removeFromStorage(): void {
  try {
    sessionStorage.removeItem(STORAGE_KEY)
  } catch {
    // Storage unavailable (private mode / SSR).
  }
  cachedRaw = null
  cachedSession = null
}

function emitChange(): void {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(SUPPORT_SESSION_CHANGE_EVENT))
  }
}

export function getSupportSession(): ActiveSupportSession | null {
  let raw: string | null = null
  try {
    raw = sessionStorage.getItem(STORAGE_KEY)
  } catch {
    cachedRaw = null
    cachedSession = null
    return null
  }

  if (raw === null) {
    cachedRaw = null
    cachedSession = null
    return null
  }

  if (raw === cachedRaw && cachedSession !== null) {
    if (isExpired(cachedSession.expires_at)) {
      removeFromStorage()
      return null
    }
    return cachedSession
  }

  try {
    const parsed: unknown = JSON.parse(raw)
    if (!isValidSession(parsed) || isExpired(parsed.expires_at)) {
      removeFromStorage()
      return null
    }
    cachedRaw = raw
    cachedSession = parsed
    return parsed
  } catch {
    removeFromStorage()
    return null
  }
}

export function setSupportSession(session: ActiveSupportSession): void {
  if (isExpired(session.expires_at)) {
    clearSupportSession()
    return
  }
  const raw = JSON.stringify(session)
  try {
    sessionStorage.setItem(STORAGE_KEY, raw)
  } catch {
    // Best effort if storage is blocked.
  }
  cachedRaw = raw
  cachedSession = session
  emitChange()
}

export function clearSupportSession(): void {
  removeFromStorage()
  emitChange()
}

export function subscribeSupportSession(cb: () => void): () => void {
  if (typeof window === 'undefined') return () => {}
  const handler = () => cb()
  window.addEventListener(SUPPORT_SESSION_CHANGE_EVENT, handler)
  return () => {
    window.removeEventListener(SUPPORT_SESSION_CHANGE_EVENT, handler)
  }
}
