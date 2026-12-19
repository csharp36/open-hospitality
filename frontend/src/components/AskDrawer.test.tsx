import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getAiStatus: vi.fn(),
  postAiAsk: vi.fn(),
  getGopBridge: vi.fn(),
}))

vi.mock('../api/checklist', () => ({
  getChecklist: vi.fn(),
  dismissItem: vi.fn(),
  restoreItem: vi.fn(),
}))

import { getAiStatus, getGopBridge, getMe, getProperties, postAiAsk } from '../api/client'
import { getChecklist } from '../api/checklist'
import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT, HISJ_PROPERTY } from '../test/fixtures'

function renderWithShell(initialPath = '/sos') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [initialPath] }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={AUTHED_CONTEXT}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return { router, qc }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'owner', roles: ['org_admin'] })
  vi.mocked(getProperties).mockResolvedValue([HISJ_PROPERTY])
  vi.mocked(getChecklist).mockResolvedValue({
    items: [],
    open_count: 0,
    error_count: 0,
    all_clear: true,
  })
  vi.mocked(getAiStatus).mockResolvedValue({
    provider: 'gemini',
    model: 'gemini-2.5-flash',
    live_llm_configured: true,
  })
  vi.mocked(getGopBridge).mockResolvedValue({
    property_id: 'HISJ',
    property_name: 'Holiday Inn San Jose',
    from_date: '2026-07-01',
    to_date: '2026-07-07',
    available: false,
    gop_suppressed: false,
    unavailable_reason: 'No bridge data',
    revenue_basis: 'gl',
    lines: [],
    summary: {
      operating_revenue: null,
      total_operating_expenses: null,
      gop: null,
      management_fees: null,
      fixed_charges: null,
      ebitda: null,
      ffe_reserve: null,
      noi: null,
      interest_expense: null,
      depreciation: null,
      net_income: null,
      scheduled_principal: null,
      total_debt_service: null,
      total_debt_balance: null,
      dscr: null,
      min_dscr_covenant: null,
      covenant_status: 'unavailable',
    },
    definitions: {},
    config: {
      property_id: 'HISJ',
      configured: false,
      base_mgmt_fee_pct: '0.03',
      incentive_mgmt_fee_pct: '0',
      ffe_reserve_pct: '0.04',
      monthly_property_tax: '0',
      monthly_insurance: '0',
      monthly_rent_fixed: '0',
      monthly_depreciation: '0',
      min_dscr_covenant: null,
      updated_by: null,
      updated_at: null,
    },
    debt_tranches: [],
  })
})

