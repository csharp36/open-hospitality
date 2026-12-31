import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router'

import type {
  ApAgingResponse,
  ApBill,
  ApVendor,
  ArAccount,
  ArAgingResponse,
  ArInvoice,
  PropertyInfo,
} from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getProperties: vi.fn(),
  getMe: vi.fn(),
  getArAccounts: vi.fn(),
  getArInvoices: vi.fn(),
  getArAging: vi.fn(),
  applyArReceipt: vi.fn(),
  syncArFromPms: vi.fn(),
  getApVendors: vi.fn(),
  getApBills: vi.fn(),
  getApAging: vi.fn(),
  approveApBill: vi.fn(),
  recordApPayment: vi.fn(),
  exportApBatch: vi.fn(),
  downloadReconciliationPackXlsx: vi.fn(),
}))

import * as client from '../api/client'
import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'

const PROPERTIES: PropertyInfo[] = [
  {
    property_id: 'HISJ',
    pms_source: 'OPERA',
    first_date: '2026-07-01',
    last_date: '2026-07-31',
    name: 'Holiday Inn San Jose',
  },
]

const AR_ACCOUNTS: ArAccount[] = [
  {
    ar_account_id: 1,
    property_id: 'HISJ',
    account_name: 'Acme Corp',
    account_code: 'ACME',
    payment_terms_days: 30,
    is_active: true,
    notes: null,
    created_at: '2026-07-01T00:00:00Z',
  },
]

const AR_INVOICES: ArInvoice[] = [
  {
    ar_invoice_id: 10,
    property_id: 'HISJ',
    ar_account_id: 1,
    account_name: 'Acme Corp',
    invoice_number: 'INV-1001',
    invoice_date: '2026-07-01',
    due_date: '2026-07-31',
    amount: '1000.00',
    paid_amount: '0.00',
    balance_due: '1000.00',
    status: 'open',
    source: 'manual',
    memo: null,
    created_by: 'alice.admin',
    created_at: '2026-07-01T00:00:00Z',
  },
]

const AR_AGING: ArAgingResponse = {
  property_id: 'HISJ',
  as_of: '2026-07-15',
  totals: { current: '1000.00', '1_30': '0.00', '31_60': '0.00', '61_90': '0.00', '90_plus': '0.00', total: '1000.00' },
  accounts: [],
}

const AP_VENDORS: ApVendor[] = [
  {
    vendor_id: 5,
    property_id: 'HISJ',
    name: 'Sysco Foodservice',
    default_account_code: '6000',
    payment_terms_days: 30,
    is_1099: true,
    is_active: true,
    notes: null,
    created_at: '2026-07-01T00:00:00Z',
  },
]

const AP_BILLS: ApBill[] = [
  {
    bill_id: 20,
    property_id: 'HISJ',
    vendor_id: 5,
    vendor_name: 'Sysco Foodservice',
    invoice_number: 'SYS-8801',
    bill_date: '2026-07-05',
    due_date: '2026-08-04',
    total_amount: '800.00',
    paid_amount: '0.00',
    balance_due: '800.00',
    status: 'draft',
    memo: null,
    journal_entry_id: null,
    reversal_entry_id: null,
    created_by: 'bob.acct',
    approved_by: null,
    approved_at: null,
    created_at: '2026-07-05T00:00:00Z',
    lines: [{ bill_line_id: 1, account_code: '6000', description: 'Supplies', amount: '800.00' }],
  },
]

const AP_AGING: ApAgingResponse = {
  property_id: 'HISJ',
  as_of: '2026-07-15',
  totals: { current: '800.00', '1_30': '0.00', '31_60': '0.00', '61_90': '0.00', '90_plus': '0.00', total: '800.00' },
  vendors: [],
}

