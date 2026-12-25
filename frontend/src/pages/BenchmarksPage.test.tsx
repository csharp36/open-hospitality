import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../auth/authContext'
import { AUTHED_CONTEXT, HISJ_PROPERTY } from '../test/fixtures'
import { createAppRouter } from '../router'
import StrSummaryStrip from '../components/StrSummaryStrip'
import type { StrBenchmarksResponse, StrMetricCard } from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getStrBenchmarks: vi.fn(),
  uploadStrReport: vi.fn(),
}))

import {
  ApiError,
  getMe,
  getProperties,
  getStrBenchmarks,
  uploadStrReport,
} from '../api/client'

function card(over: Partial<StrMetricCard> = {}): StrMetricCard {
  return {
    my_value: '78.4000',
    my_yoy_pct: '4.5000',
    comp_set_value: '70.3000',
    comp_set_yoy_pct: '1.2000',
    index_value: '111.5220',
    index_yoy_pct: '3.2600',
    rank_position: 2,
    rank_total: 6,
    ...over,
  }
}

function emptyResponse(): StrBenchmarksResponse {
  return {
    property_id: 'HISJ',
    has_data: false,
    selected_week_start: null,
    selected_week_end: null,
    str_property_id: null,
    chain_id: null,
    currency: 'USD',
    comp_set_size: null,
    available_weeks: [],
    weekly: { occupancy: null, adr: null, revpar: null },
    running_28d: { occupancy: null, adr: null, revpar: null },
    dow_weekly: [],
    dow_28d: [],
    segmentation: { weekly: [], running_28d: [] },
    weekly_trend: [],
    daily_series: [],
    reconciliation: {
      available: false,
      reason: 'No STR data uploaded yet.',
      basis: null,
      star_occupancy: null,
      pms_occupancy: null,
      occupancy_diff: null,
      star_adr: null,
      pms_adr: null,
      adr_diff: null,
      star_revpar: null,
      pms_revpar: null,
      revpar_diff: null,
    },
  }
}

