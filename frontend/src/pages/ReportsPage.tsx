// CPA monthly pack page: property + month picker (state in the URL search
// params), then the three pack sections — Sales (TOR emphasized), Taxes
// (with the room-revenue base), and A/R balances. The A/R "opening" column is
// labeled "First reported": it is the earliest balance reported IN the month,
// not the prior month's close (see ArLine in api/types.ts). "Download JSON"
// saves the exact API payload; CSV export deliberately stays a CLI concern
// (`usali cpa-pack --format csv`) — noted in the page footer.

import { useState } from 'react'
import { skipToken, useQuery } from '@tanstack/react-query'
import { getRouteApi } from '@tanstack/react-router'

import {
  downloadReportingPacket,
  getCpaPack,
  getReportingPacketJson,
} from '../api/client'
import type {
  ArReport,
  CpaPack,
  PacketSection,
  ReportingPacketPayload,
  SalesReport,
  TaxReport,
} from '../api/types'
import MonthPickerBar from '../components/MonthPickerBar'
import {
  amountCellClass,
  amountHeadClass,
  Card,
  cellClass,
  headCellClass,
  PageHeader,
  sectionHeadClass,
  tableClass,
} from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'
import { fmtMoney } from '../lib/format'
import type { PropertyMonthSearch } from '../router'

// getRouteApi avoids the router.tsx <-> ReportsPage.tsx circular value import.
const routeApi = getRouteApi('/reports')

export default function ReportsPage() {
  const search = routeApi.useSearch()
  const navigate = routeApi.useNavigate()

  function updateSearch(patch: Partial<PropertyMonthSearch>) {
    void navigate({ search: (prev) => ({ ...prev, ...patch }), replace: true })
  }

  // Property is GLOBAL (top-bar selector); only the month is page state.
  const { property, selected } = useGlobalProperty()

  const params =
    property !== undefined && search.month !== undefined
      ? { property, month: search.month }
      : null

  const packQuery = useQuery({
    queryKey: ['cpa-pack', property, search.month],
    // skipToken disables the query until the picker state is complete.
    queryFn: params === null ? skipToken : () => getCpaPack(params.property, params.month),
  })

  return (
    <div className="space-y-4">
      <PageHeader
        title="CPA Monthly Pack"
        actions={packQuery.data !== undefined ? <DownloadJsonButton pack={packQuery.data} /> : undefined}
      />

      <Card>
        <MonthPickerBar
          selected={selected}
          month={search.month}
          onMonthChange={(month) => updateSearch({ month: month === '' ? undefined : month })}
        />
      </Card>

      {params === null ? (
        <Card className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-sm font-medium text-ink">Pick a month to view the pack.</p>
            {selected !== undefined && (
              <p className="mt-0.5 text-xs text-ink-muted">
                {selected.first_date !== null && selected.last_date !== null
                  ? `Available for ${selected.property_id}: ${selected.first_date.slice(0, 7)} to ${selected.last_date.slice(0, 7)}.`
                  : `No night-audit data uploaded yet for ${selected.property_id}.`}
              </p>
            )}
          </div>
          {selected !== undefined && selected.last_date !== null && (
            <button
              type="button"
              onClick={() => updateSearch({ month: selected.last_date!.slice(0, 7) })}
              className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-semibold text-accent-contrast transition-opacity hover:opacity-90"
            >
              Load latest ({selected.last_date.slice(0, 7)})
            </button>
          )}
        </Card>
      ) : (
        <>
          {packQuery.isPending && <p className="text-sm text-ink-muted">Loading pack…</p>}
          {packQuery.isError && (
            <p className="text-sm text-danger-red">
              Failed to load pack: {errorMessage(packQuery.error)}
            </p>
          )}
          {packQuery.data !== undefined && <PackView pack={packQuery.data} />}
        </>
      )}

      <p className="text-xs text-ink-muted">
        Need CSV? Export from the CLI: <code>usali cpa-pack --format csv --out DIR</code>. CSV
        stays a CLI concern by design — this page serves the on-screen review and the JSON
        download.
      </p>

      {property !== undefined && (
        <ReportingPacketCard
          key={`${property}:${search.month ?? ''}`}
          propertyId={property}
          defaultFrom={
            search.month !== undefined
              ? `${search.month}-01`
              : (selected?.first_date ?? '')
          }
          defaultTo={
            search.month !== undefined
              ? lastDayOfMonth(search.month)
              : (selected?.last_date ?? '')
          }
        />
      )}
    </div>
  )
}

