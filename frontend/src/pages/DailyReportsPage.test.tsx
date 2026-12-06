import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory, RouterProvider } from '@tanstack/react-router'

import type {
  DailyReportDaysResponse,
  DailyReportDetail,
  DailyReportsListResponse,
  PropertyInfo,
  SignOffDayResponse,
} from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getProperties: vi.fn(),
  getMe: vi.fn(),
  getDailyReportDays: vi.fn(),
  getDailyReports: vi.fn(),
  getDailyReportDetail: vi.fn(),
  postDailyReportReview: vi.fn(),
  postSignOffDay: vi.fn(),
}))

import * as client from '../api/client'
import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT } from '../test/fixtures'

const PROPERTIES: PropertyInfo[] = [
  {
    property_id: 'HISJ',
    pms_source: 'OPERA',
    first_date: '2026-07-07',
    last_date: '2026-07-07',
    name: 'Holiday Inn San Jose',
  },
]

const DAYS_RESPONSE: DailyReportDaysResponse = {
  property_id: 'HISJ',
  pms_source: 'OPERA',
  days: [
    {
      property_id: 'HISJ',
      business_date: '2026-07-07',
      expected_count: 3,
      received_count: 3,
      approved_count: 0,
      flagged_count: 0,
      unreviewed_count: 3,
      missing_reports: [],
      day_status: 'pending_review',
      last_reviewed_by: null,
      last_reviewed_at: null,
      reports: [],
    },
  ],
}

const LIST_RESPONSE: DailyReportsListResponse = {
  property_id: 'HISJ',
  reports: [
    {
      report_id: 101,
      property_id: 'HISJ',
      ingest_batch_id: 10,
      pms_source: 'OPERA',
      report_type: 'manager_flash',
      report_label: 'Manager Flash',
      business_date: '2026-07-07',
      title: 'Manager Flash 07.07.2026 - Opera.pdf',
      source_file: 'Manager Flash 07.07.2026 - Opera.pdf',
      file_sha256: 'abc1234567890000',
      file_bytes: 18400,
      kind: 'single',
      intake_channel: 'night_audit',
      sections_dropped: [],
      redaction_stats: { pans_masked: 0, cells_dropped: 0, header_cells_dropped: 0 },
      created_at: '2026-07-08T08:05:00Z',
      revision_count: 1,
      is_latest: true,
      review_status: 'unreviewed',
      reviewed_by: null,
      reviewed_at: null,
      review_note: null,
    },
  ],
}

const DETAIL_RESPONSE: DailyReportDetail = {
  ...LIST_RESPONSE.reports[0]!,
  rendered_text: 'MANAGER FLASH   07-07-26\nRooms Occupied   118\nRoom Revenue   24500.00',
  words: [{ text: 'MANAGER', x0: 10, top: 10 }],
  reviews: [],
  revisions: [
    {
      report_id: 101,
      source_file: 'Manager Flash 07.07.2026 - Opera.pdf',
      file_sha256: 'abc1234567890000',
      intake_channel: 'night_audit',
      created_at: '2026-07-08T08:05:00Z',
      is_latest: true,
    },
  ],
}

const APPROVED_DETAIL: DailyReportDetail = {
  ...DETAIL_RESPONSE,
  review_status: 'approved',
  reviewed_by: 'alice.admin',
  reviewed_at: '2026-07-08T09:10:00Z',
  review_note: 'Ties to bank settlement',
  reviews: [
    {
      review_id: 501,
      report_id: 101,
      status: 'approved',
      note: 'Ties to bank settlement',
      reviewer_subject: 'admin-1',
      reviewer_username: 'alice.admin',
      created_at: '2026-07-08T09:10:00Z',
    },
  ],
}

const SIGN_OFF_RESPONSE: SignOffDayResponse = {
  property_id: 'HISJ',
  business_date: '2026-07-07',
  signed_off_count: 3,
  already_approved_count: 0,
}

function renderDailyReportsPage(roles: string[] = ['org_admin']) {
  vi.mocked(client.getMe).mockResolvedValue({
    subject: 'u-1',
    username: 'alice.admin',
    roles,
  })
  const router = createAppRouter(createMemoryHistory({ initialEntries: ['/daily-reports'] }))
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
  vi.mocked(client.getDailyReportDays).mockResolvedValue(DAYS_RESPONSE)
  vi.mocked(client.getDailyReports).mockResolvedValue(LIST_RESPONSE)
  vi.mocked(client.getDailyReportDetail).mockResolvedValue(DETAIL_RESPONSE)
  vi.mocked(client.postDailyReportReview).mockResolvedValue(APPROVED_DETAIL)
  vi.mocked(client.postSignOffDay).mockResolvedValue(SIGN_OFF_RESPONSE)
})

describe('DailyReportsPage', () => {
  it('renders business-date rollup, inspects a redacted extract, and records approval', async () => {
    const user = userEvent.setup()
    renderDailyReportsPage(['org_admin'])

    expect(await screen.findByText('Ready for sign-off')).toBeInTheDocument()
    const item = await screen.findByRole('button', { name: /manager flash/i })
    await user.click(item)

    expect(await screen.findByLabelText('Redacted report extract')).toHaveTextContent(
      'Rooms Occupied',
    )
    expect(screen.getByText(/raw bytes were never stored/i)).toBeInTheDocument()

    // Flag button requires a note >= 3 chars before submitting.
    await user.click(screen.getByRole('button', { name: /flag issue/i }))
    expect(screen.getByRole('button', { name: /submit flag/i })).toBeDisabled()

    // Switch back to Approve, enter note, and submit.
    await user.click(screen.getByRole('button', { name: /^approve$/i }))
    await user.type(screen.getByLabelText('Review note'), 'Ties to bank settlement')
    await user.click(screen.getByRole('button', { name: /approve report/i }))

    await waitFor(() => {
      expect(client.postDailyReportReview).toHaveBeenCalledWith(101, {
        status: 'approved',
        note: 'Ties to bank settlement',
      })
    })
    expect(await screen.findByText(/alice\.admin/i)).toBeInTheDocument()
  })

  it('triggers one-click day sign-off for reviewers', async () => {
    const user = userEvent.setup()
    renderDailyReportsPage(['accountant'])

    const btn = await screen.findByRole('button', { name: /sign off 2026-07-07/i })
    await user.click(btn)

    await waitFor(() => {
      expect(client.postSignOffDay).toHaveBeenCalledWith({
        property_id: 'HISJ',
        business_date: '2026-07-07',
      })
    })
  })

  it('hides sign-off controls for read-only roles (department_manager)', async () => {
    const user = userEvent.setup()
    renderDailyReportsPage(['department_manager'])

    expect(await screen.findByText('Ready for sign-off')).toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: /sign off 2026-07-07/i }),
    ).not.toBeInTheDocument()

    await user.click(await screen.findByRole('button', { name: /manager flash/i }))
    expect(await screen.findByLabelText('Redacted report extract')).toBeInTheDocument()
    expect(screen.queryByRole('form', { name: /report sign-off form/i })).not.toBeInTheDocument()
  })
})
