import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../auth/authContext'
import * as oidc from '../auth/oidc'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'
import {
  clearSupportSession,
  getSupportSession,
  setSupportSession,
} from '../lib/supportSession'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getSupportGrants: vi.fn(),
  createSupportGrant: vi.fn(),
  revokeSupportGrant: vi.fn(),
  redeemSupportCode: vi.fn(),
  endSupportSession: vi.fn(),
}))

vi.mock('../api/checklist', () => ({
  getChecklist: vi.fn(),
  dismissItem: vi.fn(),
  restoreItem: vi.fn(),
}))

import {
  authHeaders,
  createSupportGrant,
  endSupportSession,
  getMe,
  getProperties,
  getSupportGrants,
  redeemSupportCode,
  revokeSupportGrant,
} from '../api/client'
import { getChecklist } from '../api/checklist'

function renderSupportRoute(initialPath = '/support') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [initialPath] }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={AUTHED_CONTEXT}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return { router, qc }
}

const FUTURE_EXPIRY = '2099-12-21T20:00:00Z'

beforeEach(() => {
  sessionStorage.clear()
  clearSupportSession()
  vi.mocked(getProperties).mockResolvedValue([
    {
      property_id: 'HISJ',
      pms_source: 'OPERA',
      first_date: '2026-07-01',
      last_date: '2026-07-31',
      name: 'Harbor Hotel',
    },
  ])
  vi.mocked(getChecklist).mockResolvedValue({
    items: [],
    open_count: 0,
    error_count: 0,
    all_clear: true,
  })
  vi.mocked(getSupportGrants).mockResolvedValue({ grants: [], audit_events: [] })
  vi.mocked(endSupportSession).mockResolvedValue({ ended: true })
})

afterEach(() => {
  sessionStorage.clear()
  clearSupportSession()
  vi.clearAllMocks()
})