function renderArApPage(roles: string[] = ['org_admin']) {
  vi.mocked(client.getMe).mockResolvedValue({
    subject: 'u-1',
    username: 'alice.admin',
    roles,
  })
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/arap'] }))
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
  vi.clearAllMocks()
  vi.mocked(client.getProperties).mockResolvedValue(PROPERTIES)
  vi.mocked(client.getArAccounts).mockResolvedValue({ property_id: 'HISJ', accounts: AR_ACCOUNTS })
  vi.mocked(client.getArInvoices).mockResolvedValue({ property_id: 'HISJ', invoices: AR_INVOICES })
  vi.mocked(client.getArAging).mockResolvedValue(AR_AGING)
  vi.mocked(client.applyArReceipt).mockResolvedValue({
    ar_receipt_id: 1,
    invoice_status: 'paid',
    journal_entry_id: 42,
  })
  vi.mocked(client.syncArFromPms).mockResolvedValue({
    property_id: 'HISJ',
    business_date: '2026-07-07',
    synced_count: 1,
    skipped_count: 0,
  })
  vi.mocked(client.getApVendors).mockResolvedValue({ vendors: AP_VENDORS })
  vi.mocked(client.getApBills).mockResolvedValue({ property_id: 'HISJ', bills: AP_BILLS })
  vi.mocked(client.getApAging).mockResolvedValue(AP_AGING)
  vi.mocked(client.approveApBill).mockResolvedValue({ ...AP_BILLS[0]!, status: 'approved' })
})