function lastDayOfMonth(ym: string): string {
  const [yStr, mStr] = ym.split('-')
  const y = Number(yStr)
  const m = Number(mStr)
  if (!Number.isFinite(y) || !Number.isFinite(m)) return ''
  const last = new Date(Date.UTC(y, m, 0))
  return last.toISOString().slice(0, 10)
}

const ALL_PACKET_SECTIONS: Array<{ key: PacketSection; label: string }> = [
  { key: 'executive_summary', label: 'Executive Summary' },
  { key: 'operating_statement', label: 'Operating Statement' },
  { key: 'statistics', label: 'Operating Statistics' },
  { key: 'variance', label: 'Budget Variance' },
  { key: 'ar_ap', label: 'AR & AP Aging' },
  { key: 'open_items', label: 'Open Items' },
]

function ReportingPacketCard({
  propertyId,
  defaultFrom,
  defaultTo,
}: {
  propertyId: string
  defaultFrom: string
  defaultTo: string
}) {
  const [fromDate, setFromDate] = useState(defaultFrom)
  const [toDate, setToDate] = useState(defaultTo)
  const [selectedSections, setSelectedSections] = useState<PacketSection[]>(
    ALL_PACKET_SECTIONS.map((s) => s.key),
  )
  const [busyFormat, setBusyFormat] = useState<string | null>(null)
  const [exportError, setExportError] = useState<string | null>(null)
  const [preview, setPreview] = useState<ReportingPacketPayload | null>(null)

  const canExport =
    fromDate !== '' && toDate !== '' && fromDate <= toDate && selectedSections.length > 0

  function toggleSection(sec: PacketSection) {
    setSelectedSections((prev) =>
      prev.includes(sec) ? prev.filter((x) => x !== sec) : [...prev, sec],
    )
  }

  async function handleExport(fmt: 'xlsx' | 'pdf' | 'docx') {
    if (!canExport) return
    setExportError(null)
    setBusyFormat(fmt)
    try {
      const blob = await downloadReportingPacket({
        property_id: propertyId,
        from_date: fromDate,
        to_date: toDate,
        format: fmt,
        sections: selectedSections,
      })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `reporting-packet-${propertyId}-${fromDate}-${toDate}.${fmt}`
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 0)
    } catch (err) {
      setExportError(errorMessage(err))
    } finally {
      setBusyFormat(null)
    }
  }

  async function handlePreview() {
    if (!canExport) return
    setExportError(null)
    setBusyFormat('json')
    try {
      const data = await getReportingPacketJson({
        property_id: propertyId,
        from_date: fromDate,
        to_date: toDate,
        sections: selectedSections,
      })
      setPreview(data)
    } catch (err) {
      setExportError(errorMessage(err))
    } finally {
      setBusyFormat(null)
    }
  }

  return (
    <Card role="region" aria-label="Reporting packet export">
      <div className="mb-3">
        <h2 className={sectionHeadClass}>Reporting packet export (Word, PDF, Excel)</h2>
        <p className="mt-1 text-xs text-ink-muted">
          Export a lender- and CPA-ready packet for {propertyId}. Figures come directly from the
          platform&apos;s live engines and match on-screen reports verbatim.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>From date</span>
          <input
            type="date"
            aria-label="Packet from date"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>To date</span>
          <input
            type="date"
            aria-label="Packet to date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>
      </div>

      <fieldset className="mt-3">
        <legend className="mb-1.5 text-xs font-medium text-ink-muted">Included sections</legend>
        <div className="flex flex-wrap gap-3">
          {ALL_PACKET_SECTIONS.map((s) => (
            <label key={s.key} className="flex items-center gap-1.5 text-xs text-ink">
              <input
                type="checkbox"
                checked={selectedSections.includes(s.key)}
                onChange={() => toggleSection(s.key)}
              />
              {s.label}
            </label>
          ))}
        </div>
      </fieldset>

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handleExport('xlsx')}
          className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {busyFormat === 'xlsx' ? 'Exporting Excel…' : 'Export Excel (.xlsx)'}
        </button>
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handleExport('pdf')}
          className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {busyFormat === 'pdf' ? 'Exporting PDF…' : 'Export PDF (.pdf)'}
        </button>
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handleExport('docx')}
          className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {busyFormat === 'docx' ? 'Exporting Word…' : 'Export Word (.docx)'}
        </button>
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handlePreview()}
          className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-40"
        >
          {busyFormat === 'json' ? 'Loading…' : 'Preview summary'}
        </button>
      </div>

      {exportError !== null && (
        <p className="mt-2 text-xs text-danger-red">{exportError}</p>
      )}

      {preview !== null && preview.executive_summary !== undefined && (
        <div className="mt-4 rounded-control border border-line bg-surface p-3 text-xs text-ink">
          <div className="mb-1.5 font-semibold uppercase tracking-wide text-ink-muted">
            Executive summary preview ({preview.from_date} → {preview.to_date})
          </div>
          <ul className="list-disc space-y-1 pl-4">
            {preview.executive_summary.map((line, idx) => (
              <li key={idx}>{line}</li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  )
}

function DownloadJsonButton({ pack }: { pack: CpaPack }) {
  function download() {
    const blob = new Blob([JSON.stringify(pack, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `cpa-pack-${pack.property_id}-${pack.month}.json`
    // In the DOM for the click (some browsers ignore detached-anchor clicks);
    // revocation deferred so the download can start before the URL dies.
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }

  return (
    // Primary action. text-accent-contrast, NOT text-white: the dark-mode
    // accent is indigo-400, where white text fails AA — the contrast token is
    // white in light mode and flips to near-black in dark mode.
    <button
      type="button"
      onClick={download}
      className="rounded-control bg-accent px-3 py-1.5 text-sm font-medium text-accent-contrast hover:opacity-90"
    >
      Download JSON
    </button>
  )
}

// --- Presentational sections ---------------------------------------------------

function PackView({ pack }: { pack: CpaPack }) {
  return (
    <div className="max-w-4xl space-y-4">
      <p className="text-sm text-ink-muted">
        Property: {pack.property_id} · PMS source: {pack.pms_source} · Month: {pack.month}
      </p>
      <SalesSection sales={pack.sales} />
      <TaxSection taxes={pack.taxes} />
      <ArSection ar={pack.ar} />
    </div>
  )
}

function SalesSection({ sales }: { sales: SalesReport }) {
  // Card spreads rest props onto its div, so role="region" + aria-label keep
  // the landmark the tests locate via getByRole('region', { name: 'Sales' }).
  return (
    <Card role="region" aria-label="Sales">
      <h2 className={sectionHeadClass}>SALES</h2>
      {sales.lines.length === 0 ? (
        <p className="mt-2 text-sm text-ink-muted">No sales lines this month.</p>
      ) : (
        <table className={`mt-2 ${tableClass}`}>
          <thead>
            <tr className="border-b border-line">
              <th className={headCellClass}>Sub-category</th>
              <th className={headCellClass}>Line item</th>
              <th className={amountHeadClass}>MTD amount</th>
              <th className={amountHeadClass}>Days</th>
            </tr>
          </thead>
          <tbody>
            {sales.lines.map((line) => (
              <tr
                key={`${line.major}|${line.sub_category}|${line.line_item}`}
                className="border-b border-line last:border-0"
              >
                <td className={cellClass}>{line.sub_category}</td>
                <td className={cellClass}>{line.line_item}</td>
                <td className={amountCellClass}>{fmtMoney(line.mtd_amount)}</td>
                <td className={amountCellClass}>{line.day_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {/* Same emphasized TOR bar as Statement — bg-ink/text-surface-raised
          inverts naturally in dark mode via the token remap. */}
      <div className="mt-3 flex items-center justify-between rounded-control bg-ink px-3 py-2 text-base font-bold text-surface-raised">
        <span>TOTAL OPERATING REVENUE</span>
        <span className="tabular-nums">{fmtMoney(sales.total_operating_revenue)}</span>
      </div>
    </Card>
  )
}

function TaxSection({ taxes }: { taxes: TaxReport }) {
  return (
    <Card role="region" aria-label="Taxes">
      <h2 className={sectionHeadClass}>TAXES COLLECTED (PASS-THROUGH)</h2>
      {taxes.lines.length === 0 ? (
        <p className="mt-2 text-sm text-ink-muted">No tax lines this month.</p>
      ) : (
        <table className={`mt-2 ${tableClass}`}>
          <thead>
            <tr className="border-b border-line">
              <th className={headCellClass}>Line item</th>
              <th className={headCellClass}>GL account</th>
              <th className={amountHeadClass}>MTD amount</th>
            </tr>
          </thead>
          <tbody>
            {taxes.lines.map((line) => (
              <tr key={line.line_item} className="border-b border-line last:border-0">
                <td className={cellClass}>{line.line_item}</td>
                <td className={`${cellClass} tabular-nums`}>{line.gl_account_code ?? '—'}</td>
                <td className={amountCellClass}>{fmtMoney(line.mtd_amount)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="border-t border-line-strong font-semibold">
              <td colSpan={2} className={cellClass}>
                Total taxes collected
              </td>
              <td className={amountCellClass}>{fmtMoney(taxes.taxes_total)}</td>
            </tr>
          </tfoot>
        </table>
      )}
      <p className="mt-2 text-sm text-ink-muted">
        Room revenue base:{' '}
        <span className="tabular-nums text-ink">{fmtMoney(taxes.room_revenue_base)}</span>
      </p>
    </Card>
  )
}

function ArSection({ ar }: { ar: ArReport }) {
  return (
    <Card role="region" aria-label="Accounts receivable">
      <h2 className={sectionHeadClass}>A/R LEDGER BALANCES</h2>
      {ar.balances.length === 0 ? (
        <p className="mt-2 text-sm text-ink-muted">No A/R balances this month.</p>
      ) : (
        <table className={`mt-2 ${tableClass}`}>
          <thead>
            <tr className="border-b border-line">
              <th className={headCellClass}>Ledger</th>
              <th className={headCellClass}>Name</th>
              <th className={amountHeadClass}>First reported balance *</th>
              <th className={amountHeadClass}>Closing balance</th>
              <th className={amountHeadClass}>Movement</th>
            </tr>
          </thead>
          <tbody>
            {ar.balances.map((line) => (
              <tr key={line.ledger_code} className="border-b border-line last:border-0">
                <td className={`${cellClass} tabular-nums`}>{line.ledger_code}</td>
                <td className={cellClass}>{line.ledger_name}</td>
                <td className={amountCellClass}>{fmtMoney(line.opening_balance)}</td>
                <td className={amountCellClass}>{fmtMoney(line.closing_balance)}</td>
                <td className={amountCellClass}>{fmtMoney(line.movement)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="mt-2 text-xs text-ink-muted">
        * “First reported” is the earliest balance reported within the month — after an ingestion
        gap it is NOT the prior month's close.
      </p>
    </Card>
  )
}
