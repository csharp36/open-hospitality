import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getBankProviders: vi.fn(),
  createBankLinkToken: vi.fn(),
  getBankConnections: vi.fn(),
  connectBank: vi.fn(),
  disconnectBank: vi.fn(),
  linkBankAccount: vi.fn(),
  syncBankConnection: vi.fn(),
  getBankTransactions: vi.fn(),
  matchBankTransaction: vi.fn(),
  unmatchBankTransaction: vi.fn(),
  excludeBankTransaction: vi.fn(),
  getBankReconciliation: vi.fn(),
}))

import {
  connectBank,
  createBankLinkToken,
  disconnectBank,
  excludeBankTransaction,
  getBankConnections,
  getBankProviders,
  getBankReconciliation,
  getBankTransactions,
  getMe,
  getProperties,
  matchBankTransaction,
  syncBankConnection,
} from '../api/client'
import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'

function renderBankPage() {
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/bank'] }))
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
  vi.mocked(getMe).mockResolvedValue({ subject: 'admin-1', username: 'a', roles: ['org_admin'] })
  vi.mocked(getProperties).mockResolvedValue([
    { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2026-07-07', last_date: '2026-07-07', name: 'HISJ' },
  ])
  vi.mocked(getBankProviders).mockResolvedValue({
    providers: [
      {
        provider: 'plaid',
        label: 'Plaid (US/CA/UK/EU)',
        regions: ['US', 'CA', 'UK', 'EU'],
        countries: ['US', 'CA', 'GB', 'IE', 'FR', 'DE', 'ES', 'NL'],
        configured: true,
      },
      {
        provider: 'enable_banking',
        label: 'Enable Banking (EU/DACH PSD2)',
        regions: ['EU', 'DACH'],
        countries: ['DE', 'AT', 'CH', 'FR', 'ES', 'IT', 'NL', 'IE'],
        configured: true,
      },
      {
        provider: 'truelayer',
        label: 'TrueLayer (UK/EU Open Banking)',
        regions: ['UK', 'EU'],
        countries: ['GB', 'IE', 'FR', 'DE', 'ES', 'IT', 'NL'],
        configured: true,
      },
    ],
  })
  vi.mocked(createBankLinkToken).mockResolvedValue({
    link_token: 'eb-session-token-1',
    expiration: '2026-12-30T21:00:00Z',
    provider: 'enable_banking',
    auth_url: 'https://tilisy.enablebanking.com/auth?session=1',
  })
  vi.mocked(getBankConnections).mockResolvedValue({
    connections: [
      {
        connection_id: 1,
        provider: 'plaid',
        institution_name: 'First Hotel Bank',
        connected_at: '2026-12-06T10:00:00Z',
        connected_by: 'admin-1',
        last_synced_at: '2026-12-06T12:00:00Z',
        accounts: [
          {
            bank_account_id: 10,
            connection_id: 1,
            name: 'Operating Checking',
            mask: '4821',
            subtype: 'checking',
            property_id: 'HISJ',
            gl_account_code: '1100',
            current_balance: '1250.00',
            balance_as_of: '2026-12-06T12:00:00Z',
          },
        ],
      },
    ],
  })
  vi.mocked(getBankTransactions).mockResolvedValue({
    transactions: [
      {
        bank_txn_id: 101,
        bank_account_id: 10,
        posted_date: '2026-07-08',
        authorized_date: '2026-07-07',
        amount: '1250.00',
        name: 'MERCHANT BANKCD DEPOSIT VISA/MC',
        merchant_name: 'Merchant Card Settlement',
        category: 'INCOME',
        pending: false,
        status: 'unmatched',
        excluded_reason: null,
        match: null,
        candidates: [
          {
            match_kind: 'pms_settlement',
            target_ref: 'settlement:HISJ:2026-07-07:fact:1',
            label: 'PMS settlement · Visa (2026-07-07)',
            business_date: '2026-07-07',
            amount: '1250.00',
          },
        ],
      },
    ],
  })
  vi.mocked(getBankReconciliation).mockResolvedValue({
    bank_account_id: 10,
    property_id: 'HISJ',
    gl_account_code: '1100',
    period_key: '2026-P07',
    period_start: '2026-07-01',
    period_end: '2026-07-31',
    bank_balance: '1250.00',
    gl_book_balance: '1250.00',
    variance: '0.00',
    matched_count: 1,
    matched_net: '1250.00',
    unmatched_count: 0,
    unmatched_net: '0.00',
    excluded_count: 0,
    pending_count: 0,
    reconciled: true,
  })
  vi.mocked(connectBank).mockResolvedValue({
    connection_id: 2,
    provider: 'plaid',
    institution_name: 'Second Bank',
    connected_at: '2026-12-06T12:00:00Z',
    connected_by: 'admin-1',
    last_synced_at: null,
    accounts: [],
  })
  vi.mocked(disconnectBank).mockResolvedValue(undefined)
  vi.mocked(syncBankConnection).mockResolvedValue({
    connection_id: 1,
    added: 4,
    modified: 0,
    removed: 0,
    auto_matched: 2,
    cursor: 'cursor-v1',
  })
  vi.mocked(matchBankTransaction).mockResolvedValue({
    match_id: 1,
    match_kind: 'pms_settlement',
    target_ref: 'settlement:HISJ:2026-07-07:fact:1',
    matched_amount: '1250.00',
    confidence: 'manual',
    matched_by: 'admin-1',
    matched_at: '2026-12-06T12:00:00Z',
    notes: null,
  })
  vi.mocked(excludeBankTransaction).mockResolvedValue({ status: 'excluded' })
})

