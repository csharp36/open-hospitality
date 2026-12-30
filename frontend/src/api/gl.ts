// Typed fetch wrappers over the general-ledger router (src/usali/gl_api.py).
// Its own module rather than more weight on `client.ts`, the same call the
// backend made for the router (and `checklist.ts` before it).
//
// These are authenticated operator endpoints, so they go through `client.ts`'s
// header seam and its `redirectToLogin` rather than re-implementing either —
// the `redirecting` latch that fires login exactly once lives in that module,
// and a second copy of it would redirect once per in-flight 401.

import { authHeaders, raiseApiError, redirectToLogin } from './client'
import type {
  GlAccount,
  GlCloseResponse,
  GlPeriod,
  GlPostOutcome,
  GlPostRangeBody,
  JournalEntries,
  TrialBalance,
} from './types'

// The GETs are spelled out rather than routed through client.ts's private
// `getJson` for checklist.ts's reason: exporting a helper to save a few lines
// would leave the reads and the writes in different shapes.

export async function getGlAccounts(): Promise<GlAccount[]> {
  const res = await fetch('/api/gl/accounts', { headers: await authHeaders() })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<GlAccount[]>
}

export async function getGlPeriods(property: string, fiscalYear?: number): Promise<GlPeriod[]> {
  // fiscal_year is omitted entirely when not passed — the backend defaults it,
  // and `?fiscal_year=undefined` would fail its int parse.
  const params = new URLSearchParams({ property })
  if (fiscalYear !== undefined) params.set('fiscal_year', String(fiscalYear))
  const res = await fetch(`/api/gl/periods?${params}`, { headers: await authHeaders() })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<GlPeriod[]>
}

export async function getTrialBalance(property: string, period: string): Promise<TrialBalance> {
  const params = new URLSearchParams({ property, period })
  const res = await fetch(`/api/gl/trial-balance?${params}`, { headers: await authHeaders() })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<TrialBalance>
}

export async function getJournalEntries(
  property: string,
  period: string,
  account: string,
): Promise<JournalEntries> {
  const params = new URLSearchParams({ property, period, account })
  const res = await fetch(`/api/gl/entries?${params}`, { headers: await authHeaders() })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<JournalEntries>
}

export async function closeGlPeriod(property: string, periodKey: string): Promise<GlCloseResponse> {
  const res = await fetch(`/api/gl/periods/${periodKey}/close?property=${property}`, {
    method: 'PUT',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<GlCloseResponse>
}

// Reopen answers 204 — res.json() on an empty body rejects, so it must not
// copy the trailing parse the close above carries.

export async function reopenGlPeriod(
  property: string,
  periodKey: string,
  reason: string,
): Promise<void> {
  const res = await fetch(`/api/gl/periods/${periodKey}/reopen?property=${property}`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ reason }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

/** Post (or re-post) every source for each date in the range. Per-grain
 *  trouble is decided by `gl_posting.post_and_record` and comes back as an
 *  outcome status (`skipped`/`failed`), so a resolved promise is not success —
 *  callers must branch on `GlPostOutcome.status`. */
export async function postGlRange(body: GlPostRangeBody): Promise<GlPostOutcome[]> {
  const res = await fetch('/api/gl/post', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<GlPostOutcome[]>
}

function parseExportFilename(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback
  const utf8Match = /filename\*=UTF-8''([^;\s]+)/i.exec(disposition)
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1])
    } catch {
      return utf8Match[1]
    }
  }
  const quotedMatch = /filename="([^"]+)"/i.exec(disposition)
  if (quotedMatch?.[1]) return quotedMatch[1]
  const plainMatch = /filename=([^;\s]+)/i.exec(disposition)
  if (plainMatch?.[1]) return plainMatch[1].replace(/^["']|["']$/g, '')
  return fallback
}

export async function exportDatevExtf(
  propertyId: string,
  params: {
    period?: string
    dateFrom?: string
    dateTo?: string
    consultantNumber?: string
    clientNumber?: string
  },
): Promise<{ blob: Blob; filename: string }> {
  const qs = new URLSearchParams({ property: propertyId })
  if (params.period) qs.set('period', params.period)
  if (params.dateFrom) qs.set('date_from', params.dateFrom)
  if (params.dateTo) qs.set('date_to', params.dateTo)
  if (params.consultantNumber) qs.set('consultant_number', params.consultantNumber)
  if (params.clientNumber) qs.set('client_number', params.clientNumber)

  const res = await fetch(`/api/gl/export/datev-extf?${qs}`, {
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  const blob = await res.blob()
  const scopeTag = params.period ?? `${params.dateFrom ?? 'export'}_${params.dateTo ?? ''}`
  const fallback = `EXTF_${propertyId}_${scopeTag}.csv`
  const filename = parseExportFilename(res.headers.get('Content-Disposition'), fallback)
  return { blob, filename }
}
