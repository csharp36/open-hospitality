import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '../auth/authContext'
import { AUTHED_CONTEXT } from '../test/fixtures'
import { createAppRouter } from '../router'
import type { CoreMetrics, NightAuditState, PerformanceResponse } from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getPerformance: vi.fn(),
  getProperties: vi.fn(),
  getMe: vi.fn(),
  getNightAudit: vi.fn(),
}))
import { ApiError, getMe, getNightAudit, getPerformance, getProperties } from '../api/client'

function metrics(over: Partial<CoreMetrics> = {}): CoreMetrics {
  return {
    start: '2026-07-01',
    end: '2026-07-31',
    rooms_available: '3100',
    rooms_sold: '2480',
    adr_rooms_sold: '2480',
    room_revenue: '372000.0000',
    total_revenue: '418500.0000',
    occupancy: '0.8000',
    adr: '150.0000',
    revpar: '120.0000',
    trevpar: '135.0000',
    adr_room_basis: 'as_reported',
    ...over,
  }
}

function sampleResponse(): PerformanceResponse {
  return {
    property_id: 'HISJ',
    adr_room_basis: 'as_reported',
    period: null,
    start: '2026-07-01',
    end: '2026-07-31',
    current: metrics(),
    prior_period: metrics({ occupancy: '0.7500', adr: '140.0000' }),
    prior_year: metrics({ occupancy: '0.7000', adr: '130.0000' }),
    prior_period_delta_pct: { occupancy: '6.7', adr: '7.1', revpar: '9.0', trevpar: '8.0' },
    prior_year_delta_pct: { occupancy: '14.3', adr: '15.4', revpar: '16.0', trevpar: '17.0' },
    reconciliation: {
      occupancy: { computed: '0.8000', ingested: '0.7100', agrees: false },
      adr: { computed: '150.0000', ingested: '150.2000', agrees: true },
      revpar: { computed: '120.0000', ingested: '120.1000', agrees: true },
    },
    trends: {
      anchor: '2026-07-31',
      wow: {},
      mtd: {},
      rolling_30: {},
      dow: {},
    },
    labor: {
      labor_hours: '4960.00',
      rooms_sold: '2480.0000',
      hours_per_occupied_room: '2.0000',
      labor_cost: '124000.00',
      cost_per_occupied_room: '50.0000',
      cost_suppressed: false,
    },
    profitability: {
      revenue_basis: 'gl',
      operating_revenue: '418500.0000',
      has_operating_expenses: true,
      has_non_labor_expenses: true,
      non_labor_operating_expenses: '74400.0000',
      labor_operating_expenses: '124000.0000',
      total_operating_expenses: '198400.0000',
      gop: '220100.0000',
      gop_margin: '0.5259',
      goppar: '71.0000',
      non_labor_cpor: '30.0000',
      total_cpor: '80.0000',
      gop_suppressed: false,
      expense_breakdown: [
        {
          account_code: '5100',
          account_name: 'Rooms Operating Expenses',
          usali_major_category: 'Operated Departments',
          usali_schedule_id: 1,
          amount: '74400.0000',
          cpor: '30.0000',
        },
      ],
    },
    days_excluded: 0,
  }
}

// Resolved night-audit state: the page derives its default window THROUGH
// `closed_through`, so the suite must answer the night-audit query — an
// unmocked (failing) fetch would exercise only the error-fallback derivation.
function nightAuditState(over: Partial<NightAuditState> = {}): NightAuditState {
  return {
    property_id: 'HISJ',
    pms_source: 'OPERA',
    business_date: '2026-07-31',
    closed_through: '2026-07-30',
    upload_mode: 'reports',
    pack_label: null,
    slots: [],
    verification: [],
    segments: null,
    window: { open: false, hours: '00:00–05:00', timezone: 'America/New_York', local_time: '12:00' },
    all_reports_landed: false,
    can_roll: false,
    last_rolled_at: null,
    ...over,
  }
}

