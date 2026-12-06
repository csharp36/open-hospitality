import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getMappings: vi.fn(),
  getMe: vi.fn(),
  putMappingOverride: vi.fn(),
  deleteMappingOverride: vi.fn(),
  reapplyMapping: vi.fn(),
}))

import {
  deleteMappingOverride,
  getMappings,
  getMe,
  putMappingOverride,
  reapplyMapping,
} from '../api/client'
import type { MappingEditorResponse } from '../api/types'
import MappingEditorSection from './MappingEditorSection'

function makePayload(overrides?: Partial<MappingEditorResponse>): MappingEditorResponse {
  return {
    pms_source: 'CHOICEADVANTAGE',
    usali_edition: 12,
    can_reapply: true,
    schedules: [
      { schedule_id: 1, name: 'Rooms' },
      { schedule_id: 4, name: 'Miscellaneous Income' },
    ],
    gl_accounts: [
      { account_code: '4000', name: 'Room Revenue', account_type: 'income' },
      { account_code: '4200', name: 'Miscellaneous Income', account_type: 'income' },
    ],
    entries: [
      {
        exception_count: 0,
        staged_count: 5,
        mapping: {
          pms_source: 'CHOICEADVANTAGE',
          pms_trx_code: 'RM',
          usali_edition: 12,
          usali_schedule_id: 1,
          usali_major_category: 'Operated Departments',
          usali_sub_category: 'Rooms',
          usali_line_item: 'Room Revenue',
          gl_account_code: '4000',
          confidence: 'LOW',
          review_status: 'needs-review',
          notes: 'Room Charge',
          origin: 'base',
          base: {
            usali_schedule_id: 1,
            usali_major_category: 'Operated Departments',
            usali_sub_category: 'Rooms',
            usali_line_item: 'Room Revenue',
            gl_account_code: '4000',
            confidence: 'LOW',
            review_status: 'needs-review',
            notes: 'Room Charge',
          },
          updated_at: null,
          updated_by: null,
        },
      },
      {
        exception_count: 0,
        staged_count: 2,
        mapping: {
          pms_source: 'CHOICEADVANTAGE',
          pms_trx_code: 'PET',
          usali_edition: 12,
          usali_schedule_id: 1,
          usali_major_category: 'Operated Departments',
          usali_sub_category: 'Rooms',
          usali_line_item: 'Pet Surcharge',
          gl_account_code: '4000',
          confidence: 'HIGH',
          review_status: 'reviewed',
          notes: 'Rooms surcharge per owner',
          origin: 'override',
          base: {
            usali_schedule_id: 4,
            usali_major_category: 'Miscellaneous Income',
            usali_sub_category: 'Miscellaneous',
            usali_line_item: 'Pet Fee',
            gl_account_code: '4200',
            confidence: 'LOW',
            review_status: 'needs-review',
            notes: null,
          },
          updated_at: '2026-12-06T12:00:00Z',
          updated_by: 'admin-1',
        },
      },
    ],
    unmapped: [
      {
        pms_trx_code: 'RESORT',
        sample_description: 'Resort Amenity Fee',
        exception_count: 3,
        staged_count: 3,
        staged_dates: ['2026-07-07'],
        total_raw_amount: '75.0000',
      },
    ],
    ...overrides,
  }
}

function renderSection(source = 'CHOICEADVANTAGE', edition = 12) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MappingEditorSection source={source} edition={edition} />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(getMe).mockResolvedValue({ subject: 'admin-1', username: 'a', roles: ['org_admin'] })
  vi.mocked(getMappings).mockResolvedValue(makePayload())
  vi.mocked(putMappingOverride).mockResolvedValue(makePayload().entries[0]!.mapping)
  vi.mocked(deleteMappingOverride).mockResolvedValue({ reverted_to: makePayload().entries[0]!.mapping })
  vi.mocked(reapplyMapping).mockResolvedValue({
    pms_source: 'CHOICEADVANTAGE',
    pms_trx_code: 'PET',
    usali_edition: 12,
    reapplied_dates: ['2026-07-07'],
    skipped_closed_dates: ['2026-06-15'],
    facts_written: 1,
    exceptions_resolved: 0,
    gl_reposted: 1,
  })
})

