import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { getRouteApi } from '@tanstack/react-router'

import { Badge, Card, PageHeader, cellClass, controlClass, controlLargeClass, headCellClass, tableClass } from '../components/ui'
import Modal from '../components/Modal'
import {
  addOoo, createProperty, deletePropertyPmsConnection, getCloudbedsAuthorizeUrl,
  getFiscalPeriods, getMe, getPmsAuthorizeUrl, getPropertyConfig, getPropertyPmsConnection,
  removeOoo, savePropertyPmsConnection, setCrmRef, setFiscalCalendar, setInventory,
  syncPropertyPms, updateProperty,
} from '../api/client'
import {
  OOO_REASONS, type BiometricPosture, type CreatePropertyRequest, type CreatePropertyResponse,
  type FiscalConfig, type KioskAuthMode, type PmsApiProvider, type PmsSyncResult,
  type PropertyInfo, type SavePmsConnectionRequest, type UpdatePropertyRequest,
} from '../api/types'
import { useGlobalProperty } from '../lib/propertyContext'
import { hasRole } from '../lib/roles'
import { errorMessage } from '../lib/errors'
import { IntakeSection } from './IntakeSection'

// getRouteApi avoids the router.tsx <-> PropertyConfigPage.tsx circular value
// import — see IntegrationsPage.tsx for the same pattern.
const route = getRouteApi('/property-config')

function pmsProviderLabel(provider: string): string {
  if (provider === 'mews') return 'Mews'
  if (provider === 'cloudbeds') return 'Cloudbeds'
  if (provider === 'apaleo') return 'Apaleo'
  return provider
}

function yesterdayIso(): string {
  const d = new Date()
  d.setDate(d.getDate() - 1)
  return d.toLocaleDateString('en-CA')
}

/**
 * Property configuration: the authoritative, effective-dated record of a
 * property's sellable-room inventory, out-of-order rooms, and fiscal calendar
 * (issue #8) — the hard dependency of #9 (core performance statistics).
 *
 * Property comes from the GLOBAL top-bar selector, same as EmployeesPage —
 * pick it once, every page follows. Writes go through org_admin |
 * property_gm (confined to assigned properties) on the server; reads gate on
 * readability. Every write is audited server-side.
 */
export default function PropertyConfigPage() {
  const qc = useQueryClient()
  const { property, selected, setProperty } = useGlobalProperty()
  const search = route.useSearch()
  const navigate = route.useNavigate()
  const [addOpen, setAddOpen] = useState(false)
  const [createdBanner, setCreatedBanner] = useState<{ property_id: string; name: string } | null>(null)
  const [pmsBanner, setPmsBanner] = useState<{
    kind: 'connected' | 'error'
    message: string
  } | null>(() => {
    if (search.pms_connected) {
      const label = pmsProviderLabel(search.pms_connected)
      const propNote = search.property ? ` for ${search.property}` : ''
      return {
        kind: 'connected',
        message: `${label} connected${propNote}. You can now sync night-audit data below.`,
      }
    }
    if (search.pms_error) {
      return {
        kind: 'error',
        message: `PMS connection failed: ${search.pms_error}`,
      }
    }
    return null
  })
  const [pmsSavedFor, setPmsSavedFor] = useState<string | null>(null)
  const [regionSavedFor, setRegionSavedFor] = useState<string | null>(null)
  const [timeClockSavedFor, setTimeClockSavedFor] = useState<string | null>(null)

  useEffect(() => {
    if (
      search.pms_connected !== undefined ||
      search.property !== undefined ||
      search.pms_error !== undefined
    ) {
      if (search.property) {
        setProperty(search.property)
      }
      void navigate({ search: {}, replace: true })
    }
  }, [search.pms_connected, search.property, search.pms_error, navigate, setProperty])

  const me = useQuery({ queryKey: ['me'], queryFn: getMe })
  const canAddProperty = hasRole(me.data, 'org_admin')
  const canSyncPms = hasRole(me.data, 'org_admin', 'property_gm')

  const config = useQuery({
    queryKey: ['property-config', property],
    queryFn: () => getPropertyConfig(property!),
    enabled: property !== undefined,
  })

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Property configuration"
        subtitle="Sellable-room inventory, out-of-order blocks, the fiscal calendar this property runs on, and the address its night audit can be emailed to."
        actions={
          canAddProperty ? (
            <button
              type="button"
              onClick={() => setAddOpen(true)}
              className="rounded-control bg-accent px-3.5 py-2 text-sm font-medium text-accent-contrast hover:opacity-95"
            >
              + Add Property
            </button>
          ) : undefined
        }
      />

      {pmsBanner !== null && (
        <div
          role={pmsBanner.kind === 'error' ? 'alert' : 'status'}
          className={
            pmsBanner.kind === 'error'
              ? 'flex items-center justify-between gap-3 rounded-card border border-danger-red/25 bg-danger-red-soft px-4 py-3 text-sm text-danger-red'
              : 'flex items-center justify-between gap-3 rounded-card border border-ok-green/25 bg-ok-green-soft px-4 py-3 text-sm text-ok-green'
          }
        >
          <p>{pmsBanner.message}</p>
          <button
            type="button"
            aria-label="Dismiss PMS notice"
            onClick={() => setPmsBanner(null)}
            className="shrink-0 rounded-control px-2 py-0.5 text-xs font-medium hover:opacity-80"
          >
            Dismiss
          </button>
        </div>
      )}

      {createdBanner !== null && (
        <div
          role="status"
          className="flex items-center justify-between gap-3 rounded-card border border-ok-green/25 bg-ok-green-soft px-4 py-3 text-sm text-ok-green"
        >
          <p>
            Added {createdBanner.name} ({createdBanner.property_id}). You can now mint its
            night-audit email intake address below.
          </p>
          <button
            type="button"
            aria-label="Dismiss"
            onClick={() => setCreatedBanner(null)}
            className="shrink-0 rounded-control px-2 py-0.5 text-xs font-medium text-ok-green hover:bg-ok-green/10"
          >
            Dismiss
          </button>
        </div>
      )}

      {property === undefined && (
        <Card>
          <p className="text-sm text-ink-muted">No property selected yet.</p>
        </Card>
      )}

      {config.isError && (
        <Card>
          <p className="text-sm text-danger-red">Failed to load: {errorMessage(config.error)}</p>
        </Card>
      )}

      {property !== undefined && config.isPending && (
        <Card>
          <p className="text-sm text-ink-muted">Loading …</p>
        </Card>
      )}

      {property !== undefined && config.data && (
        <>
          <PmsAndDetectionSection
            key={`${property}:${config.data.pms_source ?? ''}:${(config.data.detection_aliases ?? []).join('|')}`}
            propertyId={property}
            pmsSource={config.data.pms_source ?? selected?.pms_source ?? 'OPERA'}
            detectionAliases={config.data.detection_aliases ?? []}
            canEdit={canAddProperty}
            saved={pmsSavedFor === property}
            onEdit={() => {
              if (pmsSavedFor !== null) setPmsSavedFor(null)
            }}
            onSaved={() => {
              setPmsSavedFor(property)
              void qc.invalidateQueries({ queryKey: ['property-config', property] })
              void qc.invalidateQueries({ queryKey: ['properties'] })
            }}
          />
          <PmsConnectorSection
            key={`${property}:pms-connector`}
            propertyId={property}
            canManage={canAddProperty}
            canSync={canSyncPms}
          />
          <RegionAndCurrencySection
            key={`${property}:region:${config.data.country_code ?? ''}:${config.data.currency ?? ''}:${config.data.locale ?? ''}:${config.data.timezone ?? ''}`}
            propertyId={property}
            countryCode={config.data.country_code ?? selected?.country_code ?? 'US'}
            currency={config.data.currency ?? selected?.currency ?? 'USD'}
            locale={config.data.locale ?? selected?.locale ?? 'en-US'}
            timezone={config.data.timezone ?? selected?.timezone ?? 'America/Los_Angeles'}
            canEdit={canAddProperty}
            saved={regionSavedFor === property}
            onEdit={() => {
              if (regionSavedFor !== null) setRegionSavedFor(null)
            }}
            onSaved={() => {
              setRegionSavedFor(property)
              void qc.invalidateQueries({ queryKey: ['property-config', property] })
              void qc.invalidateQueries({ queryKey: ['properties'] })
            }}
          />
          <TimeClockPrivacySection
            key={`${property}:timeclock:${config.data.kiosk_auth_mode ?? ''}:${String(config.data.biometric_enabled ?? false)}:${String(config.data.punch_photo_retention_days ?? 90)}:${config.data.biometric_notice_version ?? ''}:${config.data.biometric_cai_declaration_date ?? ''}`}
            propertyId={property}
            kioskAuthMode={config.data.kiosk_auth_mode ?? 'photo_audit'}
            biometricEnabled={config.data.biometric_enabled ?? false}
            biometricNoticeVersion={config.data.biometric_notice_version ?? null}
            punchPhotoRetentionDays={config.data.punch_photo_retention_days ?? 90}
            biometricCaiDeclarationDate={config.data.biometric_cai_declaration_date ?? null}
            biometricPosture={config.data.biometric_posture}
            wageJurisdiction={config.data.wage_jurisdiction}
            countryCode={config.data.country_code ?? selected?.country_code ?? 'US'}
            locale={config.data.locale ?? selected?.locale ?? 'en-US'}
            canEdit={canAddProperty}
            saved={timeClockSavedFor === property}
            onEdit={() => {
              if (timeClockSavedFor !== null) setTimeClockSavedFor(null)
            }}
            onSaved={() => {
              setTimeClockSavedFor(property)
              void qc.invalidateQueries({ queryKey: ['property-config', property] })
            }}
          />
          <InventorySection
            propertyId={property}
            propertyLabel={selected?.property_id}
            inventory={config.data.inventory}
            onSaved={() => void qc.invalidateQueries({ queryKey: ['property-config', property] })}
          />
          <OutOfOrderSection
            propertyId={property}
            blocks={config.data.out_of_order}
            onChanged={() => void qc.invalidateQueries({ queryKey: ['property-config', property] })}
          />
          <FiscalCalendarSection
            propertyId={property}
            fiscalCalendar={config.data.fiscal_calendar}
            onSaved={() => void qc.invalidateQueries({ queryKey: ['property-config', property] })}
          />
          <CrmRefSection
            key={`${property}:${config.data.crm_ref ?? ''}`}
            propertyId={property}
            crmRef={config.data.crm_ref}
            onSaved={() => {
              void qc.invalidateQueries({ queryKey: ['property-config', property] })
              void qc.invalidateQueries({ queryKey: ['checklist'] })
            }}
          />
        </>
      )}

      {property !== undefined && <IntakeSection propertyId={property} />}

      {addOpen && (
        <AddPropertyModal
          onClose={() => setAddOpen(false)}
          onCreated={(created) => {
            qc.setQueryData<PropertyInfo[]>(['properties'], (prev) => {
              const list = prev ?? []
              if (list.some((p) => p.property_id === created.property_id)) return list
              return [
                ...list,
                {
                  property_id: created.property_id,
                  pms_source: created.pms_source,
                  first_date: null,
                  last_date: null,
                  name: created.name,
                  ...(created.country_code !== undefined ? { country_code: created.country_code } : {}),
                  ...(created.currency !== undefined ? { currency: created.currency } : {}),
                  ...(created.locale !== undefined ? { locale: created.locale } : {}),
                  ...(created.timezone !== undefined ? { timezone: created.timezone } : {}),
                },
              ].sort((a, b) => a.property_id.localeCompare(b.property_id))
            })
            void qc.invalidateQueries({ queryKey: ['properties'] })
            setProperty(created.property_id)
            setAddOpen(false)
            setCreatedBanner({ property_id: created.property_id, name: created.name })
          }}
        />
      )}
    </div>
  )
}

