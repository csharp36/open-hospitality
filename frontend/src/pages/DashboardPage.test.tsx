// The dashboard hero panel. What is worth pinning is not the gradient — it is
// that the three counts come from the statistics feed and that a date with no
// statistics says so instead of printing zeros.

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getSos: vi.fn(),
  getProperties: vi.fn(),
  getMe: vi.fn(),
  getAiBriefing: vi.fn(),
  resolveAnomaly: vi.fn(),
  restoreAnomaly: vi.fn(),
}))

vi.mock('../api/checklist', () => ({
  getChecklist: vi.fn(),
  dismissItem: vi.fn(),
  restoreItem: vi.fn(),
}))

import {
  getAiBriefing,
  getMe,
  getProperties,
  getSos,
  resolveAnomaly,
  restoreAnomaly,
} from '../api/client'
import type { AiBriefing } from '../api/types'
import { getChecklist } from '../api/checklist'
import { createAppRouter } from '../router'
import { AuthContext } from '../auth/authContext'
import { AUTHED_CONTEXT, HISJ_PROPERTY, makeSosReport } from '../test/fixtures'

function stat(metric_code: string, day: string | null) {
  return {
    metric_code, day, mtd: null, ytd: null,
    day_prior: null, mtd_prior: null, ytd_prior: null,
  }
}

function renderDashboard() {
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/dashboard'] }))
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
  vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'u', roles: ['property_gm'] })
  vi.mocked(getProperties).mockResolvedValue([HISJ_PROPERTY])
  // All clear by default so the setup card stays out of every other test in
  // this file.
  vi.mocked(getChecklist).mockResolvedValue({
    items: [], open_count: 0, error_count: 0, all_clear: true,
  })
  vi.mocked(getAiBriefing).mockRejectedValue(new Error('not mocked for hero test'))
  vi.mocked(getSos).mockResolvedValue(
    makeSosReport({
      total_operating_revenue: '28786.0000',
      statistics: [
        stat('ARRIVALS', '22.0000'),
        stat('DEPARTURES', '23.0000'),
        // "still vacant tonight" — NOT the denominator occupancy is computed
        // against, which is TOTAL_ROOMS.
        stat('ROOMS_AVAILABLE', '18.0000'),
      ],
    }),
  )
})

describe('DashboardPage hero panel', () => {
  it('carries the front-desk triad off the statistics feed', async () => {
    renderDashboard()
    // Wait on a VALUE, not on the panel: the panel renders before its query
    // settles, so awaiting the region alone races the data it is asserting.
    expect(await screen.findByText('22')).toBeInTheDocument()

    const panel = screen.getByRole('region', { name: 'Today at a glance' })
    expect(within(panel).getByText('Arrivals')).toBeInTheDocument()
    expect(within(panel).getByText('Departures')).toBeInTheDocument()
    expect(within(panel).getByText('23')).toBeInTheDocument()
    expect(within(panel).getByText('Available')).toBeInTheDocument()
    expect(within(panel).getByText('18')).toBeInTheDocument()
  })

  // The headline is month-to-date on purpose: the KPI row below already
  // carries today's revenue, and a hero that repeats the tile under it is
  // decoration rather than information.
  it('headlines month-to-date revenue, not today’s', async () => {
    renderDashboard()
    expect(await screen.findByText('$28,786')).toBeInTheDocument()
    expect(screen.getByText(/to date/)).toBeInTheDocument()
  })

  // A date the PMS never delivered must not print zeros — a zero arrival count
  // reads as "nobody is checking in", which is a different fact from "we do
  // not know yet".
  it('shows an em dash, not zero, when the day has no statistics', async () => {
    vi.mocked(getSos).mockResolvedValue(
      makeSosReport({ statistics: [], total_operating_revenue: '28786.0000' }),
    )
    renderDashboard()
    // The revenue headline proves the query SETTLED, so the dashes below are
    // "no statistics", not "not loaded yet".
    await screen.findByText('$28,786')

    const panel = screen.getByRole('region', { name: 'Today at a glance' })
    expect(within(panel).queryByText('0')).not.toBeInTheDocument()
    expect(within(panel).getAllByText('—')).toHaveLength(3)
  })
})

