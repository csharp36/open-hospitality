import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'
import type { BillingStatus } from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getBillingStatus: vi.fn(),
  createBillingCheckout: vi.fn(),
  createBillingPortal: vi.fn(),
}))

vi.mock('../api/checklist', () => ({
  getChecklist: vi.fn(),
  dismissItem: vi.fn(),
  restoreItem: vi.fn(),
}))

import {
  ApiError,
  createBillingCheckout,
  createBillingPortal,
  getBillingStatus,
  getMe,
  getProperties,
} from '../api/client'
import { getChecklist } from '../api/checklist'

function renderBillingRoute(initialPath = '/billing') {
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

function makeBillingStatus(overrides: Partial<BillingStatus> = {}): BillingStatus {
  return {
    configured: true,
    provider: 'stripe',
    status: 'not_started',
    plan_code: 'pro_per_property',
    price_display: '$149 / property / month',
    trial_days: 30,
    property_count: 2,
    property_seats: 2,
    trial_ends_at: null,
    current_period_end: null,
    cancel_at_period_end: false,
    has_customer: false,
    has_subscription: false,
    available_plans: [
      {
        plan_code: 'core_per_property',
        name: 'Core Reporting',
        price_display: '$49 / property / month',
        badge: null,
        summary: 'Automated night-audit ingestion, USALI operating statements, and accounting exports.',
        features: [
          'USALI Summary Operating Statement & KPIs',
          'Automated night-audit email inbox & PMS parsers',
        ],
      },
      {
        plan_code: 'pro_per_property',
        name: 'Full Back-Office (Pro)',
        price_display: '$149 / property / month',
        badge: 'Recommended',
        summary: 'Everything in Core plus hotel-native accounting, banking, labor, and AI copilot.',
        features: [
          'Everything in Core Reporting',
          'AP bills, AR direct billing & bank feed reconciliation',
        ],
      },
    ],
    ...overrides,
  }
}

beforeEach(() => {
  vi.mocked(getMe).mockResolvedValue({
    subject: 'owner-sub',
    username: 'hotel.owner',
    roles: ['org_admin'],
  })
  vi.mocked(getProperties).mockResolvedValue([
    {
      property_id: 'HISJ',
      pms_source: 'OPERA',
      first_date: '2026-07-01',
      last_date: '2026-07-31',
      name: 'Harbor Hotel',
    },
  ])
  vi.mocked(getChecklist).mockResolvedValue({
    items: [],
    open_count: 0,
    error_count: 0,
    all_clear: true,
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

describe('BillingPage', () => {
  it('renders not_started state for org_admin and starts Stripe Checkout on click', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'not_started',
        property_count: 3,
        property_seats: 3,
        trial_days: 30,
        has_customer: false,
        has_subscription: false,
      }),
    )
    vi.mocked(createBillingCheckout).mockResolvedValue({
      checkout_url: 'https://checkout.stripe.com/c/pay/cs_test_999',
      session_id: 'cs_test_999',
    })
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })

    renderBillingRoute()

    expect(await screen.findByText('Not Started')).toBeInTheDocument()
    expect(screen.getAllByText('$149 / property / month').length).toBeGreaterThan(0)
    expect(screen.getByText('3 active / 3 billed')).toBeInTheDocument()
    expect(
      screen.getByText(/Open Hospitality never stores card numbers/i),
    ).toBeInTheDocument()

    const startBtn = screen.getByRole('button', { name: 'Add card & start 30-day free trial' })
    fireEvent.click(startBtn)

    await waitFor(() => expect(createBillingCheckout).toHaveBeenCalledOnce())
    expect(createBillingCheckout).toHaveBeenCalledWith('pro_per_property')
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith('https://checkout.stripe.com/c/pay/cs_test_999'),
    )
    expect(
      screen.queryByRole('button', { name: /Manage card & invoices/i }),
    ).not.toBeInTheDocument()
  })

  it('renders trialing and active states with dates and opens Stripe Billing Portal', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'trialing',
        trial_ends_at: '2027-01-20T00:00:00Z',
        current_period_end: '2027-02-20T00:00:00Z',
        has_customer: true,
        has_subscription: true,
      }),
    )
    vi.mocked(createBillingPortal).mockResolvedValue({
      portal_url: 'https://billing.stripe.com/p/session/bps_test_123',
    })
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })

    renderBillingRoute()

    expect(await screen.findByText('Trialing')).toBeInTheDocument()
    expect(screen.getByText('Jan 20, 2027')).toBeInTheDocument()
    expect(screen.getByText('Feb 20, 2027')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /Add card & start/i }),
    ).not.toBeInTheDocument()

    const portalBtn = screen.getByRole('button', {
      name: /Manage card & invoices \(Stripe Portal\)/i,
    })
    fireEvent.click(portalBtn)

    await waitFor(() => expect(createBillingPortal).toHaveBeenCalledOnce())
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith('https://billing.stripe.com/p/session/bps_test_123'),
    )
  })

  it('renders active status badge with renewal date and portal action', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'active',
        trial_ends_at: null,
        current_period_end: '2027-03-15T00:00:00Z',
        has_customer: true,
        has_subscription: true,
      }),
    )

    renderBillingRoute()

    expect(await screen.findByText('Active')).toBeInTheDocument()
    expect(screen.getByText('Mar 15, 2027')).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: /Manage card & invoices \(Stripe Portal\)/i }),
    ).toBeInTheDocument()
  })

  it('shows past_due warning banner and ?checkout=success return banner', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'past_due',
        has_customer: true,
        has_subscription: true,
      }),
    )

    renderBillingRoute('/billing?checkout=success')

    expect(await screen.findByRole('status', { name: 'Checkout completed' })).toHaveTextContent(
      /Stripe Checkout completed/i,
    )
    expect(await screen.findByText('Past Due')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent(/Payment past due/i)
  })

  it('shows ?checkout=canceled return banner', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(makeBillingStatus())

    renderBillingRoute('/billing?checkout=canceled')

    expect(await screen.findByRole('status', { name: 'Checkout canceled' })).toHaveTextContent(
      /Stripe Checkout was canceled/i,
    )
  })

  it('renders read-only view with hidden action buttons for non-org_admin users', async () => {
    vi.mocked(getMe).mockResolvedValue({
      subject: 'gm-sub',
      username: 'property.gm',
      roles: ['property_gm'],
    })
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'not_started',
        has_customer: true,
        has_subscription: false,
      }),
    )

    renderBillingRoute()

    expect(await screen.findByText('Not Started')).toBeInTheDocument()
    expect(screen.getByText(/Read-only view/i)).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /Add card & start/i }),
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /Manage card & invoices/i }),
    ).not.toBeInTheDocument()
  })

  it('shows honest unconfigured note when billing is disabled on the deployment', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        configured: false,
        provider: 'none',
      }),
    )

    renderBillingRoute()

    expect(
      await screen.findByText(/Billing is not enabled on this deployment/i),
    ).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /Add card & start/i }),
    ).not.toBeInTheDocument()
  })

  it('displays an alert when checkout fails', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(makeBillingStatus())
    vi.mocked(createBillingCheckout).mockRejectedValue(
      new ApiError(502, 'Stripe upstream unavailable'),
    )

    renderBillingRoute()

    fireEvent.click(
      await screen.findByRole('button', { name: 'Add card & start 30-day free trial' }),
    )
    expect(await screen.findByRole('alert')).toHaveTextContent(/Stripe upstream unavailable/i)
  })

  it('displays a currency badge for non-USD subscriptions and hides it for USD', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'active',
        currency: 'GBP',
        price_display: '£31 / property / month',
        has_customer: true,
        has_subscription: true,
      }),
    )

    renderBillingRoute()

    expect(await screen.findByText('GBP')).toBeInTheDocument()
    expect(screen.getAllByText('£31 / property / month').length).toBeGreaterThan(0)
  })

  it('omits the currency badge when subscription currency is USD', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'active',
        currency: 'USD',
        has_customer: true,
        has_subscription: true,
      }),
    )

    renderBillingRoute()

    expect(await screen.findByText('Active')).toBeInTheDocument()
    expect(screen.queryByText('USD')).not.toBeInTheDocument()
  })

  it('renders both Core Reporting and Full Back-Office (Pro) tiers', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'not_started',
        available_plans: undefined,
      }),
    )

    renderBillingRoute()

    expect(await screen.findByText('Core Reporting')).toBeInTheDocument()
    expect(screen.getByText('$49 / property / month')).toBeInTheDocument()
    expect(screen.getByText('Full Back-Office (Pro)')).toBeInTheDocument()
    expect(screen.getAllByText('$149 / property / month').length).toBeGreaterThan(0)
    expect(screen.getByText('Recommended')).toBeInTheDocument()
  })

  it('defaults checkout to pro_per_property and submits core_per_property when Core is selected', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'not_started',
        has_customer: false,
        has_subscription: false,
      }),
    )
    vi.mocked(createBillingCheckout).mockResolvedValue({
      checkout_url: 'https://checkout.stripe.com/c/pay/cs_test_core',
      session_id: 'cs_test_core',
    })
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })

    renderBillingRoute()

    const coreBtn = await screen.findByRole('button', { name: /Core Reporting/i })
    const proBtn = screen.getByRole('button', { name: /Full Back-Office \(Pro\)/i })
    expect(proBtn).toHaveAttribute('aria-pressed', 'true')
    expect(coreBtn).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(coreBtn)
    expect(coreBtn).toHaveAttribute('aria-pressed', 'true')
    expect(proBtn).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(screen.getByRole('button', { name: 'Add card & start 30-day free trial' }))

    await waitFor(() =>
      expect(createBillingCheckout).toHaveBeenCalledWith('core_per_property'),
    )
    await waitFor(() =>
      expect(assign).toHaveBeenCalledWith('https://checkout.stripe.com/c/pay/cs_test_core'),
    )
  })

  it('initializes selected plan from billing.plan_code when core_per_property', async () => {
    vi.mocked(getBillingStatus).mockResolvedValue(
      makeBillingStatus({
        status: 'canceled',
        plan_code: 'core_per_property',
        price_display: '$49 / property / month',
        has_customer: true,
        has_subscription: false,
      }),
    )
    vi.mocked(createBillingCheckout).mockResolvedValue({
      checkout_url: 'https://checkout.stripe.com/c/pay/cs_test_core_re',
      session_id: 'cs_test_core_re',
    })
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })

    renderBillingRoute()

    const coreBtn = await screen.findByRole('button', { name: /Core Reporting/i })
    const proBtn = screen.getByRole('button', { name: /Full Back-Office \(Pro\)/i })
    expect(coreBtn).toHaveAttribute('aria-pressed', 'true')
    expect(proBtn).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(screen.getByRole('button', { name: 'Add card & start 30-day free trial' }))

    await waitFor(() =>
      expect(createBillingCheckout).toHaveBeenCalledWith('core_per_property'),
    )
  })
})
