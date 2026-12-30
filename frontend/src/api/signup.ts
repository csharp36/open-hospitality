// Public signup API — Track B/B1 Part-2. Unlike src/api/client.ts these
// endpoints are UNAUTHENTICATED (an owner holding an invite token, no session),
// so we use bare fetch with only Content-Type: NO Authorization/X-Active-Org.
// Every failure surfaces as a SignupError carrying the HTTP status, so the page
// can branch (404 -> generic "invalid link", 403 -> wrong OTP, 429 -> back off).

export class SignupError extends Error {
  readonly status: number

  constructor(status: number) {
    super(`signup request failed: ${status}`)
    this.name = 'SignupError'
    this.status = status
  }
}

/** Mirrors the `pms_source` Literal on the backend's CompleteRequest. Sources
 *  other than 'other' must have an ingestion pipeline behind them. */
export type PmsSource =
  | 'opera'
  | 'autoclerk'
  | 'choiceadvantage'
  | 'hotelkey'
  | 'mews'
  | 'cloudbeds'
  | 'apaleo'
  | 'other'

export type AuthMode = 'password' | 'passwordless'

export interface InviteInfo {
  email: string
  auth_mode?: AuthMode
}

export interface CompletePayload {
  token: string
  otp: string
  workspace_name: string
  workspace_alias: string
  property_name: string
  pms_source: PmsSource
  pms_other_name?: string
  wage_jurisdiction: string
  timezone?: string
  cell: string
  password?: string
}

export interface CompleteResult {
  org_alias: string
  pms_supported: boolean
  checkout_url?: string | null
}

const JSON_HEADERS = { 'Content-Type': 'application/json' }

/**
 * Ask for a workspace setup link (POST /api/signup/request).
 *
 * This is the anonymous front door's only write. The server answers 202 for
 * ANY well-formed address — one that already has an invite, one that already
 * owns a workspace, one that has never been seen — because distinguishing them
 * would turn this into a "who has signed up?" lookup for anyone on the
 * internet. So there is nothing here to branch on: a success means "if that
 * address can receive mail, a link is on its way", and the UI must say exactly
 * that rather than confirm the address exists.
 */
export async function requestInvite(email: string): Promise<void> {
  const res = await fetch('/api/signup/request', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify({ email }),
  })
  if (!res.ok) throw new SignupError(res.status)
}

export async function getInvite(token: string): Promise<string | InviteInfo> {
  const res = await fetch(`/api/signup/invite/${encodeURIComponent(token)}`, {
    headers: JSON_HEADERS,
  })
  if (!res.ok) throw new SignupError(res.status)
  const body = (await res.json()) as InviteInfo
  // Preserve string return when older backends or unit tests omit auth_mode;
  // return the full InviteInfo whenever auth_mode is present.
  return body.auth_mode === undefined ? body.email : body
}

export async function requestOtp(token: string, cell: string): Promise<void> {
  const res = await fetch('/api/signup/otp', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify({ token, cell }),
  })
  if (!res.ok) throw new SignupError(res.status)
}

export async function completeSignup(payload: CompletePayload): Promise<CompleteResult> {
  const res = await fetch('/api/signup/complete', {
    method: 'POST',
    headers: JSON_HEADERS,
    body: JSON.stringify(payload),
  })
  if (!res.ok) throw new SignupError(res.status)
  return (await res.json()) as CompleteResult
}