// A first-run pointer to /setup, not a second checklist: it says how much is
// left and gets out of the way for good once setup is finished.
describe('DashboardPage — setup card', () => {
  it('points at /setup while items are open', async () => {
    vi.mocked(getChecklist).mockResolvedValue({
      items: [], open_count: 2, error_count: 0, all_clear: false,
    })
    renderDashboard()
    const link = await screen.findByRole('link', { name: /finish setting up/i })
    expect(link).toHaveAttribute('href', '/setup')
    expect(screen.getByText('2 items still to set up')).toBeInTheDocument()
  })

  it('retires at all_clear', async () => {
    vi.mocked(getChecklist).mockResolvedValue({
      items: [], open_count: 0, error_count: 0, all_clear: true,
    })
    renderDashboard()
    // Anchor on settled dashboard data first: asserting absence on the very
    // first tick would pass against a card that has simply not rendered yet.
    await screen.findByText('$28,786')
    await waitFor(() => expect(screen.queryByRole('link', { name: /finish setting up/i })).toBeNull())
  })

  // THE divergence case, and the reason the card gates on all_clear. An
  // open_count-gated card would vanish here — at the one moment the operator
  // needs to know something is wrong.
  it('stays, and says nothing could be checked, when every probe failed', async () => {
    vi.mocked(getChecklist).mockResolvedValue({
      items: [], open_count: 0, error_count: 5, all_clear: false,
    })
    renderDashboard()
    expect(await screen.findByRole('link', { name: /finish setting up/i })).toBeInTheDocument()
    expect(screen.getByText('Could not check 5 items')).toBeInTheDocument()
    expect(screen.queryByText(/0 items/i)).toBeNull()
  })

  // Errors AND open items are two different facts. Two sentences, two
  // numerals — never the 5 that folds "we could not check these" into "these
  // are still to do".
  it('keeps the unchecked count apart from the open count when both exist', async () => {
    vi.mocked(getChecklist).mockResolvedValue({
      items: [], open_count: 3, error_count: 2, all_clear: false,
    })
    renderDashboard()
    expect(
      await screen.findByText('Could not check 2 items. 3 other items still to set up'),
    ).toBeInTheDocument()
    expect(screen.queryByText(/5 items/i)).toBeNull()
  })

  it('counts one open item in the singular', async () => {
    vi.mocked(getChecklist).mockResolvedValue({
      items: [], open_count: 1, error_count: 0, all_clear: false,
    })
    renderDashboard()
    expect(await screen.findByText('1 item still to set up')).toBeInTheDocument()
  })
})

function sampleBriefing(over: Partial<AiBriefing> = {}): AiBriefing {
  return {
    property_id: 'HISJ',
    property_name: 'Holiday Inn & Suites San Jose',
    as_of_date: '2026-07-07',
    provider_mode: 'deterministic',
    model: 'deterministic-v1',
    provider_warning: null,
    headline: 'Steady weekday occupancy with one ledger variance to review.',
    narrative: 'Occupancy held at 83.5% against 115 available rooms.',
    disclosure_redacted: false,
    disclosure_notes: [],
    grounding_verified: true,
    grounding_warnings: [],
    highlights: [],
    alerts: [
      {
        id: 'occ-divergence-2026-07-07',
        severity: 'warning',
        category: 'reconciliation',
        title: 'Occupancy variance vs PMS flash',
        detail: 'Computed occupancy differs from PMS flash by 2.4 pts.',
        metric_label: '+2.4 pts',
        deep_link: '/performance',
        ask_prompt: 'Explain the occupancy variance on 2026-07-07',
      },
    ],
    resolved_alerts: [
      {
        id: 'late-night-audit-2026-07-06',
        severity: 'info',
        category: 'night_audit',
        title: 'Late trial balance delivery',
        detail: 'Arrived 45 minutes past cut-off.',
        metric_label: '45m',
        deep_link: '/night-audit',
        ask_prompt: 'Why was trial balance late?',
        resolution: {
          status: 'dismissed',
          note: 'PMS maintenance window',
          resolved_by: 'gm.user',
          resolved_at: '2026-07-07T08:15:00Z',
        },
      },
    ],
    resolved_count: 1,
    ...over,
  }
}

