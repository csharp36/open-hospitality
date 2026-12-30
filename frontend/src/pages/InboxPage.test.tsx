import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../auth/authContext'
import { createAppRouter } from '../router'
import { AUTHED_CONTEXT, HISJ_PROPERTY, SSSJ_PROPERTY } from '../test/fixtures'
import type { InboxItem, InboxPreviewResponse } from '../api/types'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMe: vi.fn(),
  getProperties: vi.fn(),
  getInboxItems: vi.fn(),
  getInboxItem: vi.fn(),
  getInboxPreview: vi.fn(),
  reprocessInboxItem: vi.fn(),
  downloadInboxItem: vi.fn(),
}))

vi.mock('../api/checklist', () => ({
  getChecklist: vi.fn(),
  dismissItem: vi.fn(),
  restoreItem: vi.fn(),
}))

import {
  ApiError,
  downloadInboxItem,
  getInboxItem,
  getInboxItems,
  getInboxPreview,
  getMe,
  getProperties,
  reprocessInboxItem,
} from '../api/client'
import { getChecklist } from '../api/checklist'

function makeInboxItem(overrides: Partial<InboxItem> = {}): InboxItem {
  return {
    item_id: 101,
    property_id: 'HISJ',
    email_event_id: 501,
    channel: 'email',
    filename: 'trial_balance_20261223.xml',
    detected_format: 'xml',
    declared_content_type: 'application/xml',
    byte_size: 28412,
    sha256: 'a1b2c3d4e5f678901234567890abcdef1234567890abcdef1234567890abcdef',
    sender: 'opera@holidayinn.example',
    subject: 'Night Audit 2026-12-23',
    status: 'processed',
    pms_source: 'OPERA',
    report_type: 'trial_balance',
    business_date: '2026-12-23',
    date_source: 'report_body',
    batch_id: 88,
    error_message: null,
    received_at: '2026-12-24T07:00:00Z',
    reprocessed_at: null,
    expires_at: '2027-03-24T07:00:00Z',
    ...overrides,
  }
}

function makePreview(overrides: Partial<InboxPreviewResponse> = {}): InboxPreviewResponse {
  return {
    item_id: 101,
    detected_format: 'xml',
    renderable: true,
    truncated: false,
    byte_size: 28412,
    magic_hex: '3c3f786d6c2076657273696f6e3d22312e',
    summary: {
      root_tag: 'TRIAL_BALANCE',
      resort_code: 'SJCES',
      detected_pms: 'OPERA',
      detected_report_type: 'trial_balance',
      detected_date: '2026-12-23',
      page_count: null,
      sheet_names: null,
      row_count: 17,
    },
    text_preview: '<TRIAL_BALANCE><TRX_CODE>1000</TRX_CODE></TRIAL_BALANCE>',
    table_preview: null,
    refusal_reason: null,
    ...overrides,
  }
}

function renderInboxRoute(initialPath = '/inbox') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [initialPath] }))
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const utils = render(
    <QueryClientProvider client={qc}>
      <AuthContext.Provider value={AUTHED_CONTEXT}>
        <RouterProvider router={router} />
      </AuthContext.Provider>
    </QueryClientProvider>,
  )
  return { router, qc, ...utils }
}