// --- Regional presets --------------------------------------------------------

type RegionPresetKey =
  | 'US'
  | 'CA-EN'
  | 'CA-QC'
  | 'GB'
  | 'IE'
  | 'AU'
  | 'NZ'
  | 'DE'
  | 'AT'
  | 'CH'
  | 'AE'
  | 'IN'

interface RegionPreset {
  key: RegionPresetKey
  label: string
  country_code: string
  currency: string
  locale: string
  timezone: string
}

const REGION_PRESETS: readonly RegionPreset[] = [
  { key: 'US', label: 'United States (USD · en-US)', country_code: 'US', currency: 'USD', locale: 'en-US', timezone: 'America/Los_Angeles' },
  { key: 'CA-EN', label: 'Canada — English (CAD · en-CA)', country_code: 'CA', currency: 'CAD', locale: 'en-CA', timezone: 'America/Toronto' },
  { key: 'CA-QC', label: 'Canada — Quebec (CAD · fr-CA)', country_code: 'CA', currency: 'CAD', locale: 'fr-CA', timezone: 'America/Toronto' },
  { key: 'GB', label: 'United Kingdom (GBP · en-GB)', country_code: 'GB', currency: 'GBP', locale: 'en-GB', timezone: 'Europe/London' },
  { key: 'IE', label: 'Ireland (EUR · en-IE)', country_code: 'IE', currency: 'EUR', locale: 'en-IE', timezone: 'Europe/Dublin' },
  { key: 'AU', label: 'Australia (AUD · en-AU)', country_code: 'AU', currency: 'AUD', locale: 'en-AU', timezone: 'Australia/Sydney' },
  { key: 'NZ', label: 'New Zealand (NZD · en-NZ)', country_code: 'NZ', currency: 'NZD', locale: 'en-NZ', timezone: 'Pacific/Auckland' },
  { key: 'DE', label: 'Germany (EUR · de-DE)', country_code: 'DE', currency: 'EUR', locale: 'de-DE', timezone: 'Europe/Berlin' },
  { key: 'AT', label: 'Austria (EUR · de-AT)', country_code: 'AT', currency: 'EUR', locale: 'de-AT', timezone: 'Europe/Vienna' },
  { key: 'CH', label: 'Switzerland (CHF · de-CH)', country_code: 'CH', currency: 'CHF', locale: 'de-CH', timezone: 'Europe/Zurich' },
  { key: 'AE', label: 'UAE (AED · en-AE)', country_code: 'AE', currency: 'AED', locale: 'en-AE', timezone: 'Asia/Dubai' },
  { key: 'IN', label: 'India (INR · en-IN)', country_code: 'IN', currency: 'INR', locale: 'en-IN', timezone: 'Asia/Kolkata' },
]

function matchRegionPreset(
  countryCode: string,
  currency: string,
  locale: string,
): RegionPresetKey | '' {
  const found = REGION_PRESETS.find(
    (p) =>
      p.country_code === countryCode.toUpperCase() &&
      p.currency === currency.toUpperCase() &&
      p.locale === locale,
  )
  return found?.key ?? ''
}

// --- Add property modal ------------------------------------------------------

const PMS_SOURCES = ['OPERA', 'AUTOCLERK', 'CHOICEADVANTAGE', 'HOTELKEY', 'MEWS', 'CLOUDBEDS', 'APALEO'] as const

