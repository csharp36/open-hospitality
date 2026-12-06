import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'
import type { GopBridgeResponse } from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getGopBridge: vi.fn(),
}))
import { getGopBridge, getMe, getProperties } from '../api/client'

function sampleBridge(): GopBridgeResponse {
  return {
    property_id: 'HISJ',
    property_name: 'Harbor Hotel',
    from_date: '2026-07-01',
    to_date: '2026-07-31',
    available: true,
    gop_suppressed: false,
    unavailable_reason: null,
    revenue_basis: 'gl',
    lines: [
      { key: 'gop', label: 'Gross Operating Profit (GOP)', amount: '60000.00', pct_of_revenue: '60.00', source: 'derived', is_subtotal: true, definition: 'Revenue - OpEx' },
      { key: 'ebitda', label: 'EBITDA', amount: '52000.00', pct_of_revenue: '52.00', source: 'derived', is_subtotal: true, definition: 'GOP - Mgmt - Fixed' },
      { key: 'noi', label: 'Net Operating Income (NOI)', amount: '48000.00', pct_of_revenue: '48.00', source: 'derived', is_subtotal: true, definition: 'EBITDA - FF&E' },
      { key: 'net_income', label: 'Net Income (Pre-Tax)', amount: '20000.00', pct_of_revenue: '20.00', source: 'derived', is_subtotal: true, definition: 'NOI - Interest - Depr' },
    ],
    summary: {
      operating_revenue: '100000.00',
      total_operating_expenses: '40000.00',
      gop: '60000.00',
      management_fees: '3000.00',
      fixed_charges: '5000.00',
      ebitda: '52000.00',
      ffe_reserve: '4000.00',
      noi: '48000.00',
      interest_expense: '20000.00',
      depreciation: '8000.00',
      net_income: '20000.00',
      scheduled_principal: '10000.00',
      total_debt_service: '30000.00',
      total_debt_balance: '4200000.00',
      dscr: '1.6000',
      min_dscr_covenant: '1.2500',
      covenant_status: 'compliant',
    },
    definitions: { dscr: 'NOI / Total Debt Service' },
    config: {
      property_id: 'HISJ',
      configured: true,
      base_mgmt_fee_pct: '0.0300',
      incentive_mgmt_fee_pct: '0.0000',
      ffe_reserve_pct: '0.0400',
      monthly_property_tax: '3000.00',
      monthly_insurance: '1500.00',
      monthly_rent_fixed: '500.00',
      monthly_depreciation: '8000.00',
      min_dscr_covenant: '1.2500',
      updated_by: 'admin',
      updated_at: '2026-07-31T00:00:00Z',
    },
    debt_tranches: [
      {
        tranche_id: 1,
        property_id: 'HISJ',
        lender_name: 'First Commercial Bank',
        tranche_name: 'Senior Mortgage',
        original_principal: '5000000.00',
        current_balance: '4200000.00',
        annual_interest_rate: '0.06500',
        monthly_principal: '10000.00',
        monthly_interest: '20000.00',
        monthly_debt_service: '30000.00',
        start_date: '2024-01-01',
        maturity_date: '2034-01-01',
        is_active: true,
        notes: null,
        created_by: 'admin',
        created_at: '2026-07-01T00:00:00Z',
      },
    ],
  }
}

beforeEach(() => {
  vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'u', roles: ['org_admin'] })
  vi.mocked(getProperties).mockResolvedValue([
    { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2026-07-01', last_date: '2026-07-31', name: 'Harbor Hotel' },
  ])
  vi.mocked(getGopBridge).mockResolvedValue(sampleBridge())
})

describe('BridgePage', () => {
  it('renders GOP, EBITDA, NOI, Net Income, DSCR covenant badge, and debt schedule', async () => {
    const router = createAppRouter(createMemoryHistory({ initialEntries: ['/bridge'] }))
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <AuthContext.Provider value={AUTHED_CONTEXT}>
          <RouterProvider router={router} />
        </AuthContext.Provider>
      </QueryClientProvider>,
    )
    expect(await screen.findByText('1.60x')).toBeInTheDocument()
    expect(screen.getByText('Covenant OK')).toBeInTheDocument()
    expect(screen.getAllByText('$48,000.00').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText(/First Commercial Bank — Senior Mortgage/)).toBeInTheDocument()
  })
})