function populatedResponse(
  over: Partial<StrBenchmarksResponse> = {},
): StrBenchmarksResponse {
  return {
    property_id: 'HISJ',
    has_data: true,
    selected_week_start: '2026-08-30',
    selected_week_end: '2026-09-05',
    str_property_id: '33353',
    chain_id: '52088',
    currency: 'USD',
    comp_set_size: 6,
    available_weeks: [
      {
        run_id: 12,
        week_start: '2026-08-30',
        week_end: '2026-09-05',
        source_file: 'weekly_star_2026_09_05.xlsx',
        row_count: 184,
        ingested_at: '2026-09-08T14:00:00Z',
      },
      {
        run_id: 11,
        week_start: '2026-08-23',
        week_end: '2026-08-29',
        source_file: 'weekly_star_2026_08_29.xlsx',
        row_count: 180,
        ingested_at: '2026-09-01T14:00:00Z',
      },
    ],
    weekly: {
      occupancy: card({
        my_value: '78.4000',
        my_yoy_pct: '4.5000',
        comp_set_value: '70.3000',
        comp_set_yoy_pct: '1.2000',
        index_value: '111.5220',
        index_yoy_pct: '3.2600',
        rank_position: 1,
        rank_total: 6,
      }),
      adr: card({
        my_value: '142.5000',
        my_yoy_pct: '-1.5000',
        comp_set_value: '145.1000',
        comp_set_yoy_pct: '2.0000',
        index_value: '98.2081',
        index_yoy_pct: '-3.4300',
        rank_position: 4,
        rank_total: 6,
      }),
      revpar: card({
        my_value: '111.7200',
        my_yoy_pct: '2.9300',
        comp_set_value: '102.0100',
        comp_set_yoy_pct: '3.2200',
        index_value: '109.5187',
        index_yoy_pct: '-0.2800',
        rank_position: 2,
        rank_total: 6,
      }),
    },
    running_28d: {
      occupancy: card({
        my_value: '74.2000',
        my_yoy_pct: '2.1000',
        comp_set_value: '72.0000',
        comp_set_yoy_pct: '1.1000',
        index_value: '103.0556',
        index_yoy_pct: '0.9900',
        rank_position: 2,
        rank_total: 6,
      }),
      adr: card({
        my_value: '136.0000',
        my_yoy_pct: '-4.2000',
        comp_set_value: '148.0000',
        comp_set_yoy_pct: '1.4000',
        index_value: '91.8919',
        index_yoy_pct: '-5.5200',
        rank_position: 5,
        rank_total: 6,
      }),
      revpar: card({
        my_value: '100.9100',
        my_yoy_pct: '-2.2000',
        comp_set_value: '106.5600',
        comp_set_yoy_pct: '2.5000',
        index_value: '94.6978',
        index_yoy_pct: '-4.5800',
        rank_position: 4,
        rank_total: 6,
      }),
    },
    dow_weekly: [
      {
        day_of_week: 'sun',
        occupancy: card({ my_value: '62.0', comp_set_value: '65.0', index_value: '95.4', rank_position: 4, rank_total: 6 }),
        adr: card({ my_value: '128.0', comp_set_value: '135.0', index_value: '94.8', rank_position: 4, rank_total: 6 }),
        revpar: card({ my_value: '79.36', comp_set_value: '87.75', index_value: '90.4', rank_position: 5, rank_total: 6 }),
      },
      {
        day_of_week: 'fri',
        occupancy: card({ my_value: '91.0', comp_set_value: '80.0', index_value: '113.8', rank_position: 1, rank_total: 6 }),
        adr: card({ my_value: '165.0', comp_set_value: '150.0', index_value: '110.0', rank_position: 1, rank_total: 6 }),
        revpar: card({ my_value: '150.15', comp_set_value: '120.00', index_value: '125.1', rank_position: 1, rank_total: 6 }),
      },
      {
        day_of_week: 'sat',
        occupancy: card({ my_value: '88.0', comp_set_value: '82.0', index_value: '107.3', rank_position: 2, rank_total: 6 }),
        adr: card({ my_value: '160.0', comp_set_value: '155.0', index_value: '103.2', rank_position: 2, rank_total: 6 }),
        revpar: card({ my_value: '140.80', comp_set_value: '127.10', index_value: '110.8', rank_position: 2, rank_total: 6 }),
      },
    ],
    dow_28d: [
      {
        day_of_week: 'mon',
        occupancy: card({ my_value: '68.0', comp_set_value: '70.0', index_value: '97.1', rank_position: 3, rank_total: 6 }),
        adr: card({ my_value: '131.0', comp_set_value: '140.0', index_value: '93.6', rank_position: 4, rank_total: 6 }),
        revpar: card({ my_value: '89.08', comp_set_value: '98.00', index_value: '90.9', rank_position: 4, rank_total: 6 }),
      },
      {
        day_of_week: 'sat',
        occupancy: card({ my_value: '89.5', comp_set_value: '81.0', index_value: '110.5', rank_position: 1, rank_total: 6 }),
        adr: card({ my_value: '162.0', comp_set_value: '154.0', index_value: '105.2', rank_position: 2, rank_total: 6 }),
        revpar: card({ my_value: '144.99', comp_set_value: '124.74', index_value: '116.2', rank_position: 1, rank_total: 6 }),
      },
    ],
    segmentation: {
      weekly: [
        {
          segment: 'total',
          occupancy: card({ my_value: '78.4', comp_set_value: '70.3', index_value: '111.5' }),
          adr: card({ my_value: '142.50', comp_set_value: '145.10', index_value: '98.2' }),
          revpar: card({ my_value: '111.72', comp_set_value: '102.01', index_value: '109.5' }),
        },
        {
          segment: 'transient',
          occupancy: card({ my_value: '55.2', comp_set_value: null, index_value: null }),
          adr: card({ my_value: '148.00', comp_set_value: null, index_value: null }),
          revpar: card({ my_value: '81.70', comp_set_value: null, index_value: null }),
        },
        {
          segment: 'group',
          occupancy: card({ my_value: '23.2', comp_set_value: null, index_value: null }),
          adr: card({ my_value: '129.40', comp_set_value: null, index_value: null }),
          revpar: card({ my_value: '30.02', comp_set_value: null, index_value: null }),
        },
        {
          segment: 'contract',
          occupancy: null,
          adr: null,
          revpar: null,
        },
      ],
      running_28d: [
        {
          segment: 'total',
          occupancy: card({ my_value: '74.2', comp_set_value: '72.0', index_value: '103.1' }),
          adr: card({ my_value: '136.00', comp_set_value: '148.00', index_value: '91.9' }),
          revpar: card({ my_value: '100.91', comp_set_value: '106.56', index_value: '94.7' }),
        },
      ],
    },
    weekly_trend: [
      {
        week_start: '2026-08-23',
        week_end: '2026-08-29',
        my_occ: '73.5',
        comp_occ: '71.0',
        mpi: '103.5',
        my_adr: '139.00',
        comp_adr: '142.00',
        ari: '97.9',
        my_revpar: '102.17',
        comp_revpar: '100.82',
        rgi: '101.3',
        revpar_rank_position: 3,
        revpar_rank_total: 6,
      },
      {
        week_start: '2026-08-30',
        week_end: '2026-09-05',
        my_occ: '78.4',
        comp_occ: '70.3',
        mpi: '111.5',
        my_adr: '142.50',
        comp_adr: '145.10',
        ari: '98.2',
        my_revpar: '111.72',
        comp_revpar: '102.01',
        rgi: '109.5',
        revpar_rank_position: 2,
        revpar_rank_total: 6,
      },
    ],
    daily_series: [
      {
        business_date: '2026-09-04',
        my_occ: '91.0',
        comp_occ: '80.0',
        mpi: '113.8',
        my_adr: '165.00',
        comp_adr: '150.00',
        ari: '110.0',
        my_revpar: '150.15',
        comp_revpar: '120.00',
        rgi: '125.1',
      },
      {
        business_date: '2026-09-05',
        my_occ: '88.0',
        comp_occ: '82.0',
        mpi: '107.3',
        my_adr: '160.00',
        comp_adr: '155.00',
        ari: '103.2',
        my_revpar: '140.80',
        comp_revpar: '127.10',
        rgi: '110.8',
      },
    ],
    reconciliation: {
      available: true,
      reason: null,
      basis: 'as_reported',
      star_occupancy: '78.4000',
      pms_occupancy: '78.2000',
      occupancy_diff: '0.2000',
      star_adr: '142.5000',
      pms_adr: '143.1000',
      adr_diff: '-0.6000',
      star_revpar: '111.7200',
      pms_revpar: '111.9000',
      revpar_diff: '-0.1800',
    },
    ...over,
  }
}