describe('DashboardPage — occupancy OOO denominator & freshness', () => {
  it('shows exact available and OOO denominator breakdown on Occupancy tile', async () => {
    vi.mocked(getSos).mockResolvedValue(
      makeSosReport({
        total_operating_revenue: '28786.0000',
        statistics: [
          stat('OCCUPANCY_PCT', '83.5'),
          stat('ROOMS_OCCUPIED', '96'),
          stat('ROOMS_AVAILABLE', '115'),
          stat('TOTAL_ROOMS', '120'),
          stat('ARRIVALS', '22'),
          stat('DEPARTURES', '23'),
        ],
      }),
    )
    renderDashboard()
    expect(
      await screen.findByText('96 / 115 avail (120 total − 5 OOO)'),
    ).toBeInTheDocument()
    expect(screen.getByText(/Latest Night Audit · 2026-07-07/)).toBeInTheDocument()
  })
})

describe('DashboardPage — morning briefing anomaly lifecycle', () => {
  it('acknowledges/dismisses an active alert with optional note and invalidates briefing', async () => {
    vi.mocked(getAiBriefing).mockResolvedValue(sampleBriefing())
    vi.mocked(resolveAnomaly).mockResolvedValue({
      anomaly_id: 'occ-divergence-2026-07-07',
      property_id: 'HISJ',
      status: 'dismissed',
      note: 'Expected comp adjustment',
      resolved_by: 'u',
      resolved_at: '2026-07-07T09:00:00Z',
    })

    renderDashboard()
    const briefingRegion = await screen.findByRole('region', { name: 'Owner Morning Briefing' })
    expect(within(briefingRegion).getByText('Occupancy variance vs PMS flash')).toBeInTheDocument()

    fireEvent.click(within(briefingRegion).getByRole('button', { name: 'Dismiss' }))
    fireEvent.change(within(briefingRegion).getByLabelText('Resolution note'), {
      target: { value: 'Expected comp adjustment' },
    })
    fireEvent.click(within(briefingRegion).getByRole('button', { name: 'Confirm dismiss' }))

    await waitFor(() =>
      expect(resolveAnomaly).toHaveBeenCalledWith('occ-divergence-2026-07-07', {
        property_id: 'HISJ',
        status: 'dismissed',
        note: 'Expected comp adjustment',
      }),
    )
    await waitFor(() => expect(getAiBriefing).toHaveBeenCalledTimes(2))
  })

  it('expands resolved alerts via toggle pill and restores an alert in one click', async () => {
    vi.mocked(getAiBriefing).mockResolvedValue(sampleBriefing())
    vi.mocked(restoreAnomaly).mockResolvedValue({
      restored: true,
      anomaly_id: 'late-night-audit-2026-07-06',
    })

    renderDashboard()
    const briefingRegion = await screen.findByRole('region', { name: 'Owner Morning Briefing' })

    const toggleBtn = within(briefingRegion).getByRole('button', {
      name: /1 resolved \/ dismissed/i,
    })
    expect(within(briefingRegion).queryByText('Late trial balance delivery')).toBeNull()

    fireEvent.click(toggleBtn)
    const resolvedRegion = within(briefingRegion).getByRole('region', {
      name: 'Resolved anomalies',
    })
    expect(within(resolvedRegion).getByText('Late trial balance delivery')).toBeInTheDocument()
    expect(within(resolvedRegion).getByText('Note: PMS maintenance window')).toBeInTheDocument()
    expect(within(resolvedRegion).getByText(/By gm\.user/)).toBeInTheDocument()

    fireEvent.click(within(resolvedRegion).getByRole('button', { name: 'Restore' }))

    await waitFor(() =>
      expect(restoreAnomaly).toHaveBeenCalledWith('late-night-audit-2026-07-06', 'HISJ'),
    )
    await waitFor(() => expect(getAiBriefing).toHaveBeenCalledTimes(2))
  })
})
