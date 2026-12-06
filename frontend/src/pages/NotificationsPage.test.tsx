import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getNotificationRoutes: vi.fn(),
  getNotificationDeliveries: vi.fn(),
}))
import {
  getMe,
  getNotificationDeliveries,
  getNotificationRoutes,
  getProperties,
} from '../api/client'

beforeEach(() => {
  vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'u', roles: ['org_admin'] })
  vi.mocked(getProperties).mockResolvedValue([
    { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2026-07-01', last_date: '2026-07-31', name: 'Harbor Hotel' },
  ])
  vi.mocked(getNotificationRoutes).mockResolvedValue([
    {
      route_id: 1,
      property_id: 'HISJ',
      channel: 'slack',
      event_type: 'daily_digest',
      recipient: '#ops-hisj',
      recipient_name: 'Ops Alerts',
      is_active: true,
      created_by: 'admin',
      created_at: '2026-07-31T00:00:00Z',
    },
  ])
  vi.mocked(getNotificationDeliveries).mockResolvedValue([
    {
      delivery_id: 10,
      route_id: 1,
      property_id: 'HISJ',
      channel: 'slack',
      event_type: 'daily_digest',
      recipient: '#ops-hisj',
      subject: '[HISJ] Daily Operating Digest — 2026-07-31',
      body_preview: 'Occ: 80.0% | Labor CPOR: Withheld (disclosure guard)',
      disclosure_redacted: true,
      status: 'mock_sent',
      provider: 'mock',
      provider_message_id: 'mock-slack-1234',
      error_message: null,
      triggered_by: 'admin',
      created_at: '2026-07-31T01:00:00Z',
    },
  ])
})

describe('NotificationsPage', () => {
  it('renders active routes and the disclosure-redacted delivery audit log', async () => {
    const router = createAppRouter(createMemoryHistory({ initialEntries: ['/notifications'] }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={AUTHED_CONTEXT}>
          <RouterProvider router={router} />
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/#ops-hisj \(Ops Alerts\)/)).toBeInTheDocument()
    expect(screen.getByText(/Daily Operating Digest — 2026-07-31/)).toBeInTheDocument()
    expect(screen.getByText('Redacted')).toBeInTheDocument()
    expect(screen.getByText(/mock_sent \(mock\)/)).toBeInTheDocument()
  })
})