function AddPropertyModal({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: (created: CreatePropertyResponse) => void
}) {
  const [propertyId, setPropertyId] = useState('')
  const [name, setName] = useState('')
  const [pmsSource, setPmsSource] = useState<string>('OPERA')
  const [regionPreset, setRegionPreset] = useState<RegionPresetKey>('US')
  const [wageJurisdiction, setWageJurisdiction] = useState('US-FEDERAL')
  const [totalRooms, setTotalRooms] = useState('')
  const [calendarType, setCalendarType] = useState<'' | 'calendar_month' | '4-4-5'>('')
  const [fyStartMonth, setFyStartMonth] = useState(1)

  const create = useMutation({
    mutationFn: (body: CreatePropertyRequest) => createProperty(body),
    onSuccess: (created) => onCreated(created),
  })

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    const preset = REGION_PRESETS.find((p) => p.key === regionPreset)
    const regionFields =
      preset && regionPreset !== 'US'
        ? {
            country_code: preset.country_code,
            currency: preset.currency,
            locale: preset.locale,
            timezone: preset.timezone,
          }
        : {}
    const payload: CreatePropertyRequest = {
      property_id: propertyId.trim().toUpperCase(),
      name: name.trim(),
      pms_source: pmsSource,
      wage_jurisdiction: wageJurisdiction.trim() || 'US-FEDERAL',
      total_rooms: totalRooms.trim() === '' ? null : Number(totalRooms),
      calendar_type: calendarType === '' ? null : calendarType,
      ...(calendarType !== '' ? { fiscal_year_start_month: fyStartMonth } : {}),
      ...regionFields,
    }
    create.mutate(payload)
  }

  return (
    <Modal
      title="Add property"
      subtitle="Register a hotel in your organization. You can adjust rooms, fiscal periods, and night-audit email intake right after."
      onClose={onClose}
      size="md"
    >
      <form className="flex flex-col gap-4" onSubmit={handleSubmit}>
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-code">
            <span className="text-xs font-medium text-ink-muted">Property code</span>
            <input
              id="add-property-code"
              type="text"
              required
              minLength={2}
              maxLength={16}
              pattern="[A-Za-z0-9_-]{2,16}"
              placeholder="e.g. HISJ"
              className={`${controlLargeClass} uppercase`}
              value={propertyId}
              onChange={(e) => setPropertyId(e.target.value.toUpperCase())}
            />
            <span className="text-xs text-ink-faint">
              2–16 uppercase characters (A–Z, 0–9, _, -), e.g. HISJ
            </span>
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-pms">
            <span className="text-xs font-medium text-ink-muted">PMS source</span>
            <select
              id="add-property-pms"
              className={controlLargeClass}
              value={pmsSource}
              onChange={(e) => setPmsSource(e.target.value)}
            >
              {PMS_SOURCES.map((source) => (
                <option key={source} value={source}>
                  {source}
                </option>
              ))}
            </select>
          </label>
        </div>

        <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-name">
          <span className="text-xs font-medium text-ink-muted">Hotel name</span>
          <input
            id="add-property-name"
            type="text"
            required
            maxLength={200}
            placeholder="e.g. Holiday Inn San Jose"
            className={controlLargeClass}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>

        <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-region">
          <span className="text-xs font-medium text-ink-muted">Region &amp; currency</span>
          <select
            id="add-property-region"
            className={controlLargeClass}
            value={regionPreset}
            onChange={(e) => setRegionPreset(e.target.value as RegionPresetKey)}
          >
            {REGION_PRESETS.map((preset) => (
              <option key={preset.key} value={preset.key}>
                {preset.label}
              </option>
            ))}
          </select>
        </label>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-jurisdiction">
            <span className="text-xs font-medium text-ink-muted">Wage jurisdiction</span>
            <input
              id="add-property-jurisdiction"
              type="text"
              placeholder="US-FEDERAL"
              className={controlLargeClass}
              value={wageJurisdiction}
              onChange={(e) => setWageJurisdiction(e.target.value)}
            />
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-rooms">
            <span className="text-xs font-medium text-ink-muted">Sellable rooms</span>
            <input
              id="add-property-rooms"
              type="number"
              min={1}
              step={1}
              placeholder="e.g. 120"
              className={controlLargeClass}
              value={totalRooms}
              onChange={(e) => setTotalRooms(e.target.value)}
            />
          </label>
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-calendar">
            <span className="text-xs font-medium text-ink-muted">Fiscal calendar</span>
            <select
              id="add-property-calendar"
              className={controlLargeClass}
              value={calendarType}
              onChange={(e) =>
                setCalendarType(e.target.value as '' | 'calendar_month' | '4-4-5')
              }
            >
              <option value="">Configure later</option>
              <option value="calendar_month">Calendar Month (12 periods)</option>
              <option value="4-4-5">4-4-5 Retail</option>
            </select>
          </label>

          {calendarType !== '' && (
            <label className="flex flex-col gap-1 text-sm" htmlFor="add-property-fy-month">
              <span className="text-xs font-medium text-ink-muted">Fiscal year start month</span>
              <select
                id="add-property-fy-month"
                className={controlLargeClass}
                value={fyStartMonth}
                onChange={(e) => setFyStartMonth(Number(e.target.value))}
              >
                {FISCAL_MONTHS.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>

        {create.isError && (
          <p
            role="alert"
            className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
          >
            {errorMessage(create.error)}
          </p>
        )}

        <div className="mt-2 flex items-center justify-end gap-2 border-t border-line pt-4">
          <button
            type="button"
            onClick={onClose}
            className="rounded-control border border-line px-3.5 py-2 text-sm font-medium text-ink hover:bg-surface-sunken"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={create.isPending}
            className="rounded-control bg-accent px-4 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
          >
            {create.isPending ? 'Adding…' : 'Create property'}
          </button>
        </div>
      </form>
    </Modal>
  )
}

// --- PMS & report detection --------------------------------------------------

function mergeAliases(current: string[], rawInput: string): string[] {
  const seen = new Set(current.map((a) => a.toLowerCase()))
  const next = [...current]
  for (const part of rawInput.split(',')) {
    const trimmed = part.trim()
    if (!trimmed) continue
    const key = trimmed.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    next.push(trimmed)
  }
  return next
}

function PmsAndDetectionSection({
  propertyId,
  pmsSource,
  detectionAliases,
  canEdit,
  saved,
  onEdit,
  onSaved,
}: {
  propertyId: string
  pmsSource: string
  detectionAliases: string[]
  canEdit: boolean
  saved: boolean
  onEdit: () => void
  onSaved: () => void
}) {
  const [draftPms, setDraftPms] = useState(pmsSource)
  const [aliases, setAliases] = useState<string[]>(detectionAliases)
  const [aliasInput, setAliasInput] = useState('')

  const pmsOptions = PMS_SOURCES.includes(draftPms as (typeof PMS_SOURCES)[number])
    ? PMS_SOURCES
    : [...PMS_SOURCES, draftPms]

  const effectiveAliases = mergeAliases(aliases, aliasInput)

  const save = useMutation({
    mutationFn: (body: UpdatePropertyRequest) => updateProperty(propertyId, body),
    onMutate: () => onEdit(),
    onSuccess: () => onSaved(),
  })

  function handleAddAlias() {
    if (aliasInput.trim() === '') return
    setAliases((prev) => mergeAliases(prev, aliasInput))
    setAliasInput('')
    onEdit()
  }

  function handleRemoveAlias(alias: string) {
    setAliases((prev) => prev.filter((a) => a !== alias))
    onEdit()
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    const nextAliases = mergeAliases(aliases, aliasInput)
    if (nextAliases.length === 0) return
    if (aliasInput.trim() !== '') {
      setAliases(nextAliases)
      setAliasInput('')
    }
    save.mutate({
      pms_source: draftPms,
      detection_aliases: nextAliases,
    })
  }

  return (
    <Card role="region" aria-label="PMS and report detection">
      <h2 className="mb-3 text-sm font-semibold text-ink">PMS &amp; report detection</h2>

      {!canEdit ? (
        <div className="flex flex-col gap-3 text-sm">
          <div>
            <p className="text-xs font-medium text-ink-muted">PMS source</p>
            <div className="mt-1">
              <Badge tone="neutral">{pmsSource}</Badge>
            </div>
          </div>
          <div>
            <p className="text-xs font-medium text-ink-muted">Report detection aliases</p>
            <p className="mt-0.5 text-xs text-ink-muted">
              Phrases or PMS codes (like a Best Western / HotelKey code{' '}
              <code className="rounded bg-surface-sunken px-1 py-0.5 font-mono text-[11px] text-ink">
                52088
              </code>
              ) matched in night-audit report headers.
            </p>
            {detectionAliases.length > 0 ? (
              <ul
                aria-label="Configured detection aliases"
                className="mt-2 flex flex-wrap gap-1.5"
              >
                {detectionAliases.map((alias) => (
                  <li key={alias}>
                    <Badge tone="neutral">{alias}</Badge>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-1 text-xs text-ink-faint">No detection aliases configured.</p>
            )}
          </div>
        </div>
      ) : (
        <form className="flex flex-col gap-4" onSubmit={handleSubmit}>
          <label className="flex flex-col gap-1 text-sm" htmlFor="property-pms-source">
            <span className="text-xs font-medium text-ink-muted">PMS source</span>
            <select
              id="property-pms-source"
              className={`${controlClass} w-56`}
              value={draftPms}
              onChange={(e) => {
                setDraftPms(e.target.value)
                onEdit()
              }}
            >
              {pmsOptions.map((source) => (
                <option key={source} value={source}>
                  {source}
                </option>
              ))}
            </select>
          </label>

          <div className="flex flex-col gap-1.5">
            <label
              className="text-xs font-medium text-ink-muted"
              htmlFor="property-detection-alias"
            >
              Report detection aliases
            </label>
            <p className="text-xs text-ink-muted">
              Phrases or PMS codes (like a Best Western / HotelKey code{' '}
              <code className="rounded bg-surface-sunken px-1 py-0.5 font-mono text-[11px] text-ink">
                52088
              </code>
              ) matched in night-audit report headers.
            </p>

            {aliases.length > 0 ? (
              <ul
                aria-label="Configured detection aliases"
                className="mt-1 flex flex-wrap gap-1.5"
              >
                {aliases.map((alias) => (
                  <li
                    key={alias}
                    className="inline-flex items-center gap-1.5 rounded-full bg-surface-sunken px-2.5 py-1 text-xs font-medium text-ink"
                  >
                    <span>{alias}</span>
                    <button
                      type="button"
                      aria-label={`Remove alias ${alias}`}
                      onClick={() => handleRemoveAlias(alias)}
                      className="rounded-full px-1 text-ink-muted hover:bg-line/40 hover:text-ink"
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="mt-1 text-xs text-ink-faint">
                Add at least one alias so incoming night-audit reports match this property.
              </p>
            )}

            <div className="mt-1 flex flex-wrap items-center gap-2">
              <input
                id="property-detection-alias"
                type="text"
                maxLength={200}
                placeholder="e.g. 52088 or property header name"
                className={`${controlClass} w-72`}
                value={aliasInput}
                onChange={(e) => {
                  setAliasInput(e.target.value)
                  onEdit()
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && aliasInput.trim() !== '') {
                    e.preventDefault()
                    handleAddAlias()
                  }
                }}
              />
              <button
                type="button"
                disabled={aliasInput.trim() === ''}
                onClick={handleAddAlias}
                className="rounded-control border border-line px-3 py-1 text-sm font-medium text-ink hover:bg-surface-sunken disabled:opacity-50"
              >
                Add
              </button>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              disabled={save.isPending || effectiveAliases.length === 0}
              className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
            >
              {save.isPending ? 'Saving…' : 'Save PMS & aliases'}
            </button>

            {saved && (
              <span role="status" className="text-sm font-medium text-ok-green">
                Saved PMS &amp; detection aliases.
              </span>
            )}
          </div>

          {save.isError && (
            <p
              role="alert"
              className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
            >
              {errorMessage(save.error)}
            </p>
          )}
        </form>
      )}
    </Card>
  )
}

// --- Region & currency -------------------------------------------------------

function RegionAndCurrencySection({
  propertyId,
  countryCode,
  currency,
  locale,
  timezone,
  canEdit,
  saved,
  onEdit,
  onSaved,
}: {
  propertyId: string
  countryCode: string
  currency: string
  locale: string
  timezone: string
  canEdit: boolean
  saved: boolean
  onEdit: () => void
  onSaved: () => void
}) {
  const [draftCountry, setDraftCountry] = useState(countryCode)
  const [draftCurrency, setDraftCurrency] = useState(currency)
  const [draftLocale, setDraftLocale] = useState(locale)
  const [draftTimezone, setDraftTimezone] = useState(timezone)

  const selectedPreset = matchRegionPreset(draftCountry, draftCurrency, draftLocale)

  const save = useMutation({
    mutationFn: (body: UpdatePropertyRequest) => updateProperty(propertyId, body),
    onMutate: () => onEdit(),
    onSuccess: () => onSaved(),
  })

  function handlePresetChange(key: string) {
    const preset = REGION_PRESETS.find((p) => p.key === key)
    if (!preset) return
    setDraftCountry(preset.country_code)
    setDraftCurrency(preset.currency)
    setDraftLocale(preset.locale)
    setDraftTimezone(preset.timezone)
    onEdit()
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    save.mutate({
      country_code: draftCountry.trim().toUpperCase(),
      currency: draftCurrency.trim().toUpperCase(),
      locale: draftLocale.trim(),
      timezone: draftTimezone.trim(),
    })
  }

  return (
    <Card role="region" aria-label="Region and currency">
      <h2 className="mb-3 text-sm font-semibold text-ink">Region &amp; currency</h2>

      {!canEdit ? (
        <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
          <div>
            <dt className="text-xs font-medium text-ink-muted">Country</dt>
            <dd className="mt-1">
              <Badge tone="neutral">{countryCode}</Badge>
            </dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-muted">Currency</dt>
            <dd className="mt-1">
              <Badge tone="neutral">{currency}</Badge>
            </dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-muted">Locale</dt>
            <dd className="mt-1 font-mono text-xs text-ink">{locale}</dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-muted">Timezone</dt>
            <dd className="mt-1 font-mono text-xs text-ink">{timezone}</dd>
          </div>
        </dl>
      ) : (
        <form className="flex flex-col gap-4" onSubmit={handleSubmit}>
          <label className="flex flex-col gap-1 text-sm" htmlFor="property-region-preset">
            <span className="text-xs font-medium text-ink-muted">Country preset</span>
            <select
              id="property-region-preset"
              className={`${controlClass} max-w-sm`}
              value={selectedPreset}
              onChange={(e) => handlePresetChange(e.target.value)}
            >
              <option value="">Custom</option>
              {REGION_PRESETS.map((preset) => (
                <option key={preset.key} value={preset.key}>
                  {preset.label}
                </option>
              ))}
            </select>
          </label>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <label className="flex flex-col gap-1 text-sm" htmlFor="property-country-code">
              <span className="text-xs font-medium text-ink-muted">Country code</span>
              <input
                id="property-country-code"
                type="text"
                required
                minLength={2}
                maxLength={2}
                pattern="[A-Za-z]{2}"
                className={`${controlClass} uppercase`}
                value={draftCountry}
                onChange={(e) => {
                  setDraftCountry(e.target.value.toUpperCase())
                  onEdit()
                }}
              />
            </label>

            <label className="flex flex-col gap-1 text-sm" htmlFor="property-currency">
              <span className="text-xs font-medium text-ink-muted">Currency</span>
              <input
                id="property-currency"
                type="text"
                required
                minLength={3}
                maxLength={3}
                pattern="[A-Za-z]{3}"
                className={`${controlClass} uppercase`}
                value={draftCurrency}
                onChange={(e) => {
                  setDraftCurrency(e.target.value.toUpperCase())
                  onEdit()
                }}
              />
            </label>

            <label className="flex flex-col gap-1 text-sm" htmlFor="property-locale">
              <span className="text-xs font-medium text-ink-muted">Locale</span>
              <input
                id="property-locale"
                type="text"
                required
                maxLength={16}
                className={controlClass}
                value={draftLocale}
                onChange={(e) => {
                  setDraftLocale(e.target.value)
                  onEdit()
                }}
              />
            </label>

            <label className="flex flex-col gap-1 text-sm" htmlFor="property-timezone">
              <span className="text-xs font-medium text-ink-muted">Timezone</span>
              <input
                id="property-timezone"
                type="text"
                required
                maxLength={64}
                className={controlClass}
                value={draftTimezone}
                onChange={(e) => {
                  setDraftTimezone(e.target.value)
                  onEdit()
                }}
              />
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              disabled={save.isPending}
              className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
            >
              {save.isPending ? 'Saving…' : 'Save region & currency'}
            </button>

            {saved && (
              <span role="status" className="text-sm font-medium text-ok-green">
                Saved region &amp; currency.
              </span>
            )}
          </div>

          {save.isError && (
            <p
              role="alert"
              className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
            >
              {errorMessage(save.error)}
            </p>
          )}
        </form>
      )}
    </Card>
  )
}

// --- Time-Clock & Biometric Privacy -----------------------------------------

const KIOSK_AUTH_MODE_OPTIONS: readonly { value: KioskAuthMode; label: string }[] = [
  { value: 'pin', label: 'PIN (Photo-Free)' },
  { value: 'badge_nfc', label: 'NFC / Badge (Photo-Free)' },
  { value: 'photo_audit', label: 'Photo Audit (Non-Biometric)' },
  { value: 'biometric_opt_in', label: 'Biometric Opt-In' },
]

function kioskAuthModeLabel(mode: KioskAuthMode): string {
  return KIOSK_AUTH_MODE_OPTIONS.find((o) => o.value === mode)?.label ?? mode
}

function BiometricPostureBadge({ posture }: { posture: BiometricPosture }) {
  const tone =
    posture.status === 'prohibited'
      ? 'danger'
      : posture.status === 'allowed'
        ? posture.requires_written_release
          ? 'warn'
          : 'ok'
        : 'neutral'
  const label =
    posture.status === 'prohibited'
      ? 'Biometrics prohibited'
      : posture.status === 'allowed'
        ? posture.requires_written_release
          ? 'Written release required'
          : 'Biometrics allowed'
        : 'Jurisdiction posture unknown'

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <Badge tone={tone}>{label}</Badge>
      {posture.requires_cai_declaration_days > 0 && (
        <Badge tone="warn">
          {posture.requires_cai_declaration_days}-day CAI declaration required
        </Badge>
      )}
      {posture.citation && <span className="text-ink-muted">{posture.citation}</span>}
    </div>
  )
}

function TimeClockPrivacySection({
  propertyId,
  kioskAuthMode,
  biometricEnabled,
  biometricNoticeVersion,
  punchPhotoRetentionDays,
  biometricCaiDeclarationDate,
  biometricPosture,
  wageJurisdiction,
  countryCode,
  locale,
  canEdit,
  saved,
  onEdit,
  onSaved,
}: {
  propertyId: string
  kioskAuthMode: KioskAuthMode
  biometricEnabled: boolean
  biometricNoticeVersion: string | null
  punchPhotoRetentionDays: number
  biometricCaiDeclarationDate: string | null
  biometricPosture?: BiometricPosture
  wageJurisdiction?: string
  countryCode: string
  locale: string
  canEdit: boolean
  saved: boolean
  onEdit: () => void
  onSaved: () => void
}) {
  const [draftAuthMode, setDraftAuthMode] = useState<KioskAuthMode>(kioskAuthMode)
  const [draftRetentionDays, setDraftRetentionDays] = useState(String(punchPhotoRetentionDays))
  const [draftBiometricEnabled, setDraftBiometricEnabled] = useState(biometricEnabled)
  const [draftNoticeVersion, setDraftNoticeVersion] = useState(biometricNoticeVersion ?? '')
  const [draftCaiDate, setDraftCaiDate] = useState(biometricCaiDeclarationDate ?? '')

  const isProhibited = biometricPosture?.status === 'prohibited'
  const isPhotoFreeMode = draftAuthMode === 'pin' || draftAuthMode === 'badge_nfc'
  const biometricDisabled = isProhibited || isPhotoFreeMode
  const showCaiDeclaration =
    wageJurisdiction?.toUpperCase() === 'CA-QC'
    || (biometricPosture?.requires_cai_declaration_days ?? 0) > 0
    || (countryCode.toUpperCase() === 'CA' && locale.toLowerCase() === 'fr-ca')

  const save = useMutation({
    mutationFn: (body: UpdatePropertyRequest) => updateProperty(propertyId, body),
    onMutate: () => onEdit(),
    onSuccess: () => onSaved(),
  })

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    const parsedDays = Math.max(0, Number(draftRetentionDays || '0'))
    const payload: UpdatePropertyRequest = {
      kiosk_auth_mode: draftAuthMode,
      punch_photo_retention_days: parsedDays,
      biometric_enabled: biometricDisabled ? false : draftBiometricEnabled,
      biometric_notice_version: draftNoticeVersion.trim() === '' ? null : draftNoticeVersion.trim(),
      ...(showCaiDeclaration
        ? { biometric_cai_declaration_date: draftCaiDate.trim() === '' ? null : draftCaiDate.trim() }
        : {}),
    }
    save.mutate(payload)
  }

  return (
    <Card role="region" aria-label="Time-Clock and Biometric Privacy">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-ink">Time-Clock &amp; Biometric Privacy</h2>
        {biometricPosture && <BiometricPostureBadge posture={biometricPosture} />}
      </div>

      {!canEdit ? (
        <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
          <div>
            <dt className="text-xs font-medium text-ink-muted">Kiosk authentication mode</dt>
            <dd className="mt-1">
              <Badge tone="neutral">{kioskAuthModeLabel(kioskAuthMode)}</Badge>
            </dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-muted">Punch photo retention</dt>
            <dd className="mt-1 text-xs text-ink">{punchPhotoRetentionDays} days</dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-muted">Biometric matching</dt>
            <dd className="mt-1">
              <Badge tone={biometricEnabled ? 'ok' : 'neutral'}>
                {biometricEnabled ? 'Enabled' : 'Disabled'}
              </Badge>
            </dd>
          </div>
          {biometricNoticeVersion && (
            <div>
              <dt className="text-xs font-medium text-ink-muted">Biometric notice version</dt>
              <dd className="mt-1 font-mono text-xs text-ink">{biometricNoticeVersion}</dd>
            </div>
          )}
          {showCaiDeclaration && biometricCaiDeclarationDate && (
            <div>
              <dt className="text-xs font-medium text-ink-muted">CAI declaration date</dt>
              <dd className="mt-1 font-mono text-xs text-ink">{biometricCaiDeclarationDate}</dd>
            </div>
          )}
        </dl>
      ) : (
        <form className="flex flex-col gap-4" onSubmit={handleSubmit}>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1 text-sm" htmlFor="property-kiosk-auth-mode">
              <span className="text-xs font-medium text-ink-muted">Kiosk authentication mode</span>
              <select
                id="property-kiosk-auth-mode"
                className={controlClass}
                value={draftAuthMode}
                onChange={(e) => {
                  const next = e.target.value as KioskAuthMode
                  setDraftAuthMode(next)
                  if (next === 'pin' || next === 'badge_nfc') {
                    setDraftBiometricEnabled(false)
                  }
                  onEdit()
                }}
              >
                {KIOSK_AUTH_MODE_OPTIONS.map((opt) => (
                  <option
                    key={opt.value}
                    value={opt.value}
                    disabled={isProhibited && opt.value === 'biometric_opt_in'}
                  >
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1 text-sm" htmlFor="property-punch-photo-retention">
              <span className="text-xs font-medium text-ink-muted">
                Punch photo retention (days)
              </span>
              <input
                id="property-punch-photo-retention"
                type="number"
                min={0}
                max={3650}
                step={1}
                required
                className={controlClass}
                value={draftRetentionDays}
                onChange={(e) => {
                  setDraftRetentionDays(e.target.value)
                  onEdit()
                }}
              />
            </label>
          </div>

          <div className="flex flex-col gap-1.5">
            <label
              className="flex items-center gap-2 text-sm text-ink"
              htmlFor="property-biometric-enabled"
            >
              <input
                id="property-biometric-enabled"
                type="checkbox"
                checked={!biometricDisabled && draftBiometricEnabled}
                disabled={biometricDisabled}
                onChange={(e) => {
                  setDraftBiometricEnabled(e.target.checked)
                  onEdit()
                }}
              />
              <span>Enable biometric face matching</span>
            </label>
            {isProhibited && (
              <p className="text-xs text-danger-red">
                Biometric attendance matching is prohibited in this jurisdiction
                {biometricPosture?.citation ? ` (${biometricPosture.citation})` : ''}.
              </p>
            )}
            {!isProhibited && isPhotoFreeMode && (
              <p className="text-xs text-ink-muted">
                Photo-free kiosk modes never capture camera images or run biometric matching.
              </p>
            )}
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1 text-sm" htmlFor="property-biometric-notice">
              <span className="text-xs font-medium text-ink-muted">
                Biometric notice version (optional)
              </span>
              <input
                id="property-biometric-notice"
                type="text"
                maxLength={50}
                placeholder="e.g. v2026.1"
                className={controlClass}
                value={draftNoticeVersion}
                onChange={(e) => {
                  setDraftNoticeVersion(e.target.value)
                  onEdit()
                }}
              />
            </label>

            {showCaiDeclaration && (
              <label className="flex flex-col gap-1 text-sm" htmlFor="property-biometric-cai-date">
                <span className="text-xs font-medium text-ink-muted">
                  CAI declaration date (Quebec Law 25)
                </span>
                <input
                  id="property-biometric-cai-date"
                  type="date"
                  className={controlClass}
                  value={draftCaiDate}
                  onChange={(e) => {
                    setDraftCaiDate(e.target.value)
                    onEdit()
                  }}
                />
              </label>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              disabled={save.isPending}
              className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
            >
              {save.isPending ? 'Saving…' : 'Save time-clock & privacy'}
            </button>

            {saved && (
              <span role="status" className="text-sm font-medium text-ok-green">
                Saved time-clock &amp; biometric privacy settings.
              </span>
            )}
          </div>

          {save.isError && (
            <p
              role="alert"
              className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
            >
              {errorMessage(save.error)}
            </p>
          )}
        </form>
      )}
    </Card>
  )
}

// --- Room inventory -----------------------------------------------------------

function InventorySection({
  propertyId,
  propertyLabel,
  inventory,
  onSaved,
}: {
  propertyId: string
  propertyLabel: string | undefined
  inventory: { inventory_id: number; effective_date: string; total_rooms: number }[]
  onSaved: () => void
}) {
  const [effectiveDate, setEffectiveDate] = useState('')
  const [totalRooms, setTotalRooms] = useState('')

  // inventory arrives newest-first (server orders by effective_date desc). The
  // count IN FORCE today is the newest row whose effective_date is on or before
  // today — the same greatest-effective_date-<=-today rule the backend uses; a
  // future-dated row (e.g. a renovation) is NOT the current count.
  const todayIso = new Date().toLocaleDateString('en-CA') // YYYY-MM-DD, local
  const current = inventory.find((row) => row.effective_date <= todayIso)
  const earliest = inventory[inventory.length - 1]

  const add = useMutation({
    mutationFn: () =>
      setInventory(propertyId, { effective_date: effectiveDate, total_rooms: Number(totalRooms) }),
    onSuccess: () => {
      setEffectiveDate('')
      setTotalRooms('')
      onSaved()
    },
  })

  return (
    <Card role="region" aria-label="room inventory">
      <h2 className="mb-3 text-sm font-semibold text-ink">
        Room inventory{propertyLabel !== undefined ? ` — ${propertyLabel}` : ''}
      </h2>
      {current !== undefined ? (
        <p className="mb-3 text-sm text-ink">
          Current count: <span className="font-semibold">{current.total_rooms}</span> rooms,
          effective {current.effective_date}
        </p>
      ) : earliest !== undefined ? (
        <p className="mb-3 text-sm text-ink-muted">
          No count in force yet — first count of{' '}
          <span className="font-semibold">{earliest.total_rooms}</span> rooms takes effect{' '}
          {earliest.effective_date}.
        </p>
      ) : (
        <p className="mb-3 text-sm text-ink-muted">No room count on file yet — add one below.</p>
      )}

      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          add.mutate()
        }}
      >
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-ink-muted">Effective date</span>
          <input
            type="date"
            className={controlClass}
            value={effectiveDate}
            aria-label="Effective date"
            onChange={(e) => setEffectiveDate(e.target.value)}
            required
          />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-ink-muted">Total rooms</span>
          <input
            type="number"
            min={1}
            className={controlClass}
            value={totalRooms}
            aria-label="Total rooms"
            onChange={(e) => setTotalRooms(e.target.value)}
            required
          />
        </label>
        <button
          type="submit"
          disabled={add.isPending}
          className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
        >
          Add a count
        </button>
      </form>
      {add.isError && (
        <p className="mt-2 text-sm text-danger-red">Save failed: {errorMessage(add.error)}</p>
      )}

      {inventory.length > 0 && (
        <ul className="mt-4 flex flex-col gap-1 text-sm text-ink-muted">
          {inventory.map((row) => (
            <li key={row.inventory_id}>
              {row.effective_date} — {row.total_rooms} rooms
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

// --- Out-of-order rooms ---------------------------------------------------------

function OutOfOrderSection({
  propertyId,
  blocks,
  onChanged,
}: {
  propertyId: string
  blocks: {
    ooo_id: number
    start_date: string
    end_date: string
    room_count: number
    reason_code: string
    note: string | null
  }[]
  onChanged: () => void
}) {
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [roomCount, setRoomCount] = useState('')
  const [reason, setReason] = useState<(typeof OOO_REASONS)[number]>(OOO_REASONS[0])
  const [note, setNote] = useState('')

  const add = useMutation({
    mutationFn: () =>
      addOoo(propertyId, {
        start_date: startDate,
        end_date: endDate,
        room_count: Number(roomCount),
        reason_code: reason,
        note: note.trim() === '' ? null : note.trim(),
      }),
    onSuccess: () => {
      setStartDate('')
      setEndDate('')
      setRoomCount('')
      setReason(OOO_REASONS[0])
      setNote('')
      onChanged()
    },
  })

  const remove = useMutation({
    mutationFn: (oooId: number) => removeOoo(propertyId, oooId),
    onSettled: onChanged,
  })

  return (
    <Card role="region" aria-label="out of order rooms">
      <h2 className="mb-3 text-sm font-semibold text-ink">Out-of-order rooms</h2>

      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          add.mutate()
        }}
      >
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-ink-muted">Start date</span>
          <input
            type="date"
            className={controlClass}
            value={startDate}
            aria-label="Start date"
            onChange={(e) => setStartDate(e.target.value)}
            required
          />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-ink-muted">End date</span>
          <input
            type="date"
            className={controlClass}
            value={endDate}
            aria-label="End date"
            onChange={(e) => setEndDate(e.target.value)}
            required
          />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-ink-muted">Room count</span>
          <input
            type="number"
            min={1}
            className={controlClass}
            value={roomCount}
            aria-label="Room count"
            onChange={(e) => setRoomCount(e.target.value)}
            required
          />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-ink-muted">Reason</span>
          <select
            className={controlClass}
            value={reason}
            aria-label="Reason"
            onChange={(e) => setReason(e.target.value as (typeof OOO_REASONS)[number])}
          >
            {OOO_REASONS.map((r) => (
              <option key={r} value={r}>{r}</option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-sm">
          <span className="text-xs font-medium text-ink-muted">Note</span>
          <input
            className={controlClass}
            value={note}
            aria-label="Note"
            onChange={(e) => setNote(e.target.value)}
            placeholder="optional"
          />
        </label>
        <button
          type="submit"
          disabled={add.isPending}
          className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
        >
          Add block
        </button>
      </form>
      {add.isError && (
        <p className="mt-2 text-sm text-danger-red">Add failed: {errorMessage(add.error)}</p>
      )}
      {remove.isError && (
        <p className="mt-2 text-sm text-danger-red">Remove failed: {errorMessage(remove.error)}</p>
      )}

      {blocks.length > 0 && (
        <table className={`${tableClass} mt-4`} aria-label="Out of order blocks">
          <thead>
            <tr className="border-b border-line">
              <th className={headCellClass}>Start</th>
              <th className={headCellClass}>End</th>
              <th className={headCellClass}>Rooms</th>
              <th className={headCellClass}>Reason</th>
              <th className={headCellClass}>Note</th>
              <th className={headCellClass}></th>
            </tr>
          </thead>
          <tbody>
            {blocks.map((b) => (
              <tr key={b.ooo_id} className="border-b border-line last:border-0">
                <td className={cellClass}>{b.start_date}</td>
                <td className={cellClass}>{b.end_date}</td>
                <td className={cellClass}>{b.room_count}</td>
                <td className={cellClass}>{b.reason_code}</td>
                <td className={cellClass}>{b.note ?? '—'}</td>
                <td className={cellClass}>
                  <button
                    type="button"
                    disabled={remove.isPending}
                    onClick={() => remove.mutate(b.ooo_id)}
                    className="rounded-control border border-line px-2 py-1 text-xs text-danger-red hover:bg-surface-sunken disabled:opacity-50"
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

// --- Fiscal calendar -----------------------------------------------------------

const FISCAL_MONTHS = Array.from({ length: 12 }, (_, i) => i + 1)
const WEEKDAYS: { value: number; label: string }[] = [
  { value: 0, label: 'Monday' },
  { value: 1, label: 'Tuesday' },
  { value: 2, label: 'Wednesday' },
  { value: 3, label: 'Thursday' },
  { value: 4, label: 'Friday' },
  { value: 5, label: 'Saturday' },
  { value: 6, label: 'Sunday' },
]

function FiscalCalendarSection({
  propertyId,
  fiscalCalendar,
  onSaved,
}: {
  propertyId: string
  fiscalCalendar: FiscalConfig | null
  onSaved: () => void
}) {
  const [calendarType, setCalendarType] = useState<'calendar_month' | '445'>('calendar_month')
  const [fyStartMonth, setFyStartMonth] = useState(1)
  const [weekStartWeekday, setWeekStartWeekday] = useState(6)
  const [initialized, setInitialized] = useState(false)
  const [previewYear, setPreviewYear] = useState(() => new Date().getFullYear())

  // Sync local form state from the loaded config exactly once — after that
  // the form is the user's draft, not a mirror of the server.
  useEffect(() => {
    if (initialized) return
    if (fiscalCalendar !== null) {
      setCalendarType(fiscalCalendar.calendar_type)
      setFyStartMonth(fiscalCalendar.fiscal_year_start_month)
      setWeekStartWeekday(fiscalCalendar.week_start_weekday ?? 6)
    }
    setInitialized(true)
  }, [fiscalCalendar, initialized])

  const save = useMutation({
    mutationFn: () =>
      setFiscalCalendar(propertyId, {
        calendar_type: calendarType,
        fiscal_year_start_month: fyStartMonth,
        week_start_weekday: calendarType === '445' ? weekStartWeekday : null,
      }),
    onSuccess: onSaved,
  })

  const periods = useQuery({
    queryKey: ['fiscal-periods', propertyId, previewYear],
    queryFn: () => getFiscalPeriods(propertyId, previewYear),
    enabled: fiscalCalendar !== null,
  })

  return (
    <Card role="region" aria-label="fiscal calendar">
      <h2 className="mb-3 text-sm font-semibold text-ink">Fiscal calendar</h2>

      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate()
        }}
      >
        <fieldset className="flex flex-wrap items-center gap-4">
          <legend className="mb-1 text-xs font-medium text-ink-muted">Calendar type</legend>
          <label className="flex items-center gap-1.5 text-sm text-ink">
            <input
              type="radio"
              name="calendar_type"
              value="calendar_month"
              aria-label="Calendar month"
              checked={calendarType === 'calendar_month'}
              onChange={() => setCalendarType('calendar_month')}
            />
            Calendar month
          </label>
          <label className="flex items-center gap-1.5 text-sm text-ink">
            <input
              type="radio"
              name="calendar_type"
              value="445"
              aria-label="4-4-5"
              checked={calendarType === '445'}
              onChange={() => setCalendarType('445')}
            />
            4-4-5
          </label>
        </fieldset>

        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs font-medium text-ink-muted">Fiscal year starts</span>
            <select
              className={controlClass}
              value={fyStartMonth}
              aria-label="Fiscal year start month"
              onChange={(e) => setFyStartMonth(Number(e.target.value))}
            >
              {FISCAL_MONTHS.map((m) => (
                <option key={m} value={m}>{m}</option>
              ))}
            </select>
          </label>

          {calendarType === '445' && (
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-xs font-medium text-ink-muted">Week start weekday</span>
              <select
                className={controlClass}
                value={weekStartWeekday}
                aria-label="Week start weekday"
                onChange={(e) => setWeekStartWeekday(Number(e.target.value))}
              >
                {WEEKDAYS.map((w) => (
                  <option key={w.value} value={w.value}>{w.label}</option>
                ))}
              </select>
            </label>
          )}

          <button
            type="submit"
            disabled={save.isPending}
            className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
          >
            Save fiscal calendar
          </button>
        </div>
      </form>
      {save.isError && (
        <p className="mt-2 text-sm text-danger-red">Save failed: {errorMessage(save.error)}</p>
      )}

      {fiscalCalendar !== null && (
        <div className="mt-4 border-t border-line pt-4">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs font-medium text-ink-muted">Preview fiscal year</span>
            <input
              type="number"
              className={`${controlClass} w-28`}
              value={previewYear}
              aria-label="Preview fiscal year"
              onChange={(e) => setPreviewYear(Number(e.target.value))}
            />
          </label>
          {periods.data && (
            <ul className="mt-2 flex flex-col gap-1 text-xs text-ink-muted">
              {periods.data.periods.map((p) => (
                <li key={p.key}>
                  {p.key}: {p.start} – {p.end}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Card>
  )
}

// --- Demand feed property reference -----------------------------------------

function CrmRefSection({
  propertyId,
  crmRef,
  onSaved,
}: {
  propertyId: string
  crmRef: string | null
  onSaved: () => void
}) {
  const [draft, setDraft] = useState(crmRef ?? '')

  const save = useMutation({
    mutationFn: (value: string | null) => setCrmRef(propertyId, value),
    onSuccess: onSaved,
  })

  return (
    <Card>
      <h2 className="font-display text-lg font-medium text-ink">Demand feed property reference</h2>
      <p className="mt-1 text-sm text-ink-muted">
        The property identifier Delphi or Tripleseat knows this hotel by. Required before
        connecting a demand feed on Integrations.
      </p>

      <form
        className="mt-4 flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          save.mutate(draft.trim() || null)
        }}
      >
        <label className="flex flex-col gap-1 text-sm" htmlFor="property-crm-ref">
          <span className="text-xs font-medium text-ink-muted">CRM property reference</span>
          <input
            id="property-crm-ref"
            type="text"
            maxLength={100}
            placeholder="e.g. DELPHI-HISJ"
            className={`${controlClass} w-64`}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
        </label>

        <button
          type="submit"
          disabled={save.isPending}
          className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
        >
          Save reference
        </button>

        {crmRef !== null && (
          <button
            type="button"
            disabled={save.isPending}
            onClick={() => save.mutate(null)}
            className={`${controlClass} text-ink-muted`}
          >
            Clear
          </button>
        )}
      </form>

      {save.isError && (
        <p className="mt-2 text-sm text-danger-red">Save failed: {errorMessage(save.error)}</p>
      )}
    </Card>
  )
}

// --- Direct Cloud PMS API connector (Phase 1C) -------------------------------

function PmsConnectorSection({
  propertyId,
  canManage,
  canSync,
}: {
  propertyId: string
  canManage: boolean
  canSync: boolean
}) {
  const qc = useQueryClient()
  const [providerChoice, setProviderChoice] = useState<PmsApiProvider>('mews')
  const [accessToken, setAccessToken] = useState('')
  const [externalPropertyId, setExternalPropertyId] = useState('')
  const [apiBaseUrl, setApiBaseUrl] = useState('')
  const [showDirectToken, setShowDirectToken] = useState(false)
  const [editingCredentials, setEditingCredentials] = useState(false)
  const [confirmingDisconnect, setConfirmingDisconnect] = useState(false)
  const [businessDate, setBusinessDate] = useState<string>(() => yesterdayIso())
  const [lastSyncResult, setLastSyncResult] = useState<PmsSyncResult | null>(null)

  const connQuery = useQuery({
    queryKey: ['property-pms-connection', propertyId],
    queryFn: () => getPropertyPmsConnection(propertyId),
  })

  const saveMutation = useMutation({
    mutationFn: (body: SavePmsConnectionRequest) => savePropertyPmsConnection(propertyId, body),
    onSuccess: () => {
      setAccessToken('')
      setExternalPropertyId('')
      setApiBaseUrl('')
      setEditingCredentials(false)
      setShowDirectToken(false)
      void qc.invalidateQueries({ queryKey: ['property-pms-connection', propertyId] })
      void qc.invalidateQueries({ queryKey: ['pms-connections'] })
    },
  })

  const oauthMutation = useMutation({
    mutationFn: (provider: 'cloudbeds' | 'apaleo') =>
      provider === 'cloudbeds'
        ? getCloudbedsAuthorizeUrl(propertyId)
        : getPmsAuthorizeUrl(propertyId, provider),
    onSuccess: (res) => {
      window.location.assign(res.url)
    },
  })

  const syncMutation = useMutation({
    mutationFn: () => syncPropertyPms(propertyId, businessDate.trim() || undefined),
    onSuccess: (res) => {
      setLastSyncResult(res)
      void qc.invalidateQueries({ queryKey: ['property-pms-connection', propertyId] })
      void qc.invalidateQueries({ queryKey: ['pms-connections'] })
    },
  })

  const disconnectMutation = useMutation({
    mutationFn: () => deletePropertyPmsConnection(propertyId),
    onSuccess: () => {
      setConfirmingDisconnect(false)
      setEditingCredentials(false)
      setLastSyncResult(null)
      void qc.invalidateQueries({ queryKey: ['property-pms-connection', propertyId] })
      void qc.invalidateQueries({ queryKey: ['pms-connections'] })
    },
  })

  const connection = connQuery.data?.connection ?? null

  function handleDirectSubmit(e: React.FormEvent) {
    e.preventDefault()
    if (accessToken.trim() === '') return
    const payload: SavePmsConnectionRequest = {
      provider: providerChoice,
      access_token: accessToken.trim(),
      ...(externalPropertyId.trim() !== ''
        ? { external_property_id: externalPropertyId.trim() }
        : {}),
      ...(apiBaseUrl.trim() !== '' ? { api_base_url: apiBaseUrl.trim() } : {}),
    }
    saveMutation.mutate(payload)
  }

  return (
    <Card role="region" aria-label="Direct Cloud PMS API connector">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-sm font-semibold text-ink">Direct Cloud PMS API connector</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Pull daily revenue, taxes, settlements, and KPIs directly from Mews, Cloudbeds, or
            Apaleo into the USALI ledger without manual file exports.
          </p>
        </div>
        {connection !== null && (
          <Badge tone="ok">{pmsProviderLabel(connection.provider)}</Badge>
        )}
      </div>

      {connQuery.isPending && <p className="text-sm text-ink-muted">Loading PMS connection…</p>}

      {connQuery.isError && (
        <p role="alert" className="text-sm text-danger-red">
          Failed to load PMS connection: {errorMessage(connQuery.error)}
        </p>
      )}

      {!connQuery.isPending && !connQuery.isError && connection !== null && (
        <div className="flex flex-col gap-4">
          <dl className="grid grid-cols-1 gap-3 text-sm sm:grid-cols-3">
            <div>
              <dt className="text-xs font-medium text-ink-muted">Provider</dt>
              <dd className="mt-1 flex flex-wrap items-center gap-1.5">
                <Badge tone="ok">{pmsProviderLabel(connection.provider)}</Badge>
                {connection.external_property_id && (
                  <span className="font-mono text-xs text-ink-muted">
                    {connection.external_property_id}
                  </span>
                )}
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium text-ink-muted">Credentials</dt>
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-ink">
                {connection.has_access_token && (
                  <Badge tone="neutral">Access token stored</Badge>
                )}
                {connection.has_refresh_token && (
                  <Badge tone="neutral">OAuth refresh token stored</Badge>
                )}
              </dd>
            </div>
            <div>
              <dt className="text-xs font-medium text-ink-muted">Last sync</dt>
              <dd className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-ink">
                {connection.last_synced_at ? (
                  <>
                    <span>{connection.last_sync_business_date ?? '—'}</span>
                    <span className="text-ink-muted">({connection.last_synced_at})</span>
                    {connection.last_sync_status && (
                      <Badge tone={connection.last_sync_status === 'ok' ? 'ok' : 'danger'}>
                        {connection.last_sync_status}
                      </Badge>
                    )}
                  </>
                ) : (
                  <span className="text-ink-muted">Not synced yet</span>
                )}
              </dd>
            </div>
          </dl>

          {connection.last_sync_error && (
            <p
              role="alert"
              className="rounded-control bg-danger-red-soft px-3 py-2 text-xs text-danger-red"
            >
              Last sync error: {connection.last_sync_error}
            </p>
          )}

          {canSync && (
            <div className="flex flex-wrap items-end gap-3 border-t border-line pt-3">
              <label className="flex flex-col gap-1 text-sm" htmlFor="pms-sync-business-date">
                <span className="text-xs font-medium text-ink-muted">Business date</span>
                <input
                  id="pms-sync-business-date"
                  type="date"
                  className={controlClass}
                  value={businessDate}
                  onChange={(e) => setBusinessDate(e.target.value)}
                />
              </label>
              <button
                type="button"
                disabled={syncMutation.isPending}
                onClick={() => syncMutation.mutate()}
                className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
              >
                {syncMutation.isPending ? 'Syncing…' : 'Sync Night Audit'}
              </button>
            </div>
          )}

          {lastSyncResult !== null && (
            <p
              role="status"
              className="rounded-control border border-ok-green/25 bg-ok-green-soft px-3 py-2 text-sm text-ok-green"
            >
              Synced {lastSyncResult.business_date}: {lastSyncResult.financial_rows} financial
              rows, {lastSyncResult.statistic_rows} KPIs, {lastSyncResult.promoted_facts} facts
              promoted
              {lastSyncResult.mapping_exceptions > 0
                ? `, ${lastSyncResult.mapping_exceptions} mapping exceptions`
                : ''}
              {lastSyncResult.idempotent_replay ? ' (already up to date)' : ''}.
            </p>
          )}

          {syncMutation.isError && (
            <p
              role="alert"
              className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
            >
              Sync failed: {errorMessage(syncMutation.error)}
            </p>
          )}

          {canManage && (
            <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
              <button
                type="button"
                onClick={() => {
                  setProviderChoice(connection.provider)
                  setEditingCredentials((prev) => !prev)
                }}
                className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken"
              >
                {editingCredentials ? 'Cancel update' : 'Update credentials'}
              </button>

              {confirmingDisconnect ? (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs text-ink">
                    Disconnect {pmsProviderLabel(connection.provider)} for {propertyId}?
                  </span>
                  <button
                    type="button"
                    disabled={disconnectMutation.isPending}
                    onClick={() => disconnectMutation.mutate()}
                    className="rounded-control border border-danger-red/40 bg-danger-red-soft px-2.5 py-1 text-xs font-medium text-danger-red disabled:opacity-50"
                  >
                    {disconnectMutation.isPending ? 'Disconnecting…' : 'Confirm disconnect'}
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmingDisconnect(false)}
                    className="rounded-control border border-line px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-sunken"
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => setConfirmingDisconnect(true)}
                  className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-danger-red hover:bg-surface-sunken"
                >
                  Disconnect
                </button>
              )}
            </div>
          )}

          {disconnectMutation.isError && (
            <p
              role="alert"
              className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
            >
              Disconnect failed: {errorMessage(disconnectMutation.error)}
            </p>
          )}
        </div>
      )}

      {!connQuery.isPending && !connQuery.isError && (connection === null || editingCredentials) && (
        <div className={connection !== null ? 'mt-4 border-t border-line pt-4' : ''}>
          {!canManage ? (
            <p className="text-sm text-ink-muted">
              No direct Cloud PMS API connection configured. Ask an organization admin to connect
              Mews, Cloudbeds, or Apaleo.
            </p>
          ) : (
            <div className="flex flex-col gap-4">
              <label className="flex flex-col gap-1 text-sm" htmlFor="pms-api-provider">
                <span className="text-xs font-medium text-ink-muted">Cloud PMS provider</span>
                <select
                  id="pms-api-provider"
                  className={`${controlClass} w-64`}
                  value={providerChoice}
                  onChange={(e) => {
                    setProviderChoice(e.target.value as PmsApiProvider)
                    setShowDirectToken(false)
                    saveMutation.reset()
                    oauthMutation.reset()
                  }}
                >
                  <option value="mews">Mews Connector API</option>
                  <option value="cloudbeds">Cloudbeds REST API</option>
                  <option value="apaleo">Apaleo Open API</option>
                </select>
              </label>

              {providerChoice === 'mews' ? (
                <form className="flex flex-col gap-3" onSubmit={handleDirectSubmit}>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    <label className="flex flex-col gap-1 text-sm" htmlFor="pms-mews-access-token">
                      <span className="text-xs font-medium text-ink-muted">Access token</span>
                      <input
                        id="pms-mews-access-token"
                        type="password"
                        required
                        autoComplete="off"
                        className={controlClass}
                        value={accessToken}
                        onChange={(e) => setAccessToken(e.target.value)}
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-sm" htmlFor="pms-mews-external-id">
                      <span className="text-xs font-medium text-ink-muted">
                        Enterprise ID (optional)
                      </span>
                      <input
                        id="pms-mews-external-id"
                        type="text"
                        placeholder="Auto-detected on verify"
                        className={controlClass}
                        value={externalPropertyId}
                        onChange={(e) => setExternalPropertyId(e.target.value)}
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-sm" htmlFor="pms-mews-base-url">
                      <span className="text-xs font-medium text-ink-muted">
                        API base URL (optional)
                      </span>
                      <input
                        id="pms-mews-base-url"
                        type="url"
                        placeholder="https://api.mews.com"
                        className={controlClass}
                        value={apiBaseUrl}
                        onChange={(e) => setApiBaseUrl(e.target.value)}
                      />
                    </label>
                  </div>
                  <div>
                    <button
                      type="submit"
                      disabled={saveMutation.isPending || accessToken.trim() === ''}
                      className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
                    >
                      {saveMutation.isPending ? 'Verifying…' : 'Verify & Connect'}
                    </button>
                  </div>
                </form>
              ) : (
                <div className="flex flex-col gap-3">
                  <div className="flex flex-wrap items-center gap-3">
                    <button
                      type="button"
                      disabled={oauthMutation.isPending}
                      onClick={() => oauthMutation.mutate(providerChoice)}
                      className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
                    >
                      {oauthMutation.isPending
                        ? 'Redirecting…'
                        : providerChoice === 'apaleo'
                          ? 'Connect Apaleo (OAuth)'
                          : 'Connect Cloudbeds (OAuth)'}
                    </button>
                    <button
                      type="button"
                      onClick={() => setShowDirectToken((prev) => !prev)}
                      className="rounded-control border border-line px-3 py-2 text-xs font-medium text-ink hover:bg-surface-sunken"
                    >
                      {providerChoice === 'apaleo'
                        ? showDirectToken
                          ? 'Hide direct Bearer token form'
                          : 'Use direct Bearer token instead'
                        : showDirectToken
                          ? 'Hide direct API token form'
                          : 'Use direct API token instead'}
                    </button>
                  </div>

                  {oauthMutation.isError && (
                    <p
                      role="alert"
                      className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
                    >
                      {errorMessage(oauthMutation.error)}
                    </p>
                  )}

                  {showDirectToken && (
                    <form
                      className="flex flex-col gap-3 border-t border-line pt-3"
                      onSubmit={handleDirectSubmit}
                    >
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                        <label
                          className="flex flex-col gap-1 text-sm"
                          htmlFor={`pms-${providerChoice}-access-token`}
                        >
                          <span className="text-xs font-medium text-ink-muted">
                            {providerChoice === 'apaleo' ? 'Bearer token' : 'API token'}
                          </span>
                          <input
                            id={`pms-${providerChoice}-access-token`}
                            type="password"
                            required
                            autoComplete="off"
                            className={controlClass}
                            value={accessToken}
                            onChange={(e) => setAccessToken(e.target.value)}
                          />
                        </label>
                        <label
                          className="flex flex-col gap-1 text-sm"
                          htmlFor={`pms-${providerChoice}-external-id`}
                        >
                          <span className="text-xs font-medium text-ink-muted">
                            Property ID (optional)
                          </span>
                          <input
                            id={`pms-${providerChoice}-external-id`}
                            type="text"
                            placeholder={
                              providerChoice === 'apaleo'
                                ? 'e.g. BER (auto-detected if omitted)'
                                : 'Auto-detected on verify'
                            }
                            className={controlClass}
                            value={externalPropertyId}
                            onChange={(e) => setExternalPropertyId(e.target.value)}
                          />
                        </label>
                        <label
                          className="flex flex-col gap-1 text-sm"
                          htmlFor={`pms-${providerChoice}-base-url`}
                        >
                          <span className="text-xs font-medium text-ink-muted">
                            API base URL (optional)
                          </span>
                          <input
                            id={`pms-${providerChoice}-base-url`}
                            type="url"
                            placeholder={
                              providerChoice === 'apaleo'
                                ? 'https://api.apaleo.com'
                                : 'https://api.cloudbeds.com/api/v1.2'
                            }
                            className={controlClass}
                            value={apiBaseUrl}
                            onChange={(e) => setApiBaseUrl(e.target.value)}
                          />
                        </label>
                      </div>
                      <div>
                        <button
                          type="submit"
                          disabled={saveMutation.isPending || accessToken.trim() === ''}
                          className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
                        >
                          {saveMutation.isPending ? 'Verifying…' : 'Verify & Connect'}
                        </button>
                      </div>
                    </form>
                  )}
                </div>
              )}

              {saveMutation.isError && (
                <p
                  role="alert"
                  className="rounded-control bg-danger-red-soft px-3 py-2 text-sm text-danger-red"
                >
                  {errorMessage(saveMutation.error)}
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </Card>
  )
}

