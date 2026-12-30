import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthContext } from '../auth/authContext'
import { AUTHED_CONTEXT } from '../test/fixtures'
import { createAppRouter } from '../router'

vi.mock('../api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  getPropertyConfig: vi.fn(),
  setInventory: vi.fn(),
  addOoo: vi.fn(),
  removeOoo: vi.fn(),
  setCrmRef: vi.fn(),
  setFiscalCalendar: vi.fn(),
  getFiscalPeriods: vi.fn(),
  getProperties: vi.fn(),
  createProperty: vi.fn(),
  updateProperty: vi.fn(),
  getMe: vi.fn(),
  // The page mounts IntakeSection, which reads both of these on render. Its
  // own behavior is covered in IntakeSection.test.tsx; here they only need to
  // resolve so the rest of the page is exercised against a quiet section.
  getIntakeAddress: vi.fn(),
  getIntakeEvents: vi.fn(),
  getPropertyPmsConnection: vi.fn(),
  savePropertyPmsConnection: vi.fn(),
  getCloudbedsAuthorizeUrl: vi.fn(),
  getPmsAuthorizeUrl: vi.fn(),
  deletePropertyPmsConnection: vi.fn(),
  syncPropertyPms: vi.fn(),
}))
import {
  ApiError, createProperty, deletePropertyPmsConnection, getCloudbedsAuthorizeUrl,
  getFiscalPeriods, getIntakeAddress, getIntakeEvents, getMe, getPmsAuthorizeUrl, getProperties,
  getPropertyConfig, getPropertyPmsConnection, savePropertyPmsConnection, setCrmRef,
  syncPropertyPms, updateProperty,
} from '../api/client'

function renderPage(entry = '/property-config') {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [entry] }))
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
  vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'u', roles: ['org_admin'] })
  vi.mocked(getProperties).mockResolvedValue([
    { property_id: 'HISJ', pms_source: 'OPERA', first_date: '2026-07-07', last_date: '2026-07-07', name: null },
  ])
  vi.mocked(getPropertyConfig).mockResolvedValue({
    property_id: 'HISJ', inventory: [], out_of_order: [], fiscal_calendar: null, crm_ref: null,
  })
  vi.mocked(setCrmRef).mockResolvedValue({ crm_ref: null })
  vi.mocked(getFiscalPeriods).mockResolvedValue({ periods: [] })
  vi.mocked(getIntakeAddress).mockResolvedValue({
    address: null, local_part: null, created_at: null, sender_domains: null,
  })
  vi.mocked(getIntakeEvents).mockResolvedValue({ events: [] })
  vi.mocked(getPropertyPmsConnection).mockResolvedValue({ connection: null })
})

