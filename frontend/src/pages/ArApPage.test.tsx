import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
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
})