describe('BankPage', () => {
  it('renders connected accounts, syncs, matches a suggested candidate, and shows period reconciliation', async () => {
    renderBankPage()

    expect(await screen.findByText(/first hotel bank/i)).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: /period reconciliation — operating checking ••••4821/i }),
    ).toBeInTheDocument()

    // Sync now reports added + auto-matched summary.
    fireEvent.click(screen.getByRole('button', { name: /sync now/i }))
    const status = await screen.findByRole('status')
    expect(syncBankConnection).toHaveBeenCalledWith(1)
    expect(status).toHaveTextContent(/4 added/i)
    expect(status).toHaveTextContent(/2 auto-matched/i)

    // Match suggested candidate on the unmatched Visa deposit.
    const table = await screen.findByRole('table', { name: 'Bank transactions' })
    fireEvent.click(within(table).getByRole('button', { name: /^match$/i }))
    await waitFor(() => {
      expect(matchBankTransaction).toHaveBeenCalledWith(101, {
        match_kind: 'pms_settlement',
        target_ref: 'settlement:HISJ:2026-07-07:fact:1',
        notes: 'PMS settlement · Visa (2026-07-07)',
      })
    })

    // Period reconciliation summary loads when period key is typed.
    fireEvent.change(screen.getByLabelText(/fiscal period/i), { target: { value: '2026-P07' } })
    expect(await screen.findByText(/^reconciled$/i)).toBeInTheDocument()
    expect(getBankReconciliation).toHaveBeenCalledWith(10, '2026-P07')
  })

  it('connects a bank, revokes on confirmed disconnect, and excludes with a reason', async () => {
    renderBankPage()
    await screen.findByText(/first hotel bank/i)

    fireEvent.change(screen.getByLabelText(/plaid public token/i), {
      target: { value: 'public-sandbox-42' },
    })
    fireEvent.click(screen.getByRole('button', { name: /connect bank/i }))
    await waitFor(() => {
      expect(connectBank).toHaveBeenCalledWith({
        public_token: 'public-sandbox-42',
        institution_name: null,
      })
    })

    // Same-card confirmation on disconnect.
    fireEvent.click(screen.getByRole('button', { name: /^disconnect$/i }))
    fireEvent.click(screen.getByRole('button', { name: /confirm revoke/i }))
    await waitFor(() => {
      expect(disconnectBank).toHaveBeenCalledWith(1)
    })

    // Exclude transaction with reason.
    fireEvent.click(screen.getByRole('button', { name: /^exclude$/i }))
    fireEvent.change(screen.getByLabelText(/exclude reason/i), {
      target: { value: 'Owner transfer' },
    })
    fireEvent.click(screen.getByRole('button', { name: /confirm exclude/i }))
    await waitFor(() => {
      expect(excludeBankTransaction).toHaveBeenCalledWith(101, 'Owner transfer')
    })
  })

  it('hides admin connect/disconnect and reconciler actions from property_gm', async () => {
    vi.mocked(getMe).mockResolvedValue({ subject: 'gm-1', username: 'g', roles: ['property_gm'] })
    renderBankPage()

    expect(await screen.findByText(/first hotel bank/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /connect bank/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /sync now/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /^match$/i })).toBeNull()
  })

  it('formats bank account balances and transactions in their native GBP/EUR currency', async () => {
    vi.mocked(getBankConnections).mockResolvedValue({
      connections: [
        {
          connection_id: 2,
          provider: 'plaid',
          institution_name: 'Barclays UK',
          connected_at: '2026-12-06T10:00:00Z',
          connected_by: 'admin-1',
          last_synced_at: '2026-12-06T12:00:00Z',
          accounts: [
            {
              bank_account_id: 20,
              connection_id: 2,
              name: 'London Operating',
              mask: '9012',
              subtype: 'checking',
              property_id: 'HISJ',
              gl_account_code: '1100',
              current_balance: '4250.50',
              balance_as_of: '2026-12-06T12:00:00Z',
              currency: 'GBP',
            },
            {
              bank_account_id: 21,
              connection_id: 2,
              name: 'Dublin Reserve',
              mask: '3344',
              subtype: 'savings',
              property_id: 'HISJ',
              gl_account_code: '1110',
              current_balance: '980.00',
              balance_as_of: '2026-12-06T12:00:00Z',
              currency: 'EUR',
            },
          ],
        },
      ],
    })
    vi.mocked(getBankTransactions).mockResolvedValue({
      transactions: [
        {
          bank_txn_id: 201,
          bank_account_id: 20,
          posted_date: '2026-07-08',
          authorized_date: '2026-07-07',
          amount: '740.25',
          currency: 'GBP',
          name: 'BARCLAYCARD SETTLEMENT',
          merchant_name: 'Barclaycard',
          category: 'INCOME',
          pending: false,
          status: 'unmatched',
          excluded_reason: null,
          match: null,
          candidates: [],
        },
        {
          bank_txn_id: 202,
          bank_account_id: 20,
          posted_date: '2026-07-09',
          authorized_date: '2026-07-08',
          amount: '315.00',
          currency: 'EUR',
          name: 'SEPA OTA PAYOUT',
          merchant_name: 'Booking.com',
          category: 'INCOME',
          pending: false,
          status: 'unmatched',
          excluded_reason: null,
          match: null,
          candidates: [],
        },
      ],
    })

    renderBankPage()

    expect(await screen.findByText(/barclays uk/i)).toBeInTheDocument()
    expect(screen.getByText('£4,250.50')).toBeInTheDocument()
    expect(screen.getByText('€980.00')).toBeInTheDocument()

    const table = await screen.findByRole('table', { name: 'Bank transactions' })
    expect(within(table).getByText('£740.25')).toBeInTheDocument()
    expect(within(table).getByText('€315.00')).toBeInTheDocument()
  })

  // --- Phase 2A: Multi-Provider Open Banking (Enable Banking & TrueLayer) ----

  it('starts an Enable Banking Open Banking session and connects with provider enable_banking', async () => {
    renderBankPage()
    await screen.findByText(/first hotel bank/i)

    const providerSelect = screen.getByLabelText(/bank feed provider/i)
    fireEvent.change(providerSelect, { target: { value: 'enable_banking' } })

    // Label switches from Plaid public token to Open Banking auth code/session token.
    const codeInput = screen.getByLabelText(/authorization code \/ session token/i)
    expect(codeInput).toBeInTheDocument()

    // Start Open Banking session calls createBankLinkToken('enable_banking') and displays auth_url.
    fireEvent.click(screen.getByRole('button', { name: /start open banking session/i }))
    await waitFor(() => {
      expect(createBankLinkToken).toHaveBeenCalledWith('enable_banking')
    })
    const status = await screen.findByRole('status')
    expect(status).toHaveTextContent(/eb-session-token-1/i)
    const consentLink = within(status).getByRole('link', { name: /open bank consent portal/i })
    expect(consentLink).toHaveAttribute(
      'href',
      'https://tilisy.enablebanking.com/auth?session=1',
    )

    fireEvent.change(codeInput, { target: { value: 'eb-auth-code-99' } })
    fireEvent.change(screen.getByLabelText(/institution label/i), {
      target: { value: 'Deutsche Bank' },
    })
    fireEvent.click(screen.getByRole('button', { name: /connect bank/i }))

    await waitFor(() => {
      expect(connectBank).toHaveBeenCalledWith({
        public_token: 'eb-auth-code-99',
        institution_name: 'Deutsche Bank',
        provider: 'enable_banking',
      })
    })
  })

  it('selects TrueLayer and connects with provider truelayer', async () => {
    vi.mocked(createBankLinkToken).mockResolvedValue({
      link_token: 'tl-link-token-7',
      expiration: '2026-12-30T21:00:00Z',
      provider: 'truelayer',
      auth_url: 'https://auth.truelayer.com/?state=tl-7',
    })

    renderBankPage()
    await screen.findByText(/first hotel bank/i)

    fireEvent.change(screen.getByLabelText(/bank feed provider/i), {
      target: { value: 'truelayer' },
    })
    fireEvent.click(screen.getByRole('button', { name: /start open banking session/i }))

    await waitFor(() => {
      expect(createBankLinkToken).toHaveBeenCalledWith('truelayer')
    })
    expect(await screen.findByRole('status')).toHaveTextContent(/tl-link-token-7/i)

    fireEvent.change(screen.getByLabelText(/authorization code \/ session token/i), {
      target: { value: 'tl-code-55' },
    })
    fireEvent.click(screen.getByRole('button', { name: /connect bank/i }))

    await waitFor(() => {
      expect(connectBank).toHaveBeenCalledWith({
        public_token: 'tl-code-55',
        institution_name: null,
        provider: 'truelayer',
      })
    })
  })
})