describe('PropertyConfigPage', () => {
  it('shows the week-start field only when 4-4-5 is chosen', async () => {
    renderPage()
    // default calendar_month -> no week-start select
    await screen.findByLabelText(/4-4-5/i)
    expect(screen.queryByLabelText(/week start/i)).toBeNull()
    fireEvent.click(screen.getByLabelText(/4-4-5/i))
    expect(screen.getByLabelText(/week start/i)).toBeInTheDocument()
  })

  it('offers all seven OOO reason codes including the DNR reasons', async () => {
    renderPage()
    const select = await screen.findByLabelText(/reason/i)
    const options = select.querySelectorAll('option')
    expect(options).toHaveLength(7)
    const values = Array.from(options).map((o) => (o as HTMLOptionElement).value)
    expect(values).toContain('do_not_rent')
    expect(values).toContain('owner_occupied')
  })

  it('shows the count in force today, not a future-dated row, as "current"', async () => {
    // Newest row is dated far in the future (a planned renovation); the count
    // in force today is the older 140-room row. inventory arrives newest-first.
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      inventory: [
        { inventory_id: 2, effective_date: '2999-01-01', total_rooms: 99 },
        { inventory_id: 1, effective_date: '2020-01-01', total_rooms: 140 },
      ],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    renderPage()
    // "Current count" reflects the in-force 140, never the future 99.
    const current = await screen.findByText(/current count/i)
    expect(current).toHaveTextContent('140')
    expect(current).not.toHaveTextContent('99')
  })

  it('labels a future-only inventory as not yet in force', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      inventory: [{ inventory_id: 1, effective_date: '2999-01-01', total_rooms: 99 }],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    renderPage()
    await screen.findByText(/no count in force yet/i)
    expect(screen.queryByText(/current count/i)).toBeNull()
  })

  it('mounts the night-audit email section', async () => {
    // The wiring only — what the section then does is IntakeSection.test.tsx's.
    renderPage()
    expect(await screen.findByRole('region', { name: 'night-audit email' }))
      .toBeInTheDocument()
  })

  it('saves and clears the demand feed property reference', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ', inventory: [], out_of_order: [], fiscal_calendar: null,
      crm_ref: 'DELPHI-OLD',
    })
    vi.mocked(setCrmRef).mockResolvedValue({ crm_ref: 'DELPHI-HISJ' })
    renderPage()
    const input = await screen.findByLabelText(/crm property reference/i)
    expect(input).toHaveValue('DELPHI-OLD')
    fireEvent.change(input, { target: { value: '  DELPHI-HISJ  ' } })
    fireEvent.click(screen.getByRole('button', { name: /save reference/i }))
    await waitFor(() => {
      expect(setCrmRef).toHaveBeenCalledWith('HISJ', 'DELPHI-HISJ')
    })

    fireEvent.click(screen.getByRole('button', { name: /^clear$/i }))
    await waitFor(() => {
      expect(setCrmRef).toHaveBeenCalledWith('HISJ', null)
    })
  })

  it('lets org_admin add a property via the modal and shows the success banner', async () => {
    vi.mocked(createProperty).mockResolvedValue({
      property_id: 'HIOAK',
      name: 'Holiday Inn Oakland',
      pms_source: 'OPERA',
      wage_jurisdiction: 'US-CA',
      total_rooms: 145,
      calendar_type: '4-4-5',
      fiscal_year_start_month: 2,
    })

    renderPage()

    const addBtn = await screen.findByRole('button', { name: /\+ add property/i })
    fireEvent.click(addBtn)

    const dialog = screen.getByRole('dialog', { name: /add property/i })
    expect(dialog).toBeInTheDocument()

    // Fiscal year start month stays hidden until a calendar type is chosen
    expect(within(dialog).queryByLabelText(/fiscal year start month/i)).toBeNull()

    fireEvent.change(within(dialog).getByLabelText(/property code/i), { target: { value: 'hioak' } })
    fireEvent.change(within(dialog).getByLabelText(/hotel name/i), {
      target: { value: 'Holiday Inn Oakland' },
    })
    fireEvent.change(within(dialog).getByLabelText(/pms source/i), { target: { value: 'OPERA' } })
    fireEvent.change(within(dialog).getByLabelText(/wage jurisdiction/i), {
      target: { value: 'US-CA' },
    })
    fireEvent.change(within(dialog).getByLabelText(/sellable rooms/i), {
      target: { value: '145' },
    })
    fireEvent.change(within(dialog).getByLabelText(/fiscal calendar/i), {
      target: { value: '4-4-5' },
    })
    fireEvent.change(within(dialog).getByLabelText(/fiscal year start month/i), {
      target: { value: '2' },
    })

    fireEvent.click(within(dialog).getByRole('button', { name: /create property/i }))

    await waitFor(() => {
      expect(createProperty).toHaveBeenCalledWith({
        property_id: 'HIOAK',
        name: 'Holiday Inn Oakland',
        pms_source: 'OPERA',
        wage_jurisdiction: 'US-CA',
        total_rooms: 145,
        calendar_type: '4-4-5',
        fiscal_year_start_month: 2,
      })
    })

    // Modal closes and green success banner appears
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: /add property/i })).toBeNull()
    })
    expect(screen.getByRole('status')).toHaveTextContent(
      'Added Holiday Inn Oakland (HIOAK). You can now mint its night-audit email intake address below.',
    )
  })

  it('hides "+ Add Property" for non-org_admin roles like property_gm', async () => {
    vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'gm', roles: ['property_gm'] })

    renderPage()

    // Wait for page content and me query to settle
    await screen.findByLabelText(/4-4-5/i)
    await waitFor(() => {
      expect(getMe).toHaveBeenCalled()
    })
    expect(screen.queryByRole('button', { name: /\+ add property/i })).toBeNull()
  })

  it('keeps the modal open and displays server errors such as 409 duplicate property', async () => {
    vi.mocked(createProperty).mockRejectedValue(
      new ApiError(409, 'Property HISJ already exists in this organization'),
    )

    renderPage()

    fireEvent.click(await screen.findByRole('button', { name: /\+ add property/i }))
    const dialog = screen.getByRole('dialog', { name: /add property/i })

    fireEvent.change(within(dialog).getByLabelText(/property code/i), { target: { value: 'HISJ' } })
    fireEvent.change(within(dialog).getByLabelText(/hotel name/i), {
      target: { value: 'Holiday Inn San Jose' },
    })
    fireEvent.click(within(dialog).getByRole('button', { name: /create property/i }))

    const alert = await within(dialog).findByRole('alert')
    expect(alert).toHaveTextContent(/Property HISJ already exists in this organization/i)
    // Modal remains open on error
    expect(screen.getByRole('dialog', { name: /add property/i })).toBeInTheDocument()
  })

  it('works with 0 existing properties and closes the modal via Cancel and Escape', async () => {
    vi.mocked(getProperties).mockResolvedValue([])

    renderPage()

    expect(await screen.findByText(/no property selected yet/i)).toBeInTheDocument()
    const addBtn = await screen.findByRole('button', { name: /\+ add property/i })

    // Open and close via Cancel
    fireEvent.click(addBtn)
    const dialog = screen.getByRole('dialog', { name: /add property/i })
    fireEvent.click(within(dialog).getByRole('button', { name: /^cancel$/i }))
    expect(screen.queryByRole('dialog', { name: /add property/i })).toBeNull()

    // Open and close via Escape
    fireEvent.click(addBtn)
    expect(screen.getByRole('dialog', { name: /add property/i })).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: /add property/i })).toBeNull()
  })

  it('selects a newly registered zero-fact property and mounts night-audit email intake', async () => {
    vi.mocked(getProperties).mockResolvedValue([
      {
        property_id: 'NEWHTL',
        pms_source: 'OPERA',
        first_date: null,
        last_date: null,
        name: 'New Pilot Hotel',
      },
    ])
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'NEWHTL',
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })

    renderPage()

    expect(await screen.findByRole('region', { name: 'night-audit email' })).toBeInTheDocument()
    expect(screen.queryByText(/no property selected yet/i)).toBeNull()
  })

  it('renders PMS source and report detection aliases from property config', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      name: 'SureStay Plus by Best Western San Jose Central City',
      pms_source: 'AUTOCLERK',
      detection_aliases: ['SureStay Plus by Best Western San Jose Central City', '52088'],
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /pms and report detection/i })
    expect(within(section).getByLabelText(/pms source/i)).toHaveValue('AUTOCLERK')
    const aliasList = within(section).getByRole('list', { name: /configured detection aliases/i })
    expect(
      within(aliasList).getByText('SureStay Plus by Best Western San Jose Central City'),
    ).toBeInTheDocument()
    expect(within(aliasList).getByText('52088')).toBeInTheDocument()
    expect(within(section).queryByRole('status')).toBeNull()
  })

  it('lets org_admin switch PMS source, add a detection alias, and save with feedback', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      name: 'SureStay Plus by Best Western San Jose Central City',
      pms_source: 'AUTOCLERK',
      detection_aliases: ['SureStay Plus by Best Western San Jose Central City'],
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    vi.mocked(updateProperty).mockResolvedValue({
      property_id: 'HISJ',
      name: 'SureStay Plus by Best Western San Jose Central City',
      pms_source: 'HOTELKEY',
      detection_aliases: ['SureStay Plus by Best Western San Jose Central City', '52088'],
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /pms and report detection/i })
    fireEvent.change(within(section).getByLabelText(/pms source/i), {
      target: { value: 'HOTELKEY' },
    })
    fireEvent.change(within(section).getByLabelText(/report detection aliases/i), {
      target: { value: '52088' },
    })
    fireEvent.click(within(section).getByRole('button', { name: /^add$/i }))
    const aliasList = within(section).getByRole('list', { name: /configured detection aliases/i })
    expect(within(aliasList).getByText('52088')).toBeInTheDocument()

    fireEvent.click(within(section).getByRole('button', { name: /save pms & aliases/i }))

    await waitFor(() => {
      expect(updateProperty).toHaveBeenCalledWith('HISJ', {
        pms_source: 'HOTELKEY',
        detection_aliases: ['SureStay Plus by Best Western San Jose Central City', '52088'],
      })
    })
    expect(await within(section).findByRole('status')).toHaveTextContent(
      /saved pms & detection aliases/i,
    )
  })

  it('displays 409 server error cleanly if updateProperty rejects', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      name: 'Holiday Inn San Jose',
      pms_source: 'AUTOCLERK',
      detection_aliases: ['Holiday Inn San Jose'],
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    vi.mocked(updateProperty).mockRejectedValue(
      new ApiError(409, 'Cannot switch PMS source: promoted facts already exist under AUTOCLERK'),
    )

    renderPage()

    const section = await screen.findByRole('region', { name: /pms and report detection/i })
    fireEvent.change(within(section).getByLabelText(/pms source/i), {
      target: { value: 'HOTELKEY' },
    })
    fireEvent.click(within(section).getByRole('button', { name: /save pms & aliases/i }))

    const alert = await within(section).findByRole('alert')
    expect(alert).toHaveTextContent(
      /Cannot switch PMS source: promoted facts already exist under AUTOCLERK/i,
    )
    expect(within(section).queryByRole('status')).toBeNull()
  })

  it('shows read-only PMS source and detection aliases for non-org_admin users', async () => {
    vi.mocked(getMe).mockResolvedValue({ subject: 's', username: 'gm', roles: ['property_gm'] })
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      name: 'SureStay Plus',
      pms_source: 'HOTELKEY',
      detection_aliases: ['SureStay Plus', '52088'],
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /pms and report detection/i })
    await waitFor(() => {
      expect(getMe).toHaveBeenCalled()
    })
    expect(within(section).getByText('HOTELKEY')).toBeInTheDocument()
    const aliasList = within(section).getByRole('list', { name: /configured detection aliases/i })
    expect(within(aliasList).getByText('SureStay Plus')).toBeInTheDocument()
    expect(within(aliasList).getByText('52088')).toBeInTheDocument()
    expect(within(section).queryByRole('combobox')).toBeNull()
    expect(within(section).queryByRole('textbox')).toBeNull()
    expect(within(section).queryByRole('button', { name: /save pms & aliases/i })).toBeNull()
    expect(within(section).queryByRole('button', { name: /remove alias/i })).toBeNull()
  })

  it('lets org_admin pick a Region & Currency preset and save via PATCH /api/properties/{id}', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      name: 'Holiday Inn San Jose',
      pms_source: 'OPERA',
      detection_aliases: ['Holiday Inn San Jose'],
      country_code: 'US',
      currency: 'USD',
      locale: 'en-US',
      timezone: 'America/Los_Angeles',
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    vi.mocked(updateProperty).mockResolvedValue({
      property_id: 'HISJ',
      name: 'Holiday Inn San Jose',
      pms_source: 'OPERA',
      detection_aliases: ['Holiday Inn San Jose'],
      country_code: 'GB',
      currency: 'GBP',
      locale: 'en-GB',
      timezone: 'Europe/London',
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /region and currency/i })
    expect(within(section).getByLabelText(/country code/i)).toHaveValue('US')
    expect(within(section).getByLabelText(/currency/i)).toHaveValue('USD')

    fireEvent.change(within(section).getByLabelText(/country preset/i), {
      target: { value: 'GB' },
    })

    expect(within(section).getByLabelText(/country code/i)).toHaveValue('GB')
    expect(within(section).getByLabelText(/currency/i)).toHaveValue('GBP')
    expect(within(section).getByLabelText(/locale/i)).toHaveValue('en-GB')
    expect(within(section).getByLabelText(/timezone/i)).toHaveValue('Europe/London')

    fireEvent.click(within(section).getByRole('button', { name: /save region & currency/i }))

    await waitFor(() => {
      expect(updateProperty).toHaveBeenCalledWith('HISJ', {
        country_code: 'GB',
        currency: 'GBP',
        locale: 'en-GB',
        timezone: 'Europe/London',
      })
    })
    expect(await within(section).findByRole('status')).toHaveTextContent(/saved region & currency/i)
  })

  it('displays 409 currency-lock error cleanly in the Region & Currency card', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      country_code: 'US',
      currency: 'USD',
      locale: 'en-US',
      timezone: 'America/Los_Angeles',
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    vi.mocked(updateProperty).mockRejectedValue(
      new ApiError(409, 'Cannot change currency for HISJ to GBP: financial facts already exist under USD'),
    )

    renderPage()

    const section = await screen.findByRole('region', { name: /region and currency/i })
    fireEvent.change(within(section).getByLabelText(/country preset/i), {
      target: { value: 'GB' },
    })
    fireEvent.click(within(section).getByRole('button', { name: /save region & currency/i }))

    const alert = await within(section).findByRole('alert')
    expect(alert).toHaveTextContent(/Cannot change currency for HISJ to GBP/i)
  })

  it('sends region & currency fields from AddPropertyModal when a non-US preset is picked', async () => {
    vi.mocked(createProperty).mockResolvedValue({
      property_id: 'LON1',
      name: 'London Canary Wharf',
      pms_source: 'OPERA',
      wage_jurisdiction: 'UK',
      total_rooms: 180,
      calendar_type: null,
      fiscal_year_start_month: null,
      country_code: 'GB',
      currency: 'GBP',
      locale: 'en-GB',
      timezone: 'Europe/London',
    })

    renderPage()

    fireEvent.click(await screen.findByRole('button', { name: /\+ add property/i }))
    const dialog = screen.getByRole('dialog', { name: /add property/i })

    fireEvent.change(within(dialog).getByLabelText(/property code/i), { target: { value: 'lon1' } })
    fireEvent.change(within(dialog).getByLabelText(/hotel name/i), {
      target: { value: 'London Canary Wharf' },
    })
    fireEvent.change(within(dialog).getByLabelText(/region & currency/i), {
      target: { value: 'GB' },
    })
    fireEvent.change(within(dialog).getByLabelText(/wage jurisdiction/i), {
      target: { value: 'UK' },
    })
    fireEvent.change(within(dialog).getByLabelText(/sellable rooms/i), {
      target: { value: '180' },
    })

    fireEvent.click(within(dialog).getByRole('button', { name: /create property/i }))

    await waitFor(() => {
      expect(createProperty).toHaveBeenCalledWith({
        property_id: 'LON1',
        name: 'London Canary Wharf',
        pms_source: 'OPERA',
        wage_jurisdiction: 'UK',
        total_rooms: 180,
        calendar_type: null,
        country_code: 'GB',
        currency: 'GBP',
        locale: 'en-GB',
        timezone: 'Europe/London',
      })
    })
  })

  it('saves kiosk auth mode and punch photo retention from the Time-Clock & Biometric Privacy card', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      wage_jurisdiction: 'US-CA',
      kiosk_auth_mode: 'photo_audit',
      biometric_enabled: false,
      biometric_notice_version: null,
      punch_photo_retention_days: 90,
      biometric_cai_declaration_date: null,
      biometric_posture: {
        status: 'allowed',
        requires_written_release: false,
        requires_cai_declaration_days: 0,
        citation: 'CCPA / CPRA notice at collection',
      },
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    vi.mocked(updateProperty).mockResolvedValue({
      property_id: 'HISJ',
      name: 'Holiday Inn San Jose',
      pms_source: 'OPERA',
      detection_aliases: ['Holiday Inn San Jose'],
      kiosk_auth_mode: 'pin',
      biometric_enabled: false,
      punch_photo_retention_days: 0,
    })

    renderPage()

    const section = await screen.findByRole('region', {
      name: /time-clock and biometric privacy/i,
    })
    expect(within(section).getByText(/biometrics allowed/i)).toBeInTheDocument()

    fireEvent.change(within(section).getByLabelText(/kiosk authentication mode/i), {
      target: { value: 'pin' },
    })
    fireEvent.change(within(section).getByLabelText(/punch photo retention/i), {
      target: { value: '0' },
    })
    // Photo-free mode disables the biometric checkbox.
    expect(within(section).getByLabelText(/enable biometric face matching/i)).toBeDisabled()

    fireEvent.click(within(section).getByRole('button', { name: /save time-clock & privacy/i }))

    await waitFor(() => {
      expect(updateProperty).toHaveBeenCalledWith('HISJ', {
        kiosk_auth_mode: 'pin',
        punch_photo_retention_days: 0,
        biometric_enabled: false,
        biometric_notice_version: null,
      })
    })
    expect(await within(section).findByRole('status')).toHaveTextContent(
      /saved time-clock & biometric privacy settings/i,
    )
  })

  it('shows prohibited badge and disables biometric toggle in prohibited jurisdictions', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      country_code: 'GB',
      wage_jurisdiction: 'GB',
      kiosk_auth_mode: 'pin',
      biometric_enabled: false,
      punch_photo_retention_days: 0,
      biometric_posture: {
        status: 'prohibited',
        requires_written_release: false,
        requires_cai_declaration_days: 0,
        citation: 'UK GDPR Art. 9 / ICO Serco Leisure (Feb 2024)',
      },
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })

    renderPage()

    const section = await screen.findByRole('region', {
      name: /time-clock and biometric privacy/i,
    })
    expect(within(section).getByText(/biometrics prohibited/i)).toBeInTheDocument()
    expect(within(section).getAllByText(/ICO Serco Leisure/i).length).toBeGreaterThan(0)
    expect(within(section).getByLabelText(/enable biometric face matching/i)).toBeDisabled()
  })

  it('shows the CAI declaration date input for Quebec (CA-QC)', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      country_code: 'CA',
      locale: 'fr-CA',
      wage_jurisdiction: 'CA-QC',
      kiosk_auth_mode: 'biometric_opt_in',
      biometric_enabled: false,
      punch_photo_retention_days: 30,
      biometric_cai_declaration_date: '2026-01-15',
      biometric_posture: {
        status: 'allowed',
        requires_written_release: true,
        requires_cai_declaration_days: 60,
        citation: 'Quebec Law 25 / AELFIT §§ 44–45',
      },
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })

    renderPage()

    const section = await screen.findByRole('region', {
      name: /time-clock and biometric privacy/i,
    })
    expect(within(section).getByText(/written release required/i)).toBeInTheDocument()
    expect(within(section).getByText(/60-day cai declaration required/i)).toBeInTheDocument()
    expect(within(section).getByLabelText(/cai declaration date/i)).toHaveValue('2026-01-15')
  })

  it('offers MEWS and CLOUDBEDS in the PMS source selector', async () => {
    renderPage()

    const section = await screen.findByRole('region', { name: /pms and report detection/i })
    const select = within(section).getByLabelText(/pms source/i)
    const values = Array.from(select.querySelectorAll('option')).map(
      (o) => (o as HTMLOptionElement).value,
    )
    expect(values).toContain('MEWS')
    expect(values).toContain('CLOUDBEDS')
    expect(values).toContain('APALEO')
  })

  it('connects Mews Connector API with access token and optional enterprise ID', async () => {
    vi.mocked(savePropertyPmsConnection).mockResolvedValue({
      connection: {
        property_id: 'HISJ',
        provider: 'mews',
        external_property_id: 'ent-mews-1',
        api_base_url: null,
        has_access_token: true,
        has_refresh_token: false,
        token_expires_at: null,
        last_synced_at: null,
        last_sync_business_date: null,
        last_sync_status: null,
        last_sync_error: null,
        connected_at: '2026-12-30T10:00:00Z',
        connected_by: 'u',
      },
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /direct cloud pms api connector/i })
    const tokenInput = await within(section).findByLabelText(/access token/i)
    expect(tokenInput).toHaveAttribute('type', 'password')
    fireEvent.change(tokenInput, { target: { value: 'mews-secret-token' } })
    fireEvent.change(within(section).getByLabelText(/enterprise id/i), {
      target: { value: 'ent-mews-1' },
    })
    fireEvent.click(within(section).getByRole('button', { name: /verify & connect/i }))

    await waitFor(() => {
      expect(savePropertyPmsConnection).toHaveBeenCalledWith('HISJ', {
        provider: 'mews',
        access_token: 'mews-secret-token',
        external_property_id: 'ent-mews-1',
      })
    })
  })

  it('starts Cloudbeds OAuth authorization and redirects to returned URL', async () => {
    vi.mocked(getCloudbedsAuthorizeUrl).mockResolvedValue({
      url: 'https://hotels.cloudbeds.com/api/v1.1/oauth?state=pms_cloudbeds%3A1',
    })
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })

    renderPage()

    const section = await screen.findByRole('region', { name: /direct cloud pms api connector/i })
    const providerSelect = await within(section).findByLabelText(/cloud pms provider/i)
    fireEvent.change(providerSelect, { target: { value: 'cloudbeds' } })

    fireEvent.click(within(section).getByRole('button', { name: /connect cloudbeds \(oauth\)/i }))

    await waitFor(() => {
      expect(getCloudbedsAuthorizeUrl).toHaveBeenCalledWith('HISJ')
      expect(assign).toHaveBeenCalledWith(
        'https://hotels.cloudbeds.com/api/v1.1/oauth?state=pms_cloudbeds%3A1',
      )
    })
    vi.unstubAllGlobals()
  })

  it('triggers Sync Night Audit and displays inline result summary', async () => {
    vi.mocked(getPropertyPmsConnection).mockResolvedValue({
      connection: {
        property_id: 'HISJ',
        provider: 'mews',
        external_property_id: 'ent-mews-1',
        api_base_url: null,
        has_access_token: true,
        has_refresh_token: false,
        token_expires_at: null,
        last_synced_at: '2026-12-29T06:00:00Z',
        last_sync_business_date: '2026-12-28',
        last_sync_status: 'ok',
        last_sync_error: null,
        connected_at: '2026-12-20T10:00:00Z',
        connected_by: 'u',
      },
    })
    vi.mocked(syncPropertyPms).mockResolvedValue({
      property_id: 'HISJ',
      provider: 'mews',
      business_date: '2026-12-29',
      batch_id: 42,
      financial_rows: 10,
      statistic_rows: 14,
      promoted_facts: 10,
      mapping_exceptions: 0,
      journal_entry_id: 99,
      retained_report_id: 12,
      idempotent_replay: false,
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /direct cloud pms api connector/i })
    expect(await within(section).findByText('ent-mews-1')).toBeInTheDocument()
    expect(within(section).getByText(/access token stored/i)).toBeInTheDocument()

    const dateInput = within(section).getByLabelText(/business date/i)
    fireEvent.change(dateInput, { target: { value: '2026-12-29' } })
    fireEvent.click(within(section).getByRole('button', { name: /sync night audit/i }))

    await waitFor(() => {
      expect(syncPropertyPms).toHaveBeenCalledWith('HISJ', '2026-12-29')
    })
    expect(await within(section).findByRole('status')).toHaveTextContent(
      /Synced 2026-12-29: 10 financial rows, 14 KPIs, 10 facts promoted/i,
    )
  })

  it('disconnects a Cloud PMS connection after confirmation', async () => {
    vi.mocked(getPropertyPmsConnection).mockResolvedValue({
      connection: {
        property_id: 'HISJ',
        provider: 'cloudbeds',
        external_property_id: 'cb-prop-7',
        api_base_url: null,
        has_access_token: true,
        has_refresh_token: true,
        token_expires_at: '2026-12-31T00:00:00Z',
        last_synced_at: null,
        last_sync_business_date: null,
        last_sync_status: null,
        last_sync_error: null,
        connected_at: '2026-12-30T10:00:00Z',
        connected_by: 'u',
      },
    })
    vi.mocked(deletePropertyPmsConnection).mockResolvedValue({
      disconnected: true,
      property_id: 'HISJ',
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /direct cloud pms api connector/i })
    expect(await within(section).findByText(/oauth refresh token stored/i)).toBeInTheDocument()

    fireEvent.click(within(section).getByRole('button', { name: /^disconnect$/i }))
    expect(deletePropertyPmsConnection).not.toHaveBeenCalled()
    expect(within(section).getByText(/disconnect cloudbeds for hisj\?/i)).toBeInTheDocument()

    fireEvent.click(within(section).getByRole('button', { name: /confirm disconnect/i }))
    await waitFor(() => {
      expect(deletePropertyPmsConnection).toHaveBeenCalledWith('HISJ')
    })
  })

  it('shows Cloudbeds OAuth callback banner and clears URL search params', async () => {
    const { router } = renderPage('/property-config?pms_connected=cloudbeds&property=HISJ')
    const status = await screen.findByRole('status')
    expect(status).toHaveTextContent(/Cloudbeds connected for HISJ/i)
    await waitFor(() => {
      expect(router.state.location.search).not.toHaveProperty('pms_connected')
    })
  })

  it('shows Cloudbeds OAuth error banner when callback fails', async () => {
    const { router } = renderPage('/property-config?pms_error=access_denied')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/PMS connection failed: access_denied/i)
    await waitFor(() => {
      expect(router.state.location.search).not.toHaveProperty('pms_error')
    })
  })

  // --- Phase 2A: DACH presets (AT/CH) & Apaleo PMS connector -----------------

  it('offers Austria (AT) and Switzerland (CH) DACH presets in Region & Currency', async () => {
    vi.mocked(getPropertyConfig).mockResolvedValue({
      property_id: 'HISJ',
      country_code: 'DE',
      currency: 'EUR',
      locale: 'de-DE',
      timezone: 'Europe/Berlin',
      inventory: [],
      out_of_order: [],
      fiscal_calendar: null,
      crm_ref: null,
    })
    vi.mocked(updateProperty).mockResolvedValue({
      property_id: 'HISJ',
      name: 'Alpine Hotel',
      pms_source: 'APALEO',
      detection_aliases: ['Alpine Hotel'],
      country_code: 'CH',
      currency: 'CHF',
      locale: 'de-CH',
      timezone: 'Europe/Zurich',
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /region and currency/i })
    const presetSelect = within(section).getByLabelText(/country preset/i)

    fireEvent.change(presetSelect, { target: { value: 'AT' } })
    expect(within(section).getByLabelText(/country code/i)).toHaveValue('AT')
    expect(within(section).getByLabelText(/currency/i)).toHaveValue('EUR')
    expect(within(section).getByLabelText(/locale/i)).toHaveValue('de-AT')
    expect(within(section).getByLabelText(/timezone/i)).toHaveValue('Europe/Vienna')

    fireEvent.change(presetSelect, { target: { value: 'CH' } })
    expect(within(section).getByLabelText(/country code/i)).toHaveValue('CH')
    expect(within(section).getByLabelText(/currency/i)).toHaveValue('CHF')
    expect(within(section).getByLabelText(/locale/i)).toHaveValue('de-CH')
    expect(within(section).getByLabelText(/timezone/i)).toHaveValue('Europe/Zurich')

    fireEvent.click(within(section).getByRole('button', { name: /save region & currency/i }))

    await waitFor(() => {
      expect(updateProperty).toHaveBeenCalledWith('HISJ', {
        country_code: 'CH',
        currency: 'CHF',
        locale: 'de-CH',
        timezone: 'Europe/Zurich',
      })
    })
  })

  it('starts Apaleo OAuth authorization via getPmsAuthorizeUrl and redirects to returned URL', async () => {
    vi.mocked(getPmsAuthorizeUrl).mockResolvedValue({
      url: 'https://identity.apaleo.com/connect/authorize?state=pms_apaleo%3A1',
    })
    const assign = vi.fn()
    vi.stubGlobal('location', { ...window.location, assign })

    renderPage()

    const section = await screen.findByRole('region', { name: /direct cloud pms api connector/i })
    const providerSelect = await within(section).findByLabelText(/cloud pms provider/i)
    fireEvent.change(providerSelect, { target: { value: 'apaleo' } })

    fireEvent.click(within(section).getByRole('button', { name: /connect apaleo \(oauth\)/i }))

    await waitFor(() => {
      expect(getPmsAuthorizeUrl).toHaveBeenCalledWith('HISJ', 'apaleo')
      expect(assign).toHaveBeenCalledWith(
        'https://identity.apaleo.com/connect/authorize?state=pms_apaleo%3A1',
      )
    })
    vi.unstubAllGlobals()
  })

  it('connects Apaleo via collapsible direct Bearer token form', async () => {
    vi.mocked(savePropertyPmsConnection).mockResolvedValue({
      connection: {
        property_id: 'HISJ',
        provider: 'apaleo',
        external_property_id: 'BER',
        api_base_url: null,
        has_access_token: true,
        has_refresh_token: false,
        token_expires_at: null,
        last_synced_at: null,
        last_sync_business_date: null,
        last_sync_status: null,
        last_sync_error: null,
        connected_at: '2026-12-30T10:00:00Z',
        connected_by: 'u',
      },
    })

    renderPage()

    const section = await screen.findByRole('region', { name: /direct cloud pms api connector/i })
    fireEvent.change(await within(section).findByLabelText(/cloud pms provider/i), {
      target: { value: 'apaleo' },
    })
    fireEvent.click(
      within(section).getByRole('button', { name: /use direct bearer token instead/i }),
    )

    const tokenInput = within(section).getByLabelText(/bearer token/i)
    expect(tokenInput).toHaveAttribute('type', 'password')
    fireEvent.change(tokenInput, { target: { value: 'apaleo-bearer-secret' } })
    fireEvent.change(within(section).getByLabelText(/property id/i), {
      target: { value: 'BER' },
    })
    fireEvent.click(within(section).getByRole('button', { name: /verify & connect/i }))

    await waitFor(() => {
      expect(savePropertyPmsConnection).toHaveBeenCalledWith('HISJ', {
        provider: 'apaleo',
        access_token: 'apaleo-bearer-secret',
        external_property_id: 'BER',
      })
    })
  })

  it('shows Apaleo OAuth callback banner and clears URL search params', async () => {
    const { router } = renderPage('/property-config?pms_connected=apaleo&property=HISJ')
    const status = await screen.findByRole('status')
    expect(status).toHaveTextContent(/Apaleo connected for HISJ/i)
    await waitFor(() => {
      expect(router.state.location.search).not.toHaveProperty('pms_connected')
    })
  })
})