function renderBenchmarksPage() {
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/benchmarks'] }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={AUTHED_CONTEXT}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return qc
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getMe).mockResolvedValue({
    subject: 's',
    username: 'gm-user',
    roles: ['org_admin'],
  })
  vi.mocked(getProperties).mockResolvedValue([HISJ_PROPERTY])
  vi.mocked(getStrBenchmarks).mockResolvedValue(populatedResponse())
})

describe('BenchmarksPage', () => {
  it('renders empty state with intake email instructions and upload button for authorized roles', async () => {
    vi.mocked(getStrBenchmarks).mockResolvedValue(emptyResponse())
    renderBenchmarksPage()

    const region = await screen.findByRole('region', { name: 'No STR benchmarks yet' })
    expect(within(region).getByText(/no str weekly star reports yet/i)).toBeInTheDocument()
    expect(within(region).getByText(/@intake\.mandati\.ai/i)).toBeInTheDocument()
    expect(within(region).getByRole('link', { name: /property config/i })).toHaveAttribute(
      'href',
      '/property-config',
    )
    expect(within(region).getByRole('link', { name: /open inbox/i })).toHaveAttribute(
      'href',
      '/inbox',
    )
    expect(screen.getAllByRole('button', { name: /upload star \.xlsx/i }).length).toBeGreaterThanOrEqual(1)
  })

  it('hides the Upload STAR .xlsx button when user lacks org_admin/property_gm role', async () => {
    vi.mocked(getMe).mockResolvedValue({
      subject: 's',
      username: 'acct-user',
      roles: ['accountant'],
    })
    renderBenchmarksPage()

    await screen.findByText('STR ID 33353')
    expect(screen.queryByRole('button', { name: /upload star \.xlsx/i })).toBeNull()
  })

  it('renders populated KPI cards, semantic index colors, and switches between Selected Week and Running 28 Days', async () => {
    const user = userEvent.setup()
    renderBenchmarksPage()

    expect(await screen.findByText('STR ID 33353')).toBeInTheDocument()
    expect(screen.getByText('Comp Set: 6')).toBeInTheDocument()

    // Weekly values
    const occCard = screen.getByRole('region', { name: 'Occupancy MPI' })
    expect(within(occCard).getByText('78.4%')).toBeInTheDocument()
    expect(within(occCard).getByText('70.3%')).toBeInTheDocument()
    expect(within(occCard).getByText('111.5')).toBeInTheDocument()
    expect(within(occCard).getByText('#1 of 6')).toBeInTheDocument()
    expect(within(occCard).getByText('111.5').parentElement?.className).toMatch(/ok-green/)

    const adrCard = screen.getByRole('region', { name: 'ADR ARI' })
    expect(within(adrCard).getByText('$142.50')).toBeInTheDocument()
    expect(within(adrCard).getByText('98.2')).toBeInTheDocument()
    expect(within(adrCard).getByText('98.2').parentElement?.className).toMatch(/warn-amber/)

    const revparCard = screen.getByRole('region', { name: 'RevPAR RGI' })
    expect(within(revparCard).getByText('$111.72')).toBeInTheDocument()
    expect(within(revparCard).getByText('109.5')).toBeInTheDocument()
    expect(within(revparCard).getByText('#2 of 6')).toBeInTheDocument()

    // Switch to Running 28 Days
    const btn28 = screen.getByRole('button', { name: 'Running 28 Days' })
    await user.click(btn28)
    expect(btn28).toHaveAttribute('aria-pressed', 'true')

    expect(within(occCard).getByText('74.2%')).toBeInTheDocument()
    expect(within(adrCard).getByText('91.9')).toBeInTheDocument()
    expect(within(adrCard).getByText('91.9').parentElement?.className).toMatch(/danger-red/)
    expect(within(revparCard).getByText('$100.91')).toBeInTheDocument()
    expect(within(revparCard).getByText('94.7')).toBeInTheDocument()
  })

  it('switches report week via the week selector dropdown', async () => {
    const user = userEvent.setup()
    renderBenchmarksPage()

    const select = (await screen.findByLabelText('Report week')) as HTMLSelectElement
    expect(select.value).toBe('2026-09-05')

    await user.selectOptions(select, '2026-08-29')
    await waitFor(() =>
      expect(getStrBenchmarks).toHaveBeenCalledWith('HISJ', '2026-08-29'),
    )
  })

  it('renders Index Trend SVG chart with 100 Fair Share reference line and toggles Weekly/Daily series', async () => {
    const user = userEvent.setup()
    renderBenchmarksPage()

    const chartRegion = await screen.findByRole('region', { name: 'Index trend' })
    expect(
      within(chartRegion).getByRole('img', {
        name: /weekly mpi, ari, and rgi index trend chart/i,
      }),
    ).toBeInTheDocument()
    expect(within(chartRegion).getByText('Fair Share (100)')).toBeInTheDocument()

    const dailyBtn = within(chartRegion).getByRole('button', { name: 'Daily Series' })
    await user.click(dailyBtn)
    expect(dailyBtn).toHaveAttribute('aria-pressed', 'true')
    expect(
      within(chartRegion).getByRole('img', {
        name: /daily mpi, ari, and rgi index series chart/i,
      }),
    ).toBeInTheDocument()
  })

  it('renders Day-of-Week table highlighting strongest and weakest days and Segmentation table with graceful dashes', async () => {
    renderBenchmarksPage()

    const dowRegion = await screen.findByRole('region', { name: 'Day of week performance' })
    expect(within(dowRegion).getByText('Fri')).toBeInTheDocument()
    expect(within(dowRegion).getByText('Sun')).toBeInTheDocument()
    expect(within(dowRegion).getByText('Strongest')).toBeInTheDocument()
    expect(within(dowRegion).getByText('Weakest')).toBeInTheDocument()

    const segRegion = screen.getByRole('region', { name: 'Segmentation breakdown' })
    expect(within(segRegion).getByText('Transient')).toBeInTheDocument()
    expect(within(segRegion).getByText('Group')).toBeInTheDocument()
    expect(within(segRegion).getByText('Contract')).toBeInTheDocument()
    // Missing comp-set segment splits render dashes cleanly
    expect(within(segRegion).getAllByText('—').length).toBeGreaterThanOrEqual(4)
  })

  it('renders STAR vs. PMS Reconciliation card when available and explains when unavailable', async () => {
    renderBenchmarksPage()

    const reconRegion = await screen.findByRole('region', {
      name: 'STAR vs PMS reconciliation',
    })
    expect(within(reconRegion).getByText('Basis: as_reported')).toBeInTheDocument()
    expect(within(reconRegion).getByText('+0.20 pts')).toBeInTheDocument()
    expect(within(reconRegion).getByText('-$0.60')).toBeInTheDocument()
    expect(within(reconRegion).getByText('-$0.18')).toBeInTheDocument()
  })

  it('shows a helpful 1-line note when STAR vs. PMS reconciliation is unavailable', async () => {
    vi.mocked(getStrBenchmarks).mockResolvedValue(
      populatedResponse({
        reconciliation: {
          available: false,
          reason: 'No overlapping PMS daily statistics for 2026-08-30 – 2026-09-05 yet.',
          basis: null,
          star_occupancy: null,
          pms_occupancy: null,
          occupancy_diff: null,
          star_adr: null,
          pms_adr: null,
          adr_diff: null,
          star_revpar: null,
          pms_revpar: null,
          revpar_diff: null,
        },
      }),
    )
    renderBenchmarksPage()

    const reconRegion = await screen.findByRole('region', {
      name: 'STAR vs PMS reconciliation',
    })
    expect(
      within(reconRegion).getByText(
        /no overlapping pms daily statistics for 2026-08-30 – 2026-09-05 yet/i,
      ),
    ).toBeInTheDocument()
  })

  it('uploads a STAR .xlsx workbook, shows success feedback, and refreshes queries', async () => {
    vi.mocked(uploadStrReport).mockResolvedValue({
      run_id: 15,
      property_id: 'HISJ',
      week_start: '2026-09-06',
      week_end: '2026-09-12',
      row_count: 190,
      duplicate: false,
      inbox_item_id: 42,
    })
    renderBenchmarksPage()

    await screen.findByText('STR ID 33353')
    const fileInput = screen.getByLabelText('Upload Weekly STAR workbook') as HTMLInputElement
    const file = new File(['dummy'], 'Weekly_STAR_Sep12.xlsx', {
      type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    })

    fireEvent.change(fileInput, { target: { files: [file] } })

    await waitFor(() =>
      expect(uploadStrReport).toHaveBeenCalledWith('HISJ', file),
    )
    expect(
      await screen.findByText(/uploaded weekly star report \(2026-09-06 – 2026-09-12, 190 benchmark facts\)/i),
    ).toBeInTheDocument()
  })

  it('surfaces upload error banner cleanly when upload fails', async () => {
    vi.mocked(uploadStrReport).mockRejectedValue(
      new ApiError(422, 'Uploaded file is not a valid Weekly STAR .xlsx workbook.'),
    )
    renderBenchmarksPage()

    await screen.findByText('STR ID 33353')
    const fileInput = screen.getByLabelText('Upload Weekly STAR workbook') as HTMLInputElement
    const file = new File(['bad'], 'not_star.xlsx')

    fireEvent.change(fileInput, { target: { files: [file] } })

    expect(
      await screen.findByText(/upload failed: uploaded file is not a valid weekly star/i),
    ).toBeInTheDocument()
  })
})