describe('SupportPage — org_admin owner workflow', () => {
  it('creates a one-time read_only grant, displays the code once, and revokes an active grant', async () => {
    vi.mocked(getMe).mockResolvedValue({
      subject: 'owner-sub',
      username: 'hotel.owner',
      roles: ['org_admin'],
    })
    vi.mocked(getSupportGrants).mockResolvedValue({
      grants: [
        {
          grant_id: 42,
          scope: 'read_only',
          reason: 'Verify Opera tax line mapping',
          created_by_username: 'hotel.owner',
          created_at: '2026-12-21T15:00:00Z',
          expires_at: FUTURE_EXPIRY,
          redeemed_at: '2026-12-21T15:05:00Z',
          redeemed_by_username: 'support.eng',
          revoked_at: null,
          status: 'active',
        },
      ],
      audit_events: [
        {
          event_id: 901,
          occurred_at: '2026-12-21T15:05:00Z',
          actor_subject: 'support-sub-1',
          action: 'support_grant_redeemed',
          resource_type: 'support_access_grant',
          resource_id: '42',
        },
      ],
    })
    vi.mocked(createSupportGrant).mockResolvedValue({
      grant_id: 43,
      one_time_code: 'harbor-hotel.secret-one-time-token-abc',
      org_alias: 'harbor-hotel',
      scope: 'read_only',
      reason: 'Check missing room revenue posting',
      expires_at: FUTURE_EXPIRY,
      created_at: '2026-12-21T16:00:00Z',
    })
    vi.mocked(revokeSupportGrant).mockResolvedValue({
      grant_id: 42,
      revoked_at: '2026-12-21T16:10:00Z',
      status: 'revoked',
    })

    renderSupportRoute()

    // Zero standing access posture and existing active grant + audit event render.
    expect(
      await screen.findByText(/Open Hospitality engineers hold zero standing access/i),
    ).toBeInTheDocument()
    expect(await screen.findByText('Verify Opera tax line mapping')).toBeInTheDocument()
    expect(screen.getByText('support_grant_redeemed')).toBeInTheDocument()

    // Create a new read_only grant.
    const reasonInput = screen.getByLabelText('Reason / bug note')
    fireEvent.change(reasonInput, {
      target: { value: 'Check missing room revenue posting' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Generate one-time code' }))

    await waitFor(() =>
      expect(createSupportGrant).toHaveBeenCalledWith({
        scope: 'read_only',
        ttl_hours: 4,
        reason: 'Check missing room revenue posting',
      }),
    )

    // One-time code box displays the secret once, and dismissing hides it.
    expect(await screen.findByTestId('one-time-support-code')).toHaveTextContent(
      'harbor-hotel.secret-one-time-token-abc',
    )
    expect(screen.getByText(/will not be shown again/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }))
    expect(screen.queryByTestId('one-time-support-code')).not.toBeInTheDocument()

    // Click Revoke immediately on the active grant row.
    const grantsRegion = screen.getByRole('region', { name: 'Active and Past Grants' })
    fireEvent.click(within(grantsRegion).getByRole('button', { name: 'Revoke immediately' }))

    await waitFor(() => expect(revokeSupportGrant).toHaveBeenCalledWith(42))
  })
})

describe('SupportPage — platform_support engineer redeem workflow', () => {
  it('redeems a code, activates tab-scoped support session, shows amber banner, and allows ending session', async () => {
    vi.mocked(getMe).mockResolvedValue({
      subject: 'support-sub',
      username: 'support.eng',
      roles: ['platform_support'],
    })
    vi.mocked(redeemSupportCode).mockResolvedValue({
      support_session_token: 'harbor-hotel.live-session-xyz',
      grant_id: 77,
      org_alias: 'harbor-hotel',
      org_name: 'Harbor Hotel Group',
      scope: 'read_only',
      reason: 'Diagnose Opera trial balance discrepancy',
      expires_at: FUTURE_EXPIRY,
    })

    const { router } = renderSupportRoute()

    // Support engineer sees the Redeem Support Code view directly.
    const codeInput = await screen.findByLabelText('One-time support code')
    fireEvent.change(codeInput, { target: { value: 'harbor-hotel.one-time-code-77' } })
    fireEvent.click(screen.getByRole('button', { name: 'Start support session' }))

    await waitFor(() =>
      expect(redeemSupportCode).toHaveBeenCalledWith('harbor-hotel.one-time-code-77'),
    )

    // Session is persisted in tab-scoped sessionStorage.
    expect(getSupportSession()).toEqual({
      token: 'harbor-hotel.live-session-xyz',
      grant_id: 77,
      org_alias: 'harbor-hotel',
      org_name: 'Harbor Hotel Group',
      scope: 'read_only',
      reason: 'Diagnose Opera trial balance discrepancy',
      expires_at: FUTURE_EXPIRY,
    })

    // Navigates to /dashboard and renders the persistent amber banner in Layout.
    await waitFor(() => expect(router.state.location.pathname).toBe('/dashboard'))
    const banner = await screen.findByRole('status', { name: 'Active support session' })
    expect(banner).toHaveTextContent(/SUPPORT SESSION · Harbor Hotel Group \(harbor-hotel\) · Read-Only/)

    // Clicking End session calls POST /api/support/end and clears the banner & storage.
    fireEvent.click(within(banner).getByRole('button', { name: 'End session' }))
    await waitFor(() => expect(endSupportSession).toHaveBeenCalledOnce())
    await waitFor(() => expect(getSupportSession()).toBeNull())
    await waitFor(() =>
      expect(screen.queryByRole('status', { name: 'Active support session' })).not.toBeInTheDocument(),
    )
  })
})

describe('supportSession header injection & expiry', () => {
  it('injects X-Support-Grant and overrides X-Active-Org while active, and auto-clears expired sessions', async () => {
    const b64 = btoa(JSON.stringify({ organization: ['other-org'], sub: 'support-sub' }))
      .replace(/\+/g, '-')
      .replace(/\//g, '_')
      .replace(/=+$/, '')
    const tokenSpy = vi.spyOn(oidc, 'getAccessToken').mockResolvedValue(`h.${b64}.s`)

    setSupportSession({
      token: 'harbor-hotel.sess-token-1',
      grant_id: 99,
      org_alias: 'harbor-hotel',
      org_name: 'Harbor Hotel',
      scope: 'read_write',
      reason: 'Fix config',
      expires_at: FUTURE_EXPIRY,
    })

    const headers = await authHeaders()
    expect(headers.get('X-Support-Grant')).toBe('harbor-hotel.sess-token-1')
    expect(headers.get('X-Active-Org')).toBe('harbor-hotel')

    // Expired session in sessionStorage auto-clears and falls back to token org.
    sessionStorage.setItem(
      'oh.support-session',
      JSON.stringify({
        token: 'harbor-hotel.expired-token',
        grant_id: 100,
        org_alias: 'harbor-hotel',
        org_name: 'Harbor Hotel',
        scope: 'read_only',
        reason: 'Old',
        expires_at: '2020-01-01T00:00:00Z',
      }),
    )
    expect(getSupportSession()).toBeNull()
    expect(sessionStorage.getItem('oh.support-session')).toBeNull()

    const fallbackHeaders = await authHeaders()
    expect(fallbackHeaders.get('X-Support-Grant')).toBeNull()
    expect(fallbackHeaders.get('X-Active-Org')).toBe('other-org')

    tokenSpy.mockRestore()
  })
})