function renderPage() {
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/performance'] }))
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
    { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2026-07-07', last_date: '2026-07-07', name: null },
  ])
  vi.mocked(getPerformance).mockResolvedValue(sampleResponse())
  vi.mocked(getNightAudit).mockResolvedValue(nightAuditState())
})

describe('PerformancePage', () => {
  it('renders the four KPI values', async () => {
    renderPage()
    expect(await screen.findByText('80.0%')).toBeInTheDocument() // occupancy
    expect(screen.getByText('$150.00')).toBeInTheDocument() // ADR
    expect(screen.getByText('$120.00')).toBeInTheDocument() // RevPAR
    expect(screen.getByText('$135.00')).toBeInTheDocument() // TRevPAR
  })

  it('states the ADR room basis', async () => {
    renderPage()
    expect(await screen.findByText(/as_reported/i)).toBeInTheDocument()
  })

  it('flags a reconciliation divergence when a metric does not agree', async () => {
    renderPage()
    expect(await screen.findByText(/divergence/i)).toBeInTheDocument()
  })

  it('renders the labor productivity section with hours and cost per occupied room', async () => {
    renderPage()
    expect(await screen.findByText(/labor productivity/i)).toBeInTheDocument()
    expect(screen.getByText(/labor hours per occupied room/i)).toBeInTheDocument()
    expect(screen.getByText('2.00')).toBeInTheDocument() // hours per occupied room
    expect(screen.getByText('$50.00')).toBeInTheDocument() // cost per occupied room
  })

  it('shows the seeded data window so an empty range is not picked blind', async () => {
    vi.mocked(getProperties).mockResolvedValue([
      { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2025-08-01', last_date: '2026-07-31', name: null },
    ])
    renderPage()
    expect(await screen.findByText(/data available 2025-08-01 – 2026-07-31/i)).toBeInTheDocument()
  })

  it('defaults the window to the last month of available data, clamped to closed_through', async () => {
    // last_date is 2026-07-31 but the night audit has only closed through
    // 2026-07-30, so `to` clamps there — the 31st's audit is still arriving.
    // `from` is the first of that month (clamped up to first_date when the
    // data starts inside it). A today-anchored default would land on an
    // empty current month.
    vi.mocked(getProperties).mockResolvedValue([
      { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2025-08-01', last_date: '2026-07-31', name: null },
    ])
    renderPage()
    await waitFor(() =>
      expect((screen.getByLabelText('To') as HTMLInputElement).value).toBe('2026-07-30'),
    )
    expect((screen.getByLabelText('From') as HTMLInputElement).value).toBe('2026-07-01')
  })

  it('clamps the default From up to first_date when the data starts mid-month', async () => {
    // closed_through (2026-07-30) is past last_date here, so `to` stays on
    // last_date — the clamp only ever pulls the window earlier.
    vi.mocked(getProperties).mockResolvedValue([
      { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2026-07-07', last_date: '2026-07-20', name: null },
    ])
    renderPage()
    await waitFor(() =>
      expect((screen.getByLabelText('From') as HTMLInputElement).value).toBe('2026-07-07'),
    )
    expect((screen.getByLabelText('To') as HTMLInputElement).value).toBe('2026-07-20')
  })

  it('shows a cost-withheld note when labor cost is suppressed', async () => {
    vi.mocked(getPerformance).mockResolvedValue({
      ...sampleResponse(),
      labor: {
        labor_hours: '4960.00',
        rooms_sold: '2480.0000',
        hours_per_occupied_room: '2.0000',
        labor_cost: null,
        cost_per_occupied_room: null,
        cost_suppressed: true,
      },
    })
    renderPage()
    expect(await screen.findByText(/cost withheld/i)).toBeInTheDocument()
    // hours are never withheld
    expect(screen.getByText('2.00')).toBeInTheDocument()
  })

  it('clamps the date pickers to the property data range', async () => {
    vi.mocked(getProperties).mockResolvedValue([
      { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2025-08-01', last_date: '2026-07-31', name: null },
    ])
    renderPage()
    await waitFor(() =>
      expect((screen.getByLabelText('To') as HTMLInputElement).value).toBe('2026-07-30'),
    )
    for (const label of ['From', 'To']) {
      const input = screen.getByLabelText(label) as HTMLInputElement
      expect(input).toHaveAttribute('min', '2025-08-01')
      expect(input).toHaveAttribute('max', '2026-07-31')
    }
  })

  it('shows a calm "no data for this window" note on a 409, not a red failure', async () => {
    vi.mocked(getPerformance).mockRejectedValue(
      new ApiError(409, 'HISJ is set to exclude comp/house-use from ADR, but over … refusing'),
    )
    renderPage()
    expect(await screen.findByText(/no performance data for this window/i)).toBeInTheDocument()
    expect(screen.getByText(/refusing/i)).toBeInTheDocument()
    expect(screen.queryByText(/failed to load/i)).not.toBeInTheDocument()
  })

  it('still shows a red failure for a real error (non-409)', async () => {
    vi.mocked(getPerformance).mockRejectedValue(new ApiError(500, 'boom'))
    renderPage()
    expect(await screen.findByText(/failed to load/i)).toBeInTheDocument()
    expect(screen.queryByText(/no performance data for this window/i)).not.toBeInTheDocument()
  })

  it('renders GOPPAR, Non-Labor CPOR, and the operating expense breakdown', async () => {
    renderPage()
    expect(await screen.findByText('$71.00')).toBeInTheDocument() // GOPPAR
    expect(screen.getAllByText('$30.00').length).toBeGreaterThanOrEqual(1) // Non-Labor CPOR
    expect(screen.getByText(/5100 — Rooms Operating Expenses/)).toBeInTheDocument()
    expect(screen.getByText('52.6%')).toBeInTheDocument() // GOP Margin
  })

  it('withholds GOPPAR when labor cost suppression fires while keeping non-labor CPOR visible', async () => {
    const base = sampleResponse()
    vi.mocked(getPerformance).mockResolvedValue({
      ...base,
      profitability: {
        ...base.profitability!,
        labor_operating_expenses: null,
        total_operating_expenses: null,
        gop: null,
        gop_margin: null,
        goppar: null,
        total_cpor: null,
        gop_suppressed: true,
      },
    })
    renderPage()
    expect(await screen.findByText(/GOP, GOPPAR, and Total CPOR are withheld/i)).toBeInTheDocument()
    expect(screen.getByText(/5100 — Rooms Operating Expenses/)).toBeInTheDocument()
  })

  it('displays capacity minus OOO room-night basis on Occupancy KPI and Window card', async () => {
    const base = sampleResponse()
    vi.mocked(getPerformance).mockResolvedValue({
      ...base,
      latest_night_audit_date: '2026-07-31',
      current: metrics({
        rooms_sold: '1680',
        rooms_available: '2979',
        total_rooms_capacity: '3000',
        ooo_rooms: '21',
        occupancy: '0.5639',
      }),
    })
    renderPage()
    expect(
      await screen.findByText('1,680 / 2,979 avail (3,000 capacity − 21 OOO)'),
    ).toBeInTheDocument()
    expect(screen.getByText('3,000 capacity − 21 OOO = 2,979 available')).toBeInTheDocument()
    expect(screen.getByText('Latest Night Audit: 2026-07-31')).toBeInTheDocument()
  })

  it('formats occupancy reconciliation values as percentages without colliding with KPI value', async () => {
    renderPage()
    expect(await screen.findByText('80.0%')).toBeInTheDocument()
    expect(screen.getByText('computed 80.0% vs ingested 71.0%')).toBeInTheDocument()
    expect(screen.getByText('Latest Night Audit: 2026-07-30')).toBeInTheDocument()
  })
})