describe('StrSummaryStrip', () => {
  it('renders MPI, ARI, RGI, RevPAR Rank, and link to /benchmarks on Dashboard when has_data is true', async () => {
    const router = createAppRouter(createMemoryHistory({ initialEntries: ['/dashboard'] }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={AUTHED_CONTEXT}>
          <RouterProvider router={router} />
        </AuthContext.Provider>
      </QueryClientProvider>,
    )

    const strip = await screen.findByRole('region', { name: 'STR Comp-Set Summary' })
    expect(within(strip).getByText('STR Comp-Set')).toBeInTheDocument()
    expect(within(strip).getByText('Wk end Sep 5, 2026')).toBeInTheDocument()
    expect(within(strip).getByText('111.5')).toBeInTheDocument()
    expect(within(strip).getByText('98.2')).toBeInTheDocument()
    expect(within(strip).getByText('109.5')).toBeInTheDocument()
    expect(within(strip).getByText('#2 of 6')).toBeInTheDocument()
    const link = within(strip).getByRole('link', { name: /view str benchmarks/i })
    expect(link).toHaveAttribute('href', '/benchmarks')
  })

  it('renders nothing when has_data is false', async () => {
    vi.mocked(getStrBenchmarks).mockResolvedValue(emptyResponse())
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { container } = render(
      <QueryClientProvider client={qc}>
        <StrSummaryStrip propertyId="HISJ" />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(getStrBenchmarks).toHaveBeenCalledWith('HISJ'))
    expect(container.firstChild).toBeNull()
  })

  it('renders nothing when propertyId is null or undefined', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { container } = render(
      <QueryClientProvider client={qc}>
        <StrSummaryStrip propertyId={null} />
      </QueryClientProvider>,
    )
    expect(container.firstChild).toBeNull()
    expect(getStrBenchmarks).not.toHaveBeenCalled()
  })
})
