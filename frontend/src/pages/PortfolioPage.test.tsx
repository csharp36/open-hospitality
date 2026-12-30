import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'
import type { PortfolioRollupResponse } from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getPortfolioRollup: vi.fn(),
}))
import { getMe, getPortfolioRollup, getProperties } from '../api/client'

function sampleRollup(): PortfolioRollupResponse {
  return {
    mode: 'range',
    period: null,
    from_date: '2026-07-01',
    to_date: '2026-07-31',
    property_count: 2,
    included_stats_count: 2,
    fiscal_calendars_aligned: false,
    calendar_warnings: [
      'Selected properties use different fiscal calendars (BIG1: Calendar month; SML2: 4-4-5).',
    ],
    kpis: {
      rooms_available: '250',
      rooms_sold: '200',
      room_revenue: '38000.00',
      total_revenue: '42500.00',
      occupancy: '0.8000',
      adr: '190.0000',
      revpar: '152.0000',
      trevpar: '170.0000',
      gop: '31500.00',
      gop_margin: '0.7412',
      goppar: '126.0000',
      non_labor_operating_expenses: '11000.00',
      non_labor_cpor: '55.0000',
      total_operating_expenses: '11000.00',
      total_cpor: '55.0000',
      gop_suppressed: false,
      gop_note: null,
    },
    consolidated_sos: {
      operated_departments: [
        {
          sub_category: 'Rooms',
          total: '38000.00',
          lines: [
            {
              major: 'Operated Departments',
              sub_category: 'Rooms',
              line_item: 'Room Revenue',
              amount: '38000.00',
            },
          ],
        },
      ],
      misc_income: [],
      misc_income_total: '4000.00',
      total_operating_revenue: '42000.00',
      taxes: [],
      taxes_total: '3200.00',
      settlements: [],
      settlements_total: '-45200.00',
      other: [],
      other_total: '0.00',
    },
    properties: [
      {
        property_id: 'BIG1',
        property_name: 'Grand Harbor Hotel',
        pms_source: 'OPERA',
        fiscal_calendar: 'Calendar month (start month 1)',
        window_start: '2026-07-01',
        window_end: '2026-07-31',
        sos_basis: 'journal',
        total_operating_revenue: '40000.00',
        rooms_available: '200',
        rooms_sold: '180',
        occupancy: '0.9000',
        adr: '200.0000',
        revpar: '180.0000',
        trevpar: '200.0000',
        gop: '30000.00',
        gop_margin: '0.7500',
        goppar: '150.0000',
        non_labor_cpor: '55.5556',
        total_cpor: '55.5556',
        gop_suppressed: false,
        revenue_share_pct: '95.24',
        excluded_reason: null,
        warnings: [],
      },
      {
        property_id: 'SML2',
        property_name: 'Boutique Inn',
        pms_source: 'AUTOCLERK',
        fiscal_calendar: '4-4-5 (start month 1, wkday 0)',
        window_start: '2026-07-01',
        window_end: '2026-07-31',
        sos_basis: 'facts',
        total_operating_revenue: '2000.00',
        rooms_available: '50',
        rooms_sold: '20',
        occupancy: '0.4000',
        adr: '100.0000',
        revpar: '40.0000',
        trevpar: '50.0000',
        gop: '1500.00',
        gop_margin: '0.6000',
        goppar: '30.0000',
        non_labor_cpor: '50.0000',
        total_cpor: '50.0000',
        gop_suppressed: false,
        revenue_share_pct: '4.76',
        excluded_reason: null,
        warnings: [],
      },
    ],
  }
}

function renderPage() {
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/portfolio'] }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={AUTHED_CONTEXT}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'u', roles: ['org_admin'] })
  vi.mocked(getProperties).mockResolvedValue([
    { property_id: 'BIG1', pms_source: 'OPERA', first_date: '2026-07-01', last_date: '2026-07-31', name: 'Grand Harbor Hotel' },
    { property_id: 'SML2', pms_source: 'AUTOCLERK', first_date: '2026-07-01', last_date: '2026-07-31', name: 'Boutique Inn' },
  ])
  vi.mocked(getPortfolioRollup).mockResolvedValue(sampleRollup())
})

describe('PortfolioPage', () => {
  it('renders rooms-weighted KPIs, fiscal calendar warning, property rows, and consolidated SOS', async () => {
    renderPage()
    expect(await screen.findByText(/Fiscal Calendar Mismatch/i)).toBeInTheDocument()
    expect(screen.getByText('80.0%')).toBeInTheDocument() // weighted occupancy
    expect(screen.getByText('$190.00')).toBeInTheDocument() // weighted ADR
    expect(screen.getByText('$152.00')).toBeInTheDocument() // weighted RevPAR
    expect(screen.getByText('$126.00')).toBeInTheDocument() // weighted GOPPAR
    expect(screen.getAllByText('$42,000.00').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('Grand Harbor Hotel')).toBeInTheDocument()
    expect(screen.getByText('Boutique Inn')).toBeInTheDocument()
  })

  it('shows mixed-currency banner, formats rows in native currency, and strips currency symbol from consolidated totals', async () => {
    const base = sampleRollup()
    vi.mocked(getPortfolioRollup).mockResolvedValue({
      ...base,
      currencies_aligned: false,
      currency: null,
      properties: [
        { ...base.properties[0]!, currency: 'USD', locale: 'en-US' },
        { ...base.properties[1]!, currency: 'GBP', locale: 'en-GB' },
      ],
    })
    renderPage()
    const notice = await screen.findByRole('region', { name: /mixed currency notice/i })
    expect(notice).toHaveTextContent(/Mixed Currencies/i)
    expect(notice).toHaveTextContent(/GBP · USD/)
    expect(screen.getByText('$40,000.00')).toBeInTheDocument()
    expect(screen.getByText('£2,000.00')).toBeInTheDocument()
    // Consolidated total should be unlabelled (42,000.00), not misleadingly prefixed with $
    expect(screen.getAllByText('42,000.00').length).toBeGreaterThanOrEqual(1)
    expect(screen.queryByText('$42,000.00')).toBeNull()
  })
})