describe('MappingEditorSection', () => {
  it('renders unmapped worklist, origin badges, and supports filtering', async () => {
    renderSection()

    expect(await screen.findByText('RESORT')).toBeInTheDocument()
    const table = screen.getByRole('table', { name: 'CHOICEADVANTAGE mapping dictionary' })
    expect(within(table).getByText('Base')).toBeInTheDocument()
    expect(within(table).getByText('Override')).toBeInTheDocument()

    // Filter to Customized: only PET remains, unmapped table hidden.
    fireEvent.click(screen.getByRole('button', { name: /customized \(1\)/i }))
    expect(screen.queryByText('RESORT')).toBeNull()
    expect(within(table).getByText('PET')).toBeInTheDocument()
    expect(within(table).queryByText('RM')).toBeNull()

    // Filter to Unmapped: only RESORT table shown.
    fireEvent.click(screen.getByRole('button', { name: /unmapped \(1\)/i }))
    expect(screen.getByText('RESORT')).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'CHOICEADVANTAGE mapping dictionary' })).toBeNull()
  })

  it('1-click Confirm marks a needs-review base row as reviewed via PUT override', async () => {
    renderSection()
    const confirmBtn = await screen.findByRole('button', { name: /^confirm$/i })
    fireEvent.click(confirmBtn)
    await waitFor(() => {
      expect(putMappingOverride).toHaveBeenCalledWith(
        'CHOICEADVANTAGE',
        12,
        'RM',
        expect.objectContaining({
          usali_line_item: 'Room Revenue',
          gl_account_code: '4000',
          review_status: 'reviewed',
        }),
      )
    })
  })

  it('maps an unmapped exception code and resets an existing override via the drawer', async () => {
    renderSection()
    fireEvent.click(await screen.findByRole('button', { name: /^map$/i }))

    const dialog = await screen.findByRole('dialog', { name: 'Edit mapping RESORT' })
    fireEvent.change(within(dialog).getByLabelText(/sub-category/i), {
      target: { value: 'Miscellaneous' },
    })
    fireEvent.change(within(dialog).getByLabelText(/gl account/i), {
      target: { value: '4200' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: /save override/i }))

    await waitFor(() => {
      expect(putMappingOverride).toHaveBeenCalledWith(
        'CHOICEADVANTAGE',
        12,
        'RESORT',
        expect.objectContaining({
          usali_sub_category: 'Miscellaneous',
          usali_line_item: 'Resort Amenity Fee',
          gl_account_code: '4200',
          review_status: 'reviewed',
        }),
      )
    })

    // Open PET override drawer: shows global base default + Reset to default button.
    const petRow = screen.getByText('PET').closest('tr')!
    fireEvent.click(within(petRow).getByRole('button', { name: /^edit$/i }))
    const petDialog = await screen.findByRole('dialog', { name: 'Edit mapping PET' })
    expect(within(petDialog).getByText(/global base default/i)).toBeInTheDocument()
    expect(within(petDialog).getByText(/pet fee/i)).toBeInTheDocument()

    fireEvent.click(within(petDialog).getByRole('button', { name: /reset to default/i }))
    await waitFor(() => {
      expect(deleteMappingOverride).toHaveBeenCalledWith('CHOICEADVANTAGE', 12, 'PET')
    })
  })

  it('re-applies to open periods and reports updated open dates and skipped closed dates', async () => {
    renderSection()
    const petRow = (await screen.findByText('PET')).closest('tr')!
    fireEvent.click(within(petRow).getByRole('button', { name: /re-apply/i }))

    const status = await screen.findByRole('status')
    expect(reapplyMapping).toHaveBeenCalledWith('CHOICEADVANTAGE', 12, 'PET')
    expect(status).toHaveTextContent(/1 open date updated/i)
    expect(status).toHaveTextContent(/1 GL entry reposted/i)
    expect(status).toHaveTextContent(/2026-06-15/)
  })

  it('renders read-only without edit/confirm/map/reapply actions for non-org_admin roles', async () => {
    vi.mocked(getMe).mockResolvedValue({ subject: 'acct-1', username: 'u', roles: ['accountant'] })
    renderSection()

    expect(await screen.findByText('PET')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^edit$/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /^confirm$/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /^map$/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /re-apply/i })).toBeNull()
  })
})
