import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router'

import type {
  BudgetVarianceResponse,
  BudgetVersionDetail,
  BudgetVersionsResponse,
  PropertyInfo,
} from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getProperties: vi.fn(),
  getMe: vi.fn(),
  getBudgetVersions: vi.fn(),
  getBudgetVersionDetail: vi.fn(),
  getBudgetVariance: vi.fn(),
  activateBudgetVersion: vi.fn(),
  cloneBudgetVersion: vi.fn(),
  updateBudgetDraftLines: vi.fn(),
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

const VERSIONS: BudgetVersionsResponse = {
  property_id: 'HISJ',
  versions: [
    {
      budget_version_id: 1,
      property_id: 'HISJ',
      fiscal_year: 2026,
      name: '2026 Original',
      status: 'active',
      is_baseline: true,
      notes: null,
      created_by: 'alice.admin',
      created_at: '2026-01-02T00:00:00Z',
      activated_at: '2026-01-02T00:00:00Z',
      line_count: 24,
    },
    {
      budget_version_id: 2,
      property_id: 'HISJ',
      fiscal_year: 2026,
      name: '2026 Q3 Reforecast',
      status: 'draft',
      is_baseline: false,
      notes: null,
      created_by: 'alice.admin',
      created_at: '2026-06-20T00:00:00Z',
      activated_at: null,
      line_count: 24,
    },
  ],
}

const VARIANCE: BudgetVarianceResponse = {
  property_id: 'HISJ',
  fiscal_year: 2026,
  from_period: 1,
  to_period: 12,
  period_label: '2026-P01..P12',
  window_start: '2026-01-01',
  window_end: '2026-12-31',
  version: VERSIONS.versions[0]!,
  labor_basis: 'actual',
  money: [
    {
      line_kind: 'account',
      line_code: '4000',
      label: '4000 — Room Revenue',
      account_type: 'income',
      actual: '132000.00',
      budget: '120000.00',
      variance: '12000.00',
      variance_pct: '10.00',
      favorable: true,
    },
    {
      line_kind: 'account',
      line_code: '5000',
      label: '5000 — Rooms Labor — Wages',
      account_type: 'expense',
      actual: '38500.00',
      budget: '35000.00',
      variance: '3500.00',
      variance_pct: '10.00',
      favorable: false,
    },
  ],
  totals: {
    total_operating_revenue: {
      line_kind: 'rollup',
      line_code: 'TOTAL_OPERATING_REVENUE',
      label: 'Total Operating Revenue',
      account_type: 'income',
      actual: '132000.00',
      budget: '120000.00',
      variance: '12000.00',
      variance_pct: '10.00',
      favorable: true,
    },
    total_operating_expenses: {
      line_kind: 'rollup',
      line_code: 'TOTAL_OPERATING_EXPENSES',
      label: 'Total Operating Expenses',
      account_type: 'expense',
      actual: '38500.00',
      budget: '35000.00',
      variance: '3500.00',
      variance_pct: '10.00',
      favorable: false,
    },
    net_operating_contribution: {
      line_kind: 'rollup',
      line_code: 'NET_OPERATING_CONTRIBUTION',
      label: 'Net Operating Contribution',
      account_type: null,
      actual: '93500.00',
      budget: '85000.00',
      variance: '8500.00',
      variance_pct: '10.00',
      favorable: true,
    },
  },
  statistics: [
    {
      line_kind: 'statistic',
      line_code: 'REVPAR',
      label: 'RevPAR',
      account_type: null,
      actual: '125.00',
      budget: '120.00',
      variance: '5.00',
      variance_pct: '4.17',
      favorable: true,
    },
  ],
  labor_hours: [
    {
      line_kind: 'labor_hours',
      line_code: 'Housekeeping',
      label: 'Housekeeping Labor Hours',
      account_type: null,
      actual: '650.00',
      budget: '700.00',
      variance: '-50.00',
      variance_pct: '-7.14',
      favorable: true,
    },
  ],
}

const DRAFT_DETAIL: BudgetVersionDetail = {
  ...VERSIONS.versions[1]!,
  lines: [
    {
      line_kind: 'account',
      line_code: '4000',
      label: '4000 — Room Revenue',
      account_type: 'income',
      periods: {
        P01: '100000.00', P02: '100000.00', P03: '100000.00', P04: '100000.00',
        P05: '100000.00', P06: '100000.00', P07: '120000.00', P08: '100000.00',
        P09: '100000.00', P10: '100000.00', P11: '100000.00', P12: '100000.00',
      },
      annual_total: '1220000.00',
    },
  ],
}

function renderBudgetPage(roles: string[] = ['org_admin']) {
  vi.mocked(client.getMe).mockResolvedValue({
    subject: 'u-1',
    username: 'alice.admin',
    roles,
  })
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/budgets'] }))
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
  vi.mocked(client.getBudgetVersions).mockResolvedValue(VERSIONS)
  vi.mocked(client.getBudgetVariance).mockResolvedValue(VARIANCE)
  vi.mocked(client.getBudgetVersionDetail).mockResolvedValue(DRAFT_DETAIL)
  vi.mocked(client.activateBudgetVersion).mockResolvedValue({
    ...DRAFT_DETAIL,
    status: 'active',
    is_baseline: true,
  })
  vi.mocked(client.updateBudgetDraftLines).mockResolvedValue(DRAFT_DETAIL)
})

describe('BudgetPage', () => {
  it('renders Actual vs Budget variance across money, statistics, and labor hours', async () => {
    renderBudgetPage(['org_admin'])

    expect(await screen.findByText('4000 — Room Revenue')).toBeInTheDocument()
    expect(screen.getByText('Net Operating Contribution')).toBeInTheDocument()
    expect(screen.getByText('RevPAR')).toBeInTheDocument()
    expect(screen.getByText('Housekeeping Labor Hours')).toBeInTheDocument()
    expect(screen.getByText('-7.14%')).toBeInTheDocument()
  })

  it('activates a draft version as the reporting baseline and edits draft cells', async () => {
    const user = userEvent.setup()
    renderBudgetPage(['accountant'])

    // Click draft version to open inline editor.
    await user.click(await screen.findByRole('button', { name: '2026 Q3 Reforecast' }))
    const p07Input = await screen.findByLabelText('4000 P07')
    await user.clear(p07Input)
    await user.type(p07Input, '128000')
    await user.click(screen.getByRole('button', { name: /save 1 change/i }))

    await waitFor(() => {
      expect(client.updateBudgetDraftLines).toHaveBeenCalledWith(2, [
        { line_kind: 'account', line_code: '4000', period_num: 7, amount: '128000' },
      ])
    })

    // Promote draft to reporting baseline.
    await user.click(screen.getByRole('button', { name: /set as baseline/i }))
    await waitFor(() => {
      expect(client.activateBudgetVersion).toHaveBeenCalledWith(2)
    })
  })

  it('hides import and version mutation controls for read-only roles', async () => {
    renderBudgetPage(['department_manager'])

    expect(await screen.findByText('4000 — Room Revenue')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /import budget/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /set as baseline/i })).not.toBeInTheDocument()
  })
})
