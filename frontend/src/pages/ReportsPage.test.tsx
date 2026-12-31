// Reports page flow with the API client mocked: picker populates from
// /api/properties, picking a property + month (derived from the property's
// date window) fires getCpaPack, all three pack sections render with honest
// A/R labeling, and "Download JSON" produces a blob URL of the API payload.

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router'

// importOriginal spread keeps the real ApiError class (lib/errors depends on
// it for instanceof checks) while stubbing the fetchers.
vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getProperties: vi.fn(),
  getCpaPack: vi.fn(),
  downloadReportingPacket: vi.fn(),
  getReportingPacketJson: vi.fn(),
  getReconciliationPack: vi.fn(),
  downloadReconciliationPackXlsx: vi.fn(),
}))

import {
  downloadReconciliationPackXlsx,
  downloadReportingPacket,
  getCpaPack,
  getProperties,
  getReconciliationPack,
  getReportingPacketJson,
} from '../api/client'
import type { ReconciliationPackResponse } from '../api/types'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT, HISJ_PROPERTY, SSSJ_PROPERTY, makeCpaPack } from '../test/fixtures'
import { AuthContext } from '../auth/authContext'

function renderPage(initialPath = '/reports') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [initialPath] }))
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <AuthContext.Provider value={AUTHED_CONTEXT}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getProperties).mockResolvedValue([HISJ_PROPERTY, SSSJ_PROPERTY])
  vi.mocked(getCpaPack).mockResolvedValue(makeCpaPack())
})