describe('AskDrawer', () => {
  it('opens from the top bar, renders 5 quick prompts, submits question, and shows evidence deep links', async () => {
    vi.mocked(postAiAsk).mockResolvedValue({
      answer_markdown:
        '### July Portfolio Comparison\n- **HISJ** generated **$142,500** at 84.2% occupancy.\n- **SSSJ** generated **$64,100** at 71.0% occupancy.',
      provider_mode: 'gemini',
      model: 'gemini-2.5-flash',
      provider_warning: null,
      grounding_verified: true,
      grounding_warnings: [],
      disclosure_redacted: false,
      disclosure_notes: [],
      evidence: [
        {
          tool: 'portfolio_rollup',
          label: 'Portfolio Roll-Up (July 2026)',
          deep_link: '/portfolio',
          highlights: ['Combined Revenue: $206,600', 'Weighted RevPAR: $138.40'],
        },
      ],
      suggested_followups: ['Break down weekday vs weekend ADR'],
    })

    const user = userEvent.setup()
    renderWithShell()

    const trigger = await screen.findByRole('button', {
      name: /Ask Open Hospitality or jump to a page/i,
    })
    await user.click(trigger)

    const dialog = await screen.findByRole('dialog', { name: 'Ask Open Hospitality' })
    expect(await within(dialog).findByText('Gemini · Grounded')).toBeInTheDocument()

    const quickPrompt = within(dialog).getByRole('button', {
      name: /Compare HISJ vs\. SSSJ for July/i,
    })
    expect(
      within(dialog).getByRole('button', { name: /Where is overtime or unpriced labor/i }),
    ).toBeInTheDocument()
    expect(
      within(dialog).getByRole('button', { name: /What group demand surge/i }),
    ).toBeInTheDocument()
    expect(
      within(dialog).getByRole('button', { name: /How is our DSCR vs\. lender covenant/i }),
    ).toBeInTheDocument()
    expect(
      within(dialog).getByRole('button', { name: /Maintenance's hourly labor cost/i }),
    ).toBeInTheDocument()

    await user.click(quickPrompt)

    await waitFor(() => {
      expect(postAiAsk).toHaveBeenCalledWith(
        expect.objectContaining({
          question: 'Compare HISJ vs. SSSJ for July — revenue, RevPAR, and weekday pattern',
          property_id: 'HISJ',
          as_of_date: '2026-07-07',
        }),
      )
    })

    expect(await within(dialog).findByText('July Portfolio Comparison')).toBeInTheDocument()
    expect(within(dialog).getByText('$142,500')).toBeInTheDocument()
    expect(within(dialog).getByText('Portfolio Roll-Up (July 2026)')).toBeInTheDocument()
    expect(within(dialog).getByText(/Weighted RevPAR: \$138\.40/)).toBeInTheDocument()
    expect(
      within(dialog).getByRole('button', { name: 'Break down weekday vs weekend ADR' }),
    ).toBeInTheDocument()

    const evidenceLink = within(dialog).getByRole('link', { name: /Open view/i })
    expect(evidenceLink).toHaveAttribute('href', '/portfolio')
  })

  it('renders ADR-006 privacy disclosure banner and fallback warning banner', async () => {
    vi.mocked(postAiAsk).mockResolvedValue({
      answer_markdown:
        'Maintenance labor cost is **withheld** under ADR-006 because fewer than two priced employees worked on a contributing day.',
      provider_mode: 'deterministic_fallback',
      model: 'gemini-2.5-flash',
      provider_warning: 'Live Gemini call timed out; served deterministic grounded output.',
      grounding_verified: true,
      grounding_warnings: [],
      disclosure_redacted: true,
      disclosure_notes: [
        'Maintenance department labor cost withheld (< 2 priced employees on a contributing day).',
      ],
      evidence: [],
      suggested_followups: [],
    })

    const user = userEvent.setup()
    renderWithShell()

    // Wait for the shell to mount before sending the Cmd+K shortcut
    await screen.findByRole('button', { name: /Ask Open Hospitality or jump to a page/i })
    fireEvent.keyDown(window, { key: 'k', metaKey: true })

    const dialog = await screen.findByRole('dialog', { name: 'Ask Open Hospitality' })
    const input = within(dialog).getByLabelText('Ask Open Hospitality or jump to a page')
    await user.type(input, "What is Maintenance's hourly rate?")
    await user.click(within(dialog).getByRole('button', { name: 'Ask' }))

    expect(await within(dialog).findByText('ADR-006 Privacy Guard Active')).toBeInTheDocument()
    expect(
      within(dialog).getByText(/Maintenance department labor cost withheld/),
    ).toBeInTheDocument()
    expect(
      within(dialog).getByText(/Live Gemini call timed out; served deterministic grounded output\./),
    ).toBeInTheDocument()
    expect(within(dialog).getAllByText('Deterministic Fallback').length).toBeGreaterThanOrEqual(1)
  })

  it('supports instant Quick-Jump route navigation and closes the drawer', async () => {
    const user = userEvent.setup()
    renderWithShell('/sos')

    const trigger = await screen.findByRole('button', {
      name: /Ask Open Hospitality or jump to a page/i,
    })
    await user.click(trigger)

    const dialog = await screen.findByRole('dialog', { name: 'Ask Open Hospitality' })
    const input = within(dialog).getByLabelText('Ask Open Hospitality or jump to a page')
    await user.type(input, 'bridge')

    const quickJumpRegion = within(dialog).getByRole('region', { name: 'Quick jump routes' })
    const bridgeLink = within(quickJumpRegion).getByRole('link', { name: /GOP Bridge & DSCR/i })
    await user.click(bridgeLink)

    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Ask Open Hospitality' })).not.toBeInTheDocument()
    })
    expect(
      await screen.findByRole('heading', { name: 'GOP-to-Net-Income Bridge & DSCR' }),
    ).toBeInTheDocument()
  })
})