describe('ArApPage', () => {
  it('renders AR aging and applies a cash receipt to an open invoice', async () => {
    const user = userEvent.setup()
    renderArApPage(['org_admin'])

    expect(await screen.findByText('INV-1001')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /apply receipt/i }))
    await user.click(screen.getByRole('button', { name: /post receipt/i }))

    await waitFor(() => {
      expect(client.applyArReceipt).toHaveBeenCalledWith(
        10,
        expect.objectContaining({ amount: '1000.00' }),
      )
    })
  })

  it('switches to Payables tab and approves a draft vendor bill', async () => {
    const user = userEvent.setup()
    renderArApPage(['accountant'])

    await user.click(await screen.findByRole('tab', { name: /payables/i }))
    expect(await screen.findByText('SYS-8801')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /approve & post/i }))
    await waitFor(() => {
      expect(client.approveApBill).toHaveBeenCalledWith(20)
    })
  })

  it('hides write actions for read-only roles (department_manager)', async () => {
    renderArApPage(['department_manager'])

    expect(await screen.findByText('INV-1001')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /apply receipt/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /sync from pms/i })).not.toBeInTheDocument()
  })

  it('hides Export Bank Batch for read-only roles and disables it when no approved/partial bills exist', async () => {
    const user = userEvent.setup()

    // Read-only role on Payables tab does not see Export Bank Batch.
    const { unmount } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <AuthContext.Provider value={AUTHED_CONTEXT}>
          <RouterProvider router={createAppRouter(createMemoryHistory({ initialEntries: ['/arap'] }))} />
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    vi.mocked(client.getMe).mockResolvedValue({
      subject: 'u-ro',
      username: 'mgr',
      roles: ['department_manager'],
    })
    await user.click(await screen.findByRole('tab', { name: /payables/i }))
    expect(await screen.findByText('SYS-8801')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /export bank batch/i })).not.toBeInTheDocument()
    unmount()

    // Writer role sees Export Bank Batch disabled when only draft bills exist.
    renderArApPage(['accountant'])
    await user.click(await screen.findByRole('tab', { name: /payables/i }))
    expect(await screen.findByText('SYS-8801')).toBeInTheDocument()
    const btn = screen.getByRole('button', { name: /export bank batch/i })
    expect(btn).toBeDisabled()
    expect(btn).toHaveAttribute('title', expect.stringMatching(/approve at least one/i))
  })

  it('lists only approved/partial bills, adapts fields by rail format, and exports UK BACS batch', async () => {
    const user = userEvent.setup()
    const bills: ApBill[] = [
      AP_BILLS[0]!, // draft (excluded)
      {
        ...AP_BILLS[0]!,
        bill_id: 21,
        invoice_number: 'SYS-APPROVED',
        status: 'approved',
        total_amount: '500.00',
        balance_due: '500.00',
      },
      {
        ...AP_BILLS[0]!,
        bill_id: 22,
        invoice_number: 'SYS-PARTIAL',
        status: 'partial',
        total_amount: '300.00',
        paid_amount: '100.00',
        balance_due: '200.00',
      },
      {
        ...AP_BILLS[0]!,
        bill_id: 23,
        invoice_number: 'SYS-PAID',
        status: 'paid',
        total_amount: '100.00',
        paid_amount: '100.00',
        balance_due: '0.00',
      },
    ]
    vi.mocked(client.getApBills).mockResolvedValue({ property_id: 'HISJ', bills })

    const fakeBlob = new Blob(['sort,acct'], { type: 'text/csv' })
    vi.mocked(client.exportApBatch).mockResolvedValue({
      blob: fakeBlob,
      filename: 'ap-batch-HISJ-2026-07-15.bacs.csv',
    })

    const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-bacs')
    const revokeUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    try {
      renderArApPage(['org_admin'])
      await user.click(await screen.findByRole('tab', { name: /payables/i }))
      expect(await screen.findByText('SYS-APPROVED')).toBeInTheDocument()

      await user.click(screen.getByRole('button', { name: /export bank batch/i }))
      const dialog = screen.getByRole('dialog', { name: /export bank batch/i })

      // Only approved & partial bills appear as selectable items.
      expect(within(dialog).getByLabelText('Select bill SYS-APPROVED')).toBeChecked()
      expect(within(dialog).getByLabelText('Select bill SYS-PARTIAL')).toBeChecked()
      expect(within(dialog).queryByLabelText('Select bill SYS-8801')).not.toBeInTheDocument()
      expect(within(dialog).queryByLabelText('Select bill SYS-PAID')).not.toBeInTheDocument()

      // Switch through formats and verify rail-specific labels/fields update.
      const formatSelect = within(dialog).getByLabelText('Bank batch format')
      await user.selectOptions(formatSelect, 'au_aba')
      expect(within(dialog).getByLabelText('Originator BSB')).toBeInTheDocument()
      expect(within(dialog).getByLabelText('Originator APCA User ID')).toBeInTheDocument()
      expect(within(dialog).getByLabelText('Originator FI Code (3 chars)')).toBeInTheDocument()

      await user.selectOptions(formatSelect, 'ca_cpa005')
      expect(within(dialog).getByLabelText('Originator Institution-Transit (III-TTTTT)')).toBeInTheDocument()
      expect(within(dialog).getByLabelText('Originator Originator ID (10 digits)')).toBeInTheDocument()

      await user.selectOptions(formatSelect, 'sepa_pain001')
      expect(within(dialog).getByLabelText('Originator IBAN')).toBeInTheDocument()
      expect(within(dialog).getByLabelText('Originator BIC')).toBeInTheDocument()
      expect(within(dialog).getByLabelText('SYS-APPROVED IBAN')).toBeInTheDocument()
      expect(within(dialog).queryByLabelText('Originator Sort Code')).not.toBeInTheDocument()

      // Switch back to uk_bacs, uncheck partial bill, fill originator + payee, and submit.
      await user.selectOptions(formatSelect, 'uk_bacs')
      await user.click(within(dialog).getByLabelText('Select bill SYS-PARTIAL'))

      const dateInput = within(dialog).getByLabelText('Execution date')
      await user.clear(dateInput)
      await user.type(dateInput, '2026-07-15')
      await user.type(within(dialog).getByLabelText('Originator name'), 'Holiday Inn Operating')
      await user.type(within(dialog).getByLabelText('Originator Sort Code'), '20-00-00')
      await user.type(within(dialog).getByLabelText('Originator Account Number'), '12345678')
      await user.type(within(dialog).getByLabelText('SYS-APPROVED Sort Code'), '40-11-22')
      await user.type(within(dialog).getByLabelText('SYS-APPROVED Account Number'), '87654321')

      await user.click(within(dialog).getByRole('button', { name: /download bank batch/i }))

      await waitFor(() => {
        expect(client.exportApBatch).toHaveBeenCalledWith({
          property_id: 'HISJ',
          format: 'uk_bacs',
          execution_date: '2026-07-15',
          originator: {
            name: 'Holiday Inn Operating',
            bank_id: '20-00-00',
            account_number: '12345678',
          },
          payments: [
            {
              bill_id: 21,
              bank_id: '40-11-22',
              account_number: '87654321',
              reference: 'SYS-APPROVED',
            },
          ],
        })
      })

      expect(createUrlSpy).toHaveBeenCalledWith(fakeBlob)
      expect(clickSpy).toHaveBeenCalledTimes(1)
      expect(revokeUrlSpy).toHaveBeenCalledWith('blob:mock-bacs')
      expect(screen.queryByRole('dialog', { name: /export bank batch/i })).not.toBeInTheDocument()
      expect(
        await screen.findByText('Downloaded ap-batch-HISJ-2026-07-15.bacs.csv'),
      ).toBeInTheDocument()
    } finally {
      createUrlSpy.mockRestore()
      revokeUrlSpy.mockRestore()
      clickSpy.mockRestore()
    }
  })

  it('shows inline error in Export Bank Batch modal on API failure', async () => {
    const user = userEvent.setup()
    vi.mocked(client.getApBills).mockResolvedValue({
      property_id: 'HISJ',
      bills: [
        {
          ...AP_BILLS[0]!,
          bill_id: 21,
          invoice_number: 'SYS-SEPA',
          status: 'approved',
          balance_due: '500.00',
        },
      ],
    })
    vi.mocked(client.exportApBatch).mockRejectedValue(
      new client.ApiError(422, 'Invalid IBAN checksum'),
    )

    renderArApPage(['org_admin'])
    await user.click(await screen.findByRole('tab', { name: /payables/i }))
    await user.click(await screen.findByRole('button', { name: /export bank batch/i }))
    const dialog = screen.getByRole('dialog', { name: /export bank batch/i })

    await user.selectOptions(within(dialog).getByLabelText('Bank batch format'), 'sepa_pain001')
    await user.type(within(dialog).getByLabelText('Originator name'), 'Hotel GmbH')
    await user.type(within(dialog).getByLabelText('Originator IBAN'), 'DE00BADIBAN000000')
    await user.type(within(dialog).getByLabelText('SYS-SEPA IBAN'), 'DE00BADPAYEE00000')

    await user.click(within(dialog).getByRole('button', { name: /download bank batch/i }))

    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent('Invalid IBAN checksum')
  })

  it('downloads YTD CPA Reconciliation (.xlsx) cleanly for read-only operators without exposing write actions', async () => {
    const user = userEvent.setup()
    const fakeBlob = new Blob(['PK\x03\x04'], {
      type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    })
    vi.mocked(client.downloadReconciliationPackXlsx).mockResolvedValue({
      blob: fakeBlob,
      filename: 'reconciliation_pack_HISJ_ytd.xlsx',
    })

    const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-recon')
    const revokeUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    try {
      renderArApPage(['department_manager'])
      expect(await screen.findByText('INV-1001')).toBeInTheDocument()

      // Read-only operator still cannot see write buttons, but CAN download the CPA reconciliation pack.
      expect(screen.queryByRole('button', { name: /apply receipt/i })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: /sync from pms/i })).not.toBeInTheDocument()

      const dlBtn = screen.getByRole('button', { name: 'Download CPA Reconciliation (.xlsx)' })
      await user.click(dlBtn)

      const today = new Date().toISOString().slice(0, 10)
      const ytdStart = `${today.slice(0, 4)}-01-01`
      await waitFor(() => {
        expect(client.downloadReconciliationPackXlsx).toHaveBeenCalledWith({
          property_id: 'HISJ',
          from_date: ytdStart,
          to_date: today,
        })
      })
      expect(createUrlSpy).toHaveBeenCalledWith(fakeBlob)
      expect(clickSpy).toHaveBeenCalledTimes(1)
      expect(revokeUrlSpy).toHaveBeenCalledWith('blob:mock-recon')
    } finally {
      createUrlSpy.mockRestore()
      revokeUrlSpy.mockRestore()
      clickSpy.mockRestore()
    }
  })

  it('shows inline error alert when CPA Reconciliation (.xlsx) download fails', async () => {
    const user = userEvent.setup()
    vi.mocked(client.downloadReconciliationPackXlsx).mockRejectedValue(
      new client.ApiError(500, 'Reconciliation export failed'),
    )

    renderArApPage(['org_admin'])
    expect(await screen.findByText('INV-1001')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Download CPA Reconciliation (.xlsx)' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Reconciliation export failed')
  })
})