describe('ReportsPage', () => {
  it('derives month options from the property date window and fetches the pack', async () => {
    renderPage()
    fireEvent.change(await screen.findByLabelText('Active property'), { target: { value: 'HISJ' } })

    // HISJ spans 2026-07-01..07 -> exactly one month option besides the
    // placeholder. findByRole: the search-param navigation flushes async.
    const monthSelect = screen.getByLabelText('Month')
    expect(await within(monthSelect).findByRole('option', { name: '2026-07' })).toBeInTheDocument()
    expect(within(monthSelect).getAllByRole('option')).toHaveLength(2)

    fireEvent.change(monthSelect, { target: { value: '2026-07' } })
    expect(await screen.findByText('TOTAL OPERATING REVENUE')).toBeInTheDocument()
    expect(getCpaPack).toHaveBeenCalledWith('HISJ', '2026-07')
  })

  it('renders the Sales, Taxes, and A/R sections from the pack', async () => {
    renderPage('/reports?property=HISJ&month=2026-07')

    // Sales: lines + emphasized TOR.
    const sales = await screen.findByRole('region', { name: 'Sales' })
    expect(within(sales).getByText('Transient Rooms Revenue')).toBeInTheDocument()
    expect(within(sales).getByText('10,456.37')).toBeInTheDocument()
    expect(within(sales).getByText('TOTAL OPERATING REVENUE')).toBeInTheDocument()
    expect(within(sales).getByText('10,866.37')).toBeInTheDocument()

    // Taxes: line, GL account, total, room revenue base.
    const taxes = screen.getByRole('region', { name: 'Taxes' })
    expect(within(taxes).getByText('Occupancy Tax')).toBeInTheDocument()
    expect(within(taxes).getByText('2210')).toBeInTheDocument()
    expect(within(taxes).getAllByText('1,254.76')).toHaveLength(2) // line + total
    expect(within(taxes).getByText(/Room revenue base/)).toBeInTheDocument()

    // A/R: balances with first-reported/closing/movement.
    const ar = screen.getByRole('region', { name: 'Accounts receivable' })
    expect(within(ar).getByText('City Ledger')).toBeInTheDocument()
    expect(within(ar).getByText('5,000.00')).toBeInTheDocument()
    expect(within(ar).getByText('6,200.00')).toBeInTheDocument()
    expect(within(ar).getByText('1,200.00')).toBeInTheDocument()
  })

  it('labels the A/R opening column honestly as first-reported', async () => {
    renderPage('/reports?property=HISJ&month=2026-07')
    const ar = await screen.findByRole('region', { name: 'Accounts receivable' })

    // The column header must NOT read as a bare "Opening" — the value is the
    // first balance reported IN the month, not the prior month's close.
    expect(within(ar).getByText(/First reported balance/)).toBeInTheDocument()
    expect(within(ar).queryByText(/^Opening/)).not.toBeInTheDocument()
    expect(within(ar).getByText(/NOT the prior month's close/)).toBeInTheDocument()
  })

  it('Download JSON produces a blob URL of the pack payload', async () => {
    // jsdom implements neither createObjectURL nor revokeObjectURL — install
    // mocks so the click handler runs end-to-end.
    const createObjectURL = vi.fn(() => 'blob:cpa-pack')
    const revokeObjectURL = vi.fn()
    URL.createObjectURL = createObjectURL
    URL.revokeObjectURL = revokeObjectURL
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => undefined)

    renderPage('/reports?property=HISJ&month=2026-07')
    fireEvent.click(await screen.findByRole('button', { name: 'Download JSON' }))

    expect(createObjectURL).toHaveBeenCalledTimes(1)
    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob))
    expect(click).toHaveBeenCalledTimes(1)
    // Revocation is deferred (setTimeout) so the download can start first.
    await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith('blob:cpa-pack'))

    click.mockRestore()
  })

  it('notes that CSV export stays a CLI concern', async () => {
    renderPage()
    expect(await screen.findByText(/CSV stays a CLI concern/)).toBeInTheDocument()
    expect(screen.getByText(/usali cpa-pack --format csv/)).toBeInTheDocument()
  })

  it('renders the API detail on pack fetch failure', async () => {
    const { ApiError } = await vi.importActual<typeof import('../api/client')>('../api/client')
    vi.mocked(getCpaPack).mockRejectedValue(new ApiError(404, 'unknown property: NOPE'))
    renderPage('/reports?property=HISJ&month=2026-07')
    expect(await screen.findByText(/unknown property: NOPE/)).toBeInTheDocument()
  })

  it('exports configurable reporting packet to PDF and previews executive summary', async () => {
    const createObjectURL = vi.fn(() => 'blob:packet-pdf')
    const revokeObjectURL = vi.fn()
    URL.createObjectURL = createObjectURL
    URL.revokeObjectURL = revokeObjectURL
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => undefined)

    vi.mocked(downloadReportingPacket).mockResolvedValue(new Blob(['%PDF-1.4'], { type: 'application/pdf' }))
    vi.mocked(getReportingPacketJson).mockResolvedValue({
      property_id: 'HISJ',
      property_name: 'Holiday Inn SJ',
      pms_source: 'OPERA',
      from_date: '2026-07-01',
      to_date: '2026-07-31',
      generated_at: '2026-08-01T00:00:00Z',
      sections: ['executive_summary', 'operating_statement'],
      executive_summary: ['Total Operating Revenue: $24500.00 (source basis: journal).'],
    })

    renderPage('/reports?property=HISJ&month=2026-07')
    const region = await screen.findByRole('region', { name: 'Reporting packet export' })
    fireEvent.click(within(region).getByRole('button', { name: /Export PDF/ }))

    await waitFor(() => {
      expect(downloadReportingPacket).toHaveBeenCalledWith(
        expect.objectContaining({
          property_id: 'HISJ',
          from_date: '2026-07-01',
          to_date: '2026-07-31',
          format: 'pdf',
        }),
      )
    })

    fireEvent.click(within(region).getByRole('button', { name: /Preview summary/ }))
    expect(await within(region).findByText(/Total Operating Revenue: \$24500\.00/)).toBeInTheDocument()

    click.mockRestore()
  })

  it('previews Accountant Reconciliation Pack with 4 KPIs, variance/stale badges, and all 4 schedule tabs', async () => {
    const sampleReconPack: ReconciliationPackResponse = {
      property_id: 'HISJ',
      property_name: 'HOLIDAY INN & SUITES SAN JOSE',
      currency: 'USD',
      locale: 'en-US',
      from_date: '2026-01-01',
      to_date: '2026-07-31',
      stale_days_threshold: 5,
      months: ['2026-06', '2026-07'],
      ar_rollforward: {
        customers: [
          {
            ar_account_id: 1,
            account_name: 'Expedia Collect',
            account_code: 'EXP-01',
            opening_balance: '10000.00',
            charges: '25000.00',
            collections: '15000.00',
            adjustments: '0.00',
            closing_balance: '20000.00',
            monthly: [
              { month: '2026-06', charges: '12000.00', collections: '7000.00' },
              { month: '2026-07', charges: '13000.00', collections: '8000.00' },
            ],
          },
        ],
        totals: {
          opening_balance: '10000.00',
          charges: '25000.00',
          collections: '15000.00',
          adjustments: '0.00',
          closing_balance: '20000.00',
        },
        gl_ar_account_code: '1200',
        gl_ar_closing_balance: '18500.00',
        ar_control_variance: '1500.00',
        pms_ar_ledger_balance: '20000.00',
      },
      collections_by_tender: {
        rows: [
          {
            tender: 'Visa',
            sub_category: 'Credit Card',
            gl_account_code: '1100',
            monthly: { '2026-06': '18000.00', '2026-07': '22000.00' },
            total: '40000.00',
          },
          {
            tender: 'Direct Bill / City Ledger',
            sub_category: 'Direct Bill',
            gl_account_code: '1200',
            monthly: { '2026-06': '4000.00', '2026-07': '6000.00' },
            total: '10000.00',
          },
        ],
        total_collections: '50000.00',
        cash_and_card_total: '40000.00',
        direct_bill_total: '10000.00',
        matched_bank_inflows: '39200.00',
      },
      bank_ledger: {
        accounts: [
          {
            bank_account_id: 7,
            name: 'Operating Checking',
            mask: '4321',
            currency: 'USD',
            gl_account_code: '1000',
            opening_balance: '50000.00',
            opening_basis: 'bank_balance_derived',
            closing_balance: '62500.00',
            total_deposits: '20000.00',
            total_withdrawals: '7500.00',
            net_change: '12500.00',
            matched_count: 1,
            unmatched_count: 0,
            excluded_count: 0,
            pending_count: 0,
            transactions: [
              {
                bank_txn_id: 101,
                posted_date: '2026-07-15',
                name: 'MERCHANT BATCH VISA',
                merchant_name: 'Elavon',
                deposit: '20000.00',
                withdrawal: '0.00',
                net_amount: '20000.00',
                running_balance: '70000.00',
                pending: false,
                status: 'matched',
                match_kind: 'credit_card_batch',
                target_ref: 'settlement:HISJ:2026-07-14:credit_card_batch',
                notes: null,
              },
            ],
          },
        ],
        total_deposits: '20000.00',
        total_withdrawals: '7500.00',
        net_change: '12500.00',
      },
      uncleared_deposits: {
        items: [
          {
            side: 'book_deposit_in_transit',
            date: '2026-07-20',
            days_outstanding: 11,
            is_stale: true,
            classification: 'cash_pending_deposit',
            amount: '850.00',
            account_code: '1000',
            source_type: 'pms_daily',
            reference: 'je:55',
            memo: 'Cash desk deposit',
            pending: false,
          },
        ],
        total_uncleared_book: '850.00',
        total_uncleared_bank: '0.00',
        stale_count: 1,
        stale_total: '850.00',
        cash_pending_total: '850.00',
        card_ota_timing_total: '0.00',
        unclassified_bank_total: '0.00',
        aging_buckets: {
          '0_5_days': '0.00',
          '6_15_days': '850.00',
          '16_30_days': '0.00',
          '31_plus_days': '0.00',
        },
      },
    }

    vi.mocked(getReconciliationPack).mockResolvedValue(sampleReconPack)

    renderPage('/reports?property=HISJ&month=2026-07')
    const region = await screen.findByRole('region', { name: 'Accountant reconciliation pack' })

    // Must NOT auto-fetch on mount.
    expect(getReconciliationPack).not.toHaveBeenCalled()

    expect(within(region).getByLabelText('Reconciliation from')).toHaveValue('2026-01-01')
    expect(within(region).getByLabelText('Reconciliation to')).toHaveValue('2026-07-31')

    fireEvent.click(within(region).getByRole('button', { name: 'Preview Reconciliation' }))

    await waitFor(() => {
      expect(getReconciliationPack).toHaveBeenCalledWith({
        property_id: 'HISJ',
        from_date: '2026-01-01',
        to_date: '2026-07-31',
      })
    })

    // 4-KPI tie-out strip with non-zero AR variance and stale deposit badges.
    expect(await within(region).findByText('Variance 1,500.00')).toBeInTheDocument()
    expect(within(region).getByText('1 stale >5d')).toBeInTheDocument()
    expect(within(region).getByText('50,000.00')).toBeInTheDocument()
    expect(within(region).getByText('12,500.00')).toBeInTheDocument()

    // Tab 1: AR Roll-Forward (default active).
    expect(within(region).getByText('Expedia Collect')).toBeInTheDocument()
    expect(within(region).getByText('EXP-01')).toBeInTheDocument()

    // Tab 2: Collections by Tender.
    fireEvent.click(within(region).getByRole('tab', { name: 'Collections by Tender' }))
    expect(within(region).getByText('Visa')).toBeInTheDocument()
    expect(within(region).getByText('Direct Bill / City Ledger')).toBeInTheDocument()
    expect(within(region).getByText('39,200.00')).toBeInTheDocument()

    // Tab 3: Bank Ledger.
    fireEvent.click(within(region).getByRole('tab', { name: 'Bank Ledger' }))
    expect(within(region).getByText(/Operating Checking/)).toBeInTheDocument()
    expect(within(region).getByText('MERCHANT BATCH VISA')).toBeInTheDocument()
    expect(within(region).getByText('settlement:HISJ:2026-07-14:credit_card_batch')).toBeInTheDocument()

    // Tab 4: Uncleared Deposits.
    fireEvent.click(within(region).getByRole('tab', { name: 'Uncleared Deposits' }))
    expect(within(region).getByText('Cash desk deposit')).toBeInTheDocument()
    expect(within(region).getByText('Cash Pending Deposit')).toBeInTheDocument()
    expect(within(region).getByText('Stale')).toBeInTheDocument()
  })

  it('shows green Tied badge when AR variance is zero and downloads Reconciliation Excel (.xlsx)', async () => {
    const createObjectURL = vi.fn(() => 'blob:recon-xlsx')
    const revokeObjectURL = vi.fn()
    URL.createObjectURL = createObjectURL
    URL.revokeObjectURL = revokeObjectURL
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => undefined)

    vi.mocked(getReconciliationPack).mockResolvedValue({
      property_id: 'HISJ',
      property_name: 'HOLIDAY INN & SUITES SAN JOSE',
      currency: 'USD',
      locale: 'en-US',
      from_date: '2026-01-01',
      to_date: '2026-07-31',
      stale_days_threshold: 5,
      months: ['2026-07'],
      ar_rollforward: {
        customers: [],
        totals: {
          opening_balance: '0.00',
          charges: '5000.00',
          collections: '5000.00',
          adjustments: '0.00',
          closing_balance: '0.00',
        },
        gl_ar_account_code: '1200',
        gl_ar_closing_balance: '0.00',
        ar_control_variance: '0.00',
        pms_ar_ledger_balance: null,
      },
      collections_by_tender: {
        rows: [],
        total_collections: '5000.00',
        cash_and_card_total: '5000.00',
        direct_bill_total: '0.00',
        matched_bank_inflows: '5000.00',
      },
      bank_ledger: {
        accounts: [],
        total_deposits: '5000.00',
        total_withdrawals: '0.00',
        net_change: '5000.00',
      },
      uncleared_deposits: {
        items: [],
        total_uncleared_book: '0.00',
        total_uncleared_bank: '0.00',
        stale_count: 0,
        stale_total: '0.00',
        cash_pending_total: '0.00',
        card_ota_timing_total: '0.00',
        unclassified_bank_total: '0.00',
        aging_buckets: {
          '0_5_days': '0.00',
          '6_15_days': '0.00',
          '16_30_days': '0.00',
          '31_plus_days': '0.00',
        },
      },
    })

    const fakeBlob = new Blob(['PK\x03\x04'], {
      type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    })
    vi.mocked(downloadReconciliationPackXlsx).mockResolvedValue({
      blob: fakeBlob,
      filename: 'reconciliation_pack_HISJ_2026-01-01_2026-07-31.xlsx',
    })

    try {
      renderPage('/reports?property=HISJ&month=2026-07')
      const region = await screen.findByRole('region', { name: 'Accountant reconciliation pack' })

      fireEvent.click(within(region).getByRole('button', { name: 'Preview Reconciliation' }))
      expect(await within(region).findByText('Tied')).toBeInTheDocument()
      expect(within(region).getByText('0 stale')).toBeInTheDocument()

      fireEvent.click(
        within(region).getByRole('button', { name: 'Download Reconciliation Excel (.xlsx)' }),
      )

      await waitFor(() => {
        expect(downloadReconciliationPackXlsx).toHaveBeenCalledWith({
          property_id: 'HISJ',
          from_date: '2026-01-01',
          to_date: '2026-07-31',
        })
      })
      expect(createObjectURL).toHaveBeenCalledWith(fakeBlob)
      expect(click).toHaveBeenCalledTimes(1)
      await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith('blob:recon-xlsx'))
    } finally {
      click.mockRestore()
    }
  })

  it('displays inline error alert when Reconciliation Excel download fails', async () => {
    const { ApiError } = await vi.importActual<typeof import('../api/client')>('../api/client')
    vi.mocked(downloadReconciliationPackXlsx).mockRejectedValue(
      new ApiError(422, 'date range cannot exceed 366 days'),
    )

    renderPage('/reports?property=HISJ&month=2026-07')
    const region = await screen.findByRole('region', { name: 'Accountant reconciliation pack' })

    fireEvent.click(
      within(region).getByRole('button', { name: 'Download Reconciliation Excel (.xlsx)' }),
    )

    const alert = await within(region).findByRole('alert')
    expect(alert).toHaveTextContent('date range cannot exceed 366 days')
  })
})