beforeEach(() => {
  localStorage.clear()
  vi.mocked(getProperties).mockResolvedValue([HISJ_PROPERTY, SSSJ_PROPERTY])
  vi.mocked(getChecklist).mockResolvedValue({
    items: [],
    open_count: 0,
    error_count: 0,
    all_clear: true,
  })
  vi.mocked(getMe).mockResolvedValue({
    subject: 'admin-sub',
    username: 'hotel.owner',
    roles: ['org_admin'],
  })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('InboxPage — role guard', () => {
  it('shows a polite restricted notice for non-admin roles and does not fetch inbox', async () => {
    vi.mocked(getMe).mockResolvedValue({
      subject: 'gm-sub',
      username: 'property.gm',
      roles: ['property_gm'],
    })

    renderInboxRoute()

    expect(await screen.findByText('Access restricted')).toBeInTheDocument()
    expect(screen.getByText(/limited to organization administrators/i)).toBeInTheDocument()
    expect(getInboxItems).not.toHaveBeenCalled()
    expect(screen.queryByRole('link', { name: /^Inbox/ })).not.toBeInTheDocument()
  })
})

describe('InboxPage — split-pane list, auto-selection & sidebar badge', () => {
  it('auto-selects the first item, renders batch deep links, and displays sidebar attention badge', async () => {
    const processedXml = makeInboxItem()
    const failedFile = makeInboxItem({
      item_id: 102,
      property_id: 'SSSJ',
      channel: 'upload',
      filename: 'unknown_blob.bin',
      detected_format: 'unknown',
      status: 'unsupported',
      pms_source: null,
      report_type: null,
      business_date: null,
      date_source: null,
      batch_id: null,
      sender: null,
      subject: null,
      error_message: 'Unrecognized binary format',
    })

    vi.mocked(getInboxItems).mockResolvedValue({
      items: [processedXml, failedFile],
      total: 2,
      counts: { all: 2, needs_attention: 1, processed: 1, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockImplementation(async (id) => ({
      item: id === 101 ? processedXml : failedFile,
      batch:
        id === 101
          ? { batch_id: 88, status: 'completed', staged: 17, mapped: 15, unmapped: 2 }
          : null,
    }))
    vi.mocked(getInboxPreview).mockImplementation(async (id) =>
      id === 101
        ? makePreview()
        : makePreview({
            item_id: 102,
            detected_format: 'unknown',
            renderable: false,
            magic_hex: '89504e470d0a1a0a',
            summary: {
              root_tag: null,
              resort_code: null,
              detected_pms: null,
              detected_report_type: null,
              detected_date: null,
              page_count: null,
              sheet_names: null,
              row_count: null,
            },
            text_preview: null,
            refusal_reason: 'Preview disabled for unrecognized binary format',
          }),
    )

    renderInboxRoute()

    // Sidebar badge reflects needs_attention = 1
    expect(await screen.findByTestId('inbox-badge')).toHaveTextContent('1')
    expect(screen.getByRole('link', { name: 'Inbox: 1 item need attention' })).toBeInTheDocument()

    // First item is auto-selected into the right detail pane
    const details = await screen.findByRole('region', { name: 'Item details' })
    expect(
      await within(details).findByRole('heading', { name: 'trial_balance_20261223.xml' }),
    ).toBeInTheDocument()
    expect(within(details).getByText('From report')).toBeInTheDocument()
    expect(await within(details).findByText(/#88/)).toBeInTheDocument()
    expect(within(details).getByRole('link', { name: 'Review unmapped codes' })).toHaveAttribute(
      'href',
      '/coverage',
    )
    expect(within(details).getByRole('link', { name: 'Open Night Audit' })).toHaveAttribute(
      'href',
      '/night-audit',
    )

    // Clicking the second item switches detail + renders refusal card
    const listRegion = screen.getByRole('region', { name: 'Inbox items' })
    fireEvent.click(within(listRegion).getByText('unknown_blob.bin'))

    await waitFor(() =>
      expect(within(details).getByRole('heading', { name: 'unknown_blob.bin' })).toBeInTheDocument(),
    )
    expect(within(details).getByText('Unrecognized binary format')).toBeInTheDocument()
    expect(
      await within(details).findByText('Preview disabled for unrecognized binary format'),
    ).toBeInTheDocument()
    expect(within(details).getByText('89504e470d0a1a0a')).toBeInTheDocument()
  })
})

describe('InboxPage — filters', () => {
  it('passes status, property, format, and channel filters to getInboxItems', async () => {
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [makeInboxItem()],
      total: 1,
      counts: { all: 4, needs_attention: 2, processed: 1, duplicate: 1 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item: makeInboxItem(), batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(makePreview())

    renderInboxRoute()
    await screen.findByRole('region', { name: 'Inbox items' })

    fireEvent.click(screen.getByRole('tab', { name: /Needs attention/i }))
    await waitFor(() =>
      expect(getInboxItems).toHaveBeenCalledWith(
        expect.objectContaining({ status: 'needs_attention' }),
      ),
    )

    fireEvent.change(screen.getByLabelText('Filter by property'), { target: { value: 'HISJ' } })
    await waitFor(() =>
      expect(getInboxItems).toHaveBeenCalledWith(
        expect.objectContaining({ status: 'needs_attention', property_id: 'HISJ' }),
      ),
    )

    fireEvent.change(screen.getByLabelText('Filter by format'), { target: { value: 'xml' } })
    await waitFor(() =>
      expect(getInboxItems).toHaveBeenCalledWith(
        expect.objectContaining({
          status: 'needs_attention',
          property_id: 'HISJ',
          format: 'xml',
        }),
      ),
    )

    fireEvent.change(screen.getByLabelText('Filter by channel'), { target: { value: 'email' } })
    await waitFor(() =>
      expect(getInboxItems).toHaveBeenCalledWith(
        expect.objectContaining({
          status: 'needs_attention',
          property_id: 'HISJ',
          format: 'xml',
          channel: 'email',
        }),
      ),
    )
  })

  it('passes search query and business date range to getInboxItems and clears them cleanly', async () => {
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [makeInboxItem()],
      total: 1,
      counts: { all: 1, needs_attention: 0, processed: 1, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item: makeInboxItem(), batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(makePreview())

    renderInboxRoute()
    await screen.findByRole('region', { name: 'Inbox items' })
    expect(screen.queryByRole('button', { name: 'Clear filters' })).toBeNull()

    fireEvent.change(screen.getByLabelText('Search inbox'), {
      target: { value: 'trial_balance' },
    })
    await waitFor(() =>
      expect(getInboxItems).toHaveBeenCalledWith(
        expect.objectContaining({ q: 'trial_balance' }),
      ),
    )

    fireEvent.change(screen.getByLabelText('Business date from'), {
      target: { value: '2026-12-01' },
    })
    fireEvent.change(screen.getByLabelText('Business date to'), {
      target: { value: '2026-12-31' },
    })
    await waitFor(() =>
      expect(getInboxItems).toHaveBeenCalledWith(
        expect.objectContaining({
          q: 'trial_balance',
          date_from: '2026-12-01',
          date_to: '2026-12-31',
        }),
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    await waitFor(() =>
      expect(getInboxItems).toHaveBeenLastCalledWith(
        expect.objectContaining({
          q: undefined,
          date_from: undefined,
          date_to: undefined,
        }),
      ),
    )
    expect(screen.queryByRole('button', { name: 'Clear filters' })).toBeNull()
  })
})

describe('InboxPage — safe preview formats & XSS protection', () => {
  it('renders XML safely as plain text with zero script/iframe/embed injection', async () => {
    const xssPayload =
      '<TRIAL_BALANCE><DESCRIPTION><script>window.__xss=1</script><img src=x onerror=alert(1)></DESCRIPTION></TRIAL_BALANCE>'
    const item = makeInboxItem()
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [item],
      total: 1,
      counts: { all: 1, needs_attention: 0, processed: 1, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item, batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(makePreview({ text_preview: xssPayload }))

    const { container } = renderInboxRoute()

    const pre = await screen.findByTestId('safe-text-preview')
    expect(pre).toHaveTextContent('<script>window.__xss=1</script>')
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('iframe')).toBeNull()
    expect(container.querySelector('embed')).toBeNull()
    expect(screen.getByText('<TRIAL_BALANCE>')).toBeInTheDocument()
    expect(screen.getByText('Resort: SJCES')).toBeInTheDocument()
  })

  it('renders PDF text preview with page count and truncation warning', async () => {
    const pdfItem = makeInboxItem({
      item_id: 201,
      filename: 'manager_flash.pdf',
      detected_format: 'pdf',
      declared_content_type: 'application/pdf',
    })
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [pdfItem],
      total: 1,
      counts: { all: 1, needs_attention: 0, processed: 1, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item: pdfItem, batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(
      makePreview({
        item_id: 201,
        detected_format: 'pdf',
        truncated: true,
        summary: {
          root_tag: null,
          resort_code: null,
          detected_pms: 'OPERA',
          detected_report_type: 'manager_flash',
          detected_date: '2026-12-23',
          page_count: 4,
          sheet_names: null,
          row_count: null,
        },
        text_preview: 'MANAGER FLASH SUMMARY\nRooms Occupied: 84',
      }),
    )

    renderInboxRoute()

    expect(await screen.findByText('4 pages')).toBeInTheDocument()
    expect(screen.getByText(/Preview truncated to 200 KB/i)).toBeInTheDocument()
    expect(screen.getByTestId('safe-text-preview')).toHaveTextContent('Rooms Occupied: 84')
  })

  it('renders XLSX table_preview as a structured table', async () => {
    const xlsxItem = makeInboxItem({
      item_id: 202,
      filename: 'hotelkey_settlement.xlsx',
      detected_format: 'xlsx',
      declared_content_type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      pms_source: 'HOTELKEY',
    })
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [xlsxItem],
      total: 1,
      counts: { all: 1, needs_attention: 0, processed: 1, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item: xlsxItem, batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(
      makePreview({
        item_id: 202,
        detected_format: 'xlsx',
        summary: {
          root_tag: null,
          resort_code: null,
          detected_pms: 'HOTELKEY',
          detected_report_type: 'settlement',
          detected_date: '2026-12-23',
          page_count: null,
          sheet_names: ['Settlement'],
          row_count: 2,
        },
        text_preview: null,
        table_preview: {
          sheet_name: 'Settlement',
          rows: [
            ['Payment Type', 'Amount'],
            ['Visa', '1240.50'],
          ],
        },
      }),
    )

    renderInboxRoute()

    const previewRegion = await screen.findByRole('region', { name: 'Safe preview' })
    expect(await within(previewRegion).findByText('Payment Type')).toBeInTheDocument()
    expect(within(previewRegion).getByText('Visa')).toBeInTheDocument()
    expect(within(previewRegion).getByText('1240.50')).toBeInTheDocument()
  })
})

describe('InboxPage — reprocess, date override & processed guard', () => {
  it('reprocesses a failed/wrong_property item with date override and property reassignment', async () => {
    const wrongPropItem = makeInboxItem({
      item_id: 301,
      property_id: 'SSSJ',
      filename: 'manager_report.xml',
      status: 'wrong_property',
      business_date: '2026-12-22',
      date_source: 'email_date_inferred',
      batch_id: null,
      error_message: 'Resort code SJCES belongs to HISJ, not SSSJ',
    })
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [wrongPropItem],
      total: 1,
      counts: { all: 1, needs_attention: 1, processed: 0, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item: wrongPropItem, batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(makePreview({ item_id: 301 }))
    vi.mocked(reprocessInboxItem).mockResolvedValue({
      item: {
        ...wrongPropItem,
        property_id: 'HISJ',
        business_date: '2026-12-23',
        date_source: 'manual_override',
        status: 'processed',
        error_message: null,
      },
    })

    renderInboxRoute()

    const details = await screen.findByRole('region', { name: 'Item details' })
    expect(await within(details).findByText('Inferred (-1d)')).toBeInTheDocument()

    fireEvent.change(within(details).getByLabelText('Reassign property'), {
      target: { value: 'HISJ' },
    })
    fireEvent.change(within(details).getByLabelText('Business date override'), {
      target: { value: '2026-12-23' },
    })
    fireEvent.click(within(details).getByRole('button', { name: 'Reprocess with date' }))

    await waitFor(() =>
      expect(reprocessInboxItem).toHaveBeenCalledWith(301, {
        business_date: '2026-12-23',
        property_id: 'HISJ',
      }),
    )
    expect(await within(details).findByText(/Reprocessed cleanly/i)).toBeInTheDocument()
  })

  it('disables date-changed reprocess on already-processed items and surfaces server 409 errors', async () => {
    const processedItem = makeInboxItem({
      item_id: 302,
      status: 'processed',
      business_date: '2026-12-23',
    })
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [processedItem],
      total: 1,
      counts: { all: 1, needs_attention: 0, processed: 1, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item: processedItem, batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(makePreview({ item_id: 302 }))
    vi.mocked(reprocessInboxItem).mockRejectedValue(
      new ApiError(409, 'Already processed items cannot be reprocessed onto a different date'),
    )

    renderInboxRoute()

    const details = await screen.findByRole('region', { name: 'Item details' })
    const dateInput = await within(details).findByLabelText('Business date override')
    const reprocessDateBtn = within(details).getByRole('button', { name: 'Reprocess with date' })

    // Changing date on a processed item disables the button with an explanation
    fireEvent.change(dateInput, { target: { value: '2026-12-24' } })
    expect(reprocessDateBtn).toBeDisabled()
    expect(
      within(details).getByText(/Already processed items cannot be reprocessed onto a different business date/i),
    ).toBeInTheDocument()

    // Clicking plain Reprocess surfaces any 409 clearly
    fireEvent.click(within(details).getByRole('button', { name: 'Reprocess' }))
    expect(
      await within(details).findByText(/Already processed items cannot be reprocessed onto a different date/i),
    ).toBeInTheDocument()
  })

  it('downloads the archived file when Download is clicked', async () => {
    const strItem = makeInboxItem({
      item_id: 404,
      filename: 'weekly_star_report.xlsx',
      detected_format: 'xlsx',
      status: 'unsupported',
    })
    vi.mocked(getInboxItems).mockResolvedValue({
      items: [strItem],
      total: 1,
      counts: { all: 1, needs_attention: 1, processed: 0, duplicate: 0 },
    })
    vi.mocked(getInboxItem).mockResolvedValue({ item: strItem, batch: null })
    vi.mocked(getInboxPreview).mockResolvedValue(
      makePreview({ item_id: 404, detected_format: 'xlsx' }),
    )
    vi.mocked(downloadInboxItem).mockResolvedValue(undefined)

    renderInboxRoute()

    const details = await screen.findByRole('region', { name: 'Item details' })
    const dlBtn = await within(details).findByRole('button', { name: 'Download' })
    fireEvent.click(dlBtn)

    await waitFor(() => {
      expect(downloadInboxItem).toHaveBeenCalledWith(404, 'weekly_star_report.xlsx')
    })
  })
})
