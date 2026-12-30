import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'

import { Badge, Card, PageHeader, controlClass } from '../components/ui'
import StrSummaryStrip from '../components/StrSummaryStrip'
import { getNightAudit, ApiError, getPerformance } from '../api/client'
import type { PerformanceResponse } from '../api/types'
import { useGlobalProperty } from '../lib/propertyContext'
import { usePropertyFormat } from '../lib/usePropertyFormat'
import { errorMessage } from '../lib/errors'

/**
 * Core performance statistics (issue #9): the property's occupancy / ADR /
 * RevPAR / TRevPAR over a window, each against its prior period and prior year,
 * with the PMS-KPI reconciliation surfaced when our computed figure and the
 * ingested statistic diverge. Reads consume the E1 `getPerformance` client and
 * are property-access gated server-side; the active property comes from the
 * GLOBAL top-bar selector, same as every other page.
 *
 * Decimals arrive as EXACT strings and a `null` figure is WITHHELD (e.g.
 * occupancy with no rooms available) — never zero. We render withheld figures
 * as "—" and format occupancy as a percentage, ADR/RevPAR/TRevPAR as currency.
 * Labor productivity (issue #9) rides on the same response: labor hours and
 * cost per occupied room, with cost withheld (a "cost withheld" note) when the
 * single-employee suppression fires (`labor.cost_suppressed`).
 */

// The four core KPIs, keyed by the metric name the delta/recon maps use.
const KPIS: {
  key: 'occupancy' | 'adr' | 'revpar' | 'trevpar'
  label: string
  kind: 'pct' | 'money'
}[] = [
  { key: 'occupancy', label: 'Occupancy', kind: 'pct' },
  { key: 'adr', label: 'ADR', kind: 'money' },
  { key: 'revpar', label: 'RevPAR', kind: 'money' },
  { key: 'trevpar', label: 'TRevPAR', kind: 'money' },
]

function formatReconValue(metric: string, value: string | null): string {
  if (value === null) return '—'
  if (metric === 'occupancy') {
    const n = Number(value)
    if (Number.isNaN(n)) return value
    return `${(n * 100).toFixed(1)}%`
  }
  return value
}

function formatRoomCount(value: string | null | undefined, numFmt: Intl.NumberFormat): string | null {
  if (value === null || value === undefined) return null
  const n = Number(value)
  if (!Number.isFinite(n)) return null
  return numFmt.format(n)
}

function formatValue(
  value: string | null,
  kind: 'pct' | 'money',
  fmtCurrency: (s: string | number) => string,
): string {
  if (value === null) return '—'
  const n = Number(value)
  if (Number.isNaN(n)) return '—'
  return kind === 'pct' ? `${(n * 100).toFixed(1)}%` : fmtCurrency(value)
}

function formatHours(value: string | null): string {
  if (value === null) return '—'
  const n = Number(value)
  if (Number.isNaN(n)) return '—'
  return n.toFixed(2)
}

function formatDelta(value: string | null | undefined): { text: string; positive: boolean | null } {
  if (value === null || value === undefined) return { text: '—', positive: null }
  const n = Number(value)
  if (Number.isNaN(n)) return { text: '—', positive: null }
  const sign = n > 0 ? '+' : ''
  return { text: `${sign}${n.toFixed(1)}%`, positive: n === 0 ? null : n > 0 }
}

export default function PerformancePage() {
  const { property, selected } = useGlobalProperty()
  // Night-audit state: dashboards default to data through the last CLOSED
  // business day (`closed_through`) — the current date's audit is still
  // arriving, so a today-inclusive default would under-report it.
  const nightAudit = useQuery({
    queryKey: ['night-audit', property],
    queryFn: () => getNightAudit(property!),
    enabled: property !== undefined,
  })

  // The default window is DERIVED during render, never effect-set. It is
  // seeded from the property's OWN data range rather than a today-relative
  // month-to-date (the demo, and any property whose feed has lapsed, has no
  // data in the current month): `to` = last_date clamped to `closed_through`,
  // `from` = the first of that month clamped to first_date. While the
  // night-audit answer for THIS property is still unknown the window is
  // undefined and the performance query below stays disabled — no fetch can
  // go out with a previous property's window. On a night-audit error the
  // data range alone seeds the default; nothing is latched, so a later
  // success re-derives the clamp in that render.
  let derived: { from: string; to: string } | undefined
  if (
    selected !== undefined &&
    selected.first_date !== null &&
    selected.last_date !== null &&
    (nightAudit.data !== undefined || nightAudit.isError)
  ) {
    const closedThrough = nightAudit.data?.closed_through
    const end =
      closedThrough !== undefined && closedThrough < selected.last_date
        ? closedThrough
        : selected.last_date
    const monthStart = `${end.slice(0, 7)}-01`
    derived = { from: selected.first_date > monthStart ? selected.first_date : monthStart, to: end }
  }

  // Only the USER's edits live in state, stored WITH the property they were
  // typed for and read back only while that property is selected (the GlPage
  // drillScope shape). The render-time clear keeps a return to this property
  // from resurrecting dates typed in an earlier visit.
  const [override, setOverride] = useState<{ key: string; from: string; to: string } | null>(null)
  if (override !== null && override.key !== property) setOverride(null)
  const range = override !== null && override.key === property ? override : derived
  const from = range?.from ?? ''
  const to = range?.to ?? ''

  const perf = useQuery({
    queryKey: ['performance', property, from, to],
    queryFn: () => getPerformance(property!, { from, to }),
    enabled: property !== undefined && from !== '' && to !== '',
  })

  const latestNightAuditDate =
    perf.data?.latest_night_audit_date ??
    nightAudit.data?.closed_through ??
    selected?.last_date ??
    null

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Performance"
        subtitle="Occupancy, ADR, RevPAR, TRevPAR, GOPPAR, and CPOR for the window — each against its prior period and prior year, with PMS reconciliation."
      />

      <StrSummaryStrip propertyId={property} />

      <Card role="region" aria-label="performance window">
        <form className="flex flex-wrap items-end gap-3" onSubmit={(e) => e.preventDefault()}>
          {/* min/max clamp the native picker to the property's data range, so
              an empty out-of-range window (e.g. a month past the data) can't be
              picked and answered with a refusal. */}
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs font-medium text-ink-muted">From</span>
            <input
              type="date"
              className={controlClass}
              value={from}
              min={selected?.first_date ?? undefined}
              max={selected?.last_date ?? undefined}
              aria-label="From"
              onChange={(e) => {
                if (property !== undefined) setOverride({ key: property, from: e.target.value, to })
              }}
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs font-medium text-ink-muted">To</span>
            <input
              type="date"
              className={controlClass}
              value={to}
              min={selected?.first_date ?? undefined}
              max={selected?.last_date ?? undefined}
              aria-label="To"
              onChange={(e) => {
                if (property !== undefined) setOverride({ key: property, from, to: e.target.value })
              }}
            />
          </label>
          {selected !== undefined && (
            <div className="flex flex-wrap items-center gap-2 pb-1.5 text-xs text-ink-muted">
              <p>
                {selected.first_date !== null && selected.last_date !== null
                  ? `Data available ${selected.first_date} – ${selected.last_date}`
                  : 'No night-audit data uploaded yet.'}
              </p>
              {latestNightAuditDate !== null && (
                <Badge tone="info">Latest Night Audit: {latestNightAuditDate}</Badge>
              )}
            </div>
          )}
        </form>
      </Card>

      {property === undefined && (
        <Card>
          <p className="text-sm text-ink-muted">No property selected yet.</p>
        </Card>
      )}

      {perf.isError && <PerformanceError error={perf.error} />}

      {property !== undefined && perf.isPending && (
        <Card>
          <p className="text-sm text-ink-muted">Loading …</p>
        </Card>
      )}

      {property !== undefined && perf.data && <PerformanceBody data={perf.data} />}
    </div>
  )
}

function PerformanceError({ error }: { error: unknown }) {
  // 409 = "the data cannot answer this window" (out of range, no room inventory
  // in force, an ADR basis that can't net comp/house): an expected, informational
  // state, not a failure — render it calmly. A malformed request (422), a server
  // error, or a network drop is a real problem and stays red.
  if (error instanceof ApiError && error.status === 409) {
    return (
      <Card>
        <p className="text-sm font-medium text-ink">No performance data for this window</p>
        <p className="mt-1 text-sm text-ink-muted">{error.detail}</p>
      </Card>
    )
  }
  return (
    <Card>
      <p className="text-sm text-danger-red">Failed to load: {errorMessage(error)}</p>
    </Card>
  )
}

function PerformanceBody({ data }: { data: PerformanceResponse }) {
  const { locale, fmtCurrency } = usePropertyFormat()
  const numFmt = useMemo(() => new Intl.NumberFormat(locale), [locale])
  const fmtVal = (value: string | null, kind: 'pct' | 'money') =>
    formatValue(value, kind, fmtCurrency)
  const divergent = Object.entries(data.reconciliation).filter(
    ([, line]) => line.agrees === false,
  )
  const prof = data.profitability

  const hasCapacityBreakdown =
    data.current.total_rooms_capacity != null || data.current.ooo_rooms != null
  const soldStr = formatRoomCount(data.current.rooms_sold, numFmt)
  const availStr = formatRoomCount(data.current.rooms_available, numFmt)
  const capacityStr = formatRoomCount(data.current.total_rooms_capacity, numFmt)
  const oooStr = formatRoomCount(data.current.ooo_rooms ?? '0', numFmt)

  const occupancyBasisSub =
    hasCapacityBreakdown && soldStr !== null && availStr !== null && capacityStr !== null && oooStr !== null
      ? `${soldStr} / ${availStr} avail (${capacityStr} capacity − ${oooStr} OOO)`
      : undefined
  const windowRoomNightBasis =
    hasCapacityBreakdown && availStr !== null && capacityStr !== null && oooStr !== null
      ? `${capacityStr} capacity − ${oooStr} OOO = ${availStr} available`
      : null

  return (
    <>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {KPIS.map((kpi) => (
          <KpiCard
            key={kpi.key}
            label={kpi.label}
            value={fmtVal(data.current[kpi.key], kpi.kind)}
            subtitle={kpi.key === 'occupancy' ? occupancyBasisSub : undefined}
            priorPeriod={data.prior_period_delta_pct[kpi.key]}
            priorYear={data.prior_year_delta_pct[kpi.key]}
          />
        ))}
        <KpiCard
          label="GOPPAR"
          value={prof ? fmtVal(prof.goppar, 'money') : '—'}
          badge={prof?.gop_suppressed ? 'Withheld' : undefined}
          priorPeriod={data.prior_period_delta_pct.goppar}
          priorYear={data.prior_year_delta_pct.goppar}
        />
        <KpiCard
          label="Non-Labor CPOR"
          value={prof ? fmtVal(prof.non_labor_cpor, 'money') : '—'}
          priorPeriod={data.prior_period_delta_pct.non_labor_cpor}
          priorYear={data.prior_year_delta_pct.non_labor_cpor}
          lowerIsBetter
        />
      </div>

      {prof && (
        <Card role="region" aria-label="operating profitability">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-ink">
              Operating profitability &amp; non-labor CPOR
            </h2>
            <span className="text-xs text-ink-muted">
              Revenue basis:{' '}
              <span className="font-medium text-ink">
                {prof.revenue_basis === 'gl'
                  ? 'Posted GL'
                  : prof.revenue_basis === 'pms_statistics'
                    ? 'PMS statistics'
                    : 'None'}
              </span>
            </span>
          </div>

          {!prof.has_operating_expenses ? (
            <p className="text-sm text-ink-muted">
              No operating expenses posted to the general ledger for this window. Approve vendor
              bills in{' '}
              <Link to="/arap" className="text-accent underline">
                AR / AP
              </Link>{' '}
              or post payroll accruals in{' '}
              <Link to="/gl" className="text-accent underline">
                General Ledger
              </Link>{' '}
              to compute GOPPAR and CPOR.
            </p>
          ) : (
            <>
              <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm sm:grid-cols-4">
                <div>
                  <dt className="text-xs font-medium text-ink-muted">Gross Operating Profit</dt>
                  <dd className="text-lg font-bold tabular-nums text-ink">
                    {prof.gop_suppressed ? '—' : fmtVal(prof.gop, 'money')}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-medium text-ink-muted">GOP Margin</dt>
                  <dd className="text-lg font-bold tabular-nums text-ink">
                    {prof.gop_suppressed ? '—' : fmtVal(prof.gop_margin, 'pct')}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-medium text-ink-muted">Total CPOR</dt>
                  <dd className="text-lg font-bold tabular-nums text-ink">
                    {prof.gop_suppressed ? '—' : fmtVal(prof.total_cpor, 'money')}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-medium text-ink-muted">Non-Labor Operating Expense</dt>
                  <dd className="text-lg font-bold tabular-nums text-ink">
                    {fmtVal(prof.non_labor_operating_expenses, 'money')}
                  </dd>
                </div>
              </dl>

              {prof.gop_suppressed && (
                <p className="mt-3 text-xs text-ink-muted">
                  GOP, GOPPAR, and Total CPOR are withheld for this window because posted labor
                  expense includes a day with too few priced employees to disclose without revealing
                  an individual&apos;s pay rate. Non-labor operating expenses remain shown below.
                </p>
              )}

              {prof.expense_breakdown.length > 0 && (() => {
                const maxExp = Math.max(
                  1,
                  ...prof.expense_breakdown.map((x) => Math.abs(Number(x.amount) || 0)),
                )
                return (
                  <div className="mt-4 overflow-x-auto">
                    <table className="w-full border-collapse text-left text-sm">
                      <thead>
                        <tr className="border-b border-line text-[11px] uppercase tracking-wider text-ink-muted">
                          <th className="py-2 pr-3 font-semibold">Account</th>
                          <th className="py-2 pr-3 font-semibold">Category</th>
                          <th className="py-2 pr-3 font-semibold">Share</th>
                          <th className="py-2 pr-3 text-right font-semibold">Expense</th>
                          <th className="py-2 text-right font-semibold">CPOR</th>
                        </tr>
                      </thead>
                      <tbody>
                        {prof.expense_breakdown.map((ln) => {
                          const amt = Math.abs(Number(ln.amount) || 0)
                          const barPct = Math.max(4, Math.min(100, (amt / maxExp) * 100))
                          return (
                            <tr
                              key={ln.account_code}
                              className="border-b border-line/70 transition-colors hover:bg-surface-sunken/40"
                            >
                              <td className="py-2 pr-3 font-mono text-xs text-ink">
                                <Link to="/gl" className="hover:text-accent hover:underline">
                                  {ln.account_code} — {ln.account_name}
                                </Link>
                              </td>
                              <td className="py-2 pr-3 text-xs text-ink-muted">
                                {ln.usali_major_category ?? 'Operating'}
                              </td>
                              <td className="w-32 py-2 pr-3">
                                <div className="h-2 w-full overflow-hidden rounded-full bg-surface-sunken">
                                  <div
                                    className="h-full rounded-full bg-accent"
                                    style={{ width: `${barPct}%` }}
                                  />
                                </div>
                              </td>
                              <td className="py-2 pr-3 text-right font-mono text-xs tabular-nums text-ink">
                                {fmtVal(ln.amount, 'money')}
                              </td>
                              <td className="py-2 text-right font-mono text-xs tabular-nums text-ink">
                                {fmtVal(ln.cpor, 'money')}
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                )
              })()}
            </>
          )}
        </Card>
      )}

      <Card role="region" aria-label="window details">
        <h2 className="mb-3 text-sm font-semibold text-ink">Window</h2>
        <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4">
          <div>
            <dt className="text-xs font-medium text-ink-muted">Range</dt>
            <dd className="text-ink">
              {data.start} – {data.end}
            </dd>
          </div>
          {data.period !== null && (
            <div>
              <dt className="text-xs font-medium text-ink-muted">Fiscal period</dt>
              <dd className="text-ink">{data.period}</dd>
            </div>
          )}
          <div>
            <dt className="text-xs font-medium text-ink-muted">ADR room basis</dt>
            <dd className="text-ink">{data.adr_room_basis}</dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-muted">Days excluded</dt>
            <dd className="text-ink">{data.days_excluded}</dd>
          </div>
          {windowRoomNightBasis !== null && (
            <div className="col-span-2">
              <dt className="text-xs font-medium text-ink-muted">Room-night basis</dt>
              <dd className="tabular-nums text-ink">{windowRoomNightBasis}</dd>
            </div>
          )}
        </dl>
      </Card>

      <Card role="region" aria-label="labor productivity">
        <h2 className="mb-3 text-sm font-semibold text-ink">Labor productivity</h2>
        <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
          <div>
            <dt className="text-xs font-medium text-ink-muted">Labor hours per occupied room</dt>
            <dd className="text-2xl font-semibold text-ink">
              {formatHours(data.labor.hours_per_occupied_room)}
            </dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-ink-muted">Labor cost per occupied room</dt>
            {data.labor.cost_suppressed ? (
              <dd className="flex items-center gap-2">
                <span className="text-2xl font-semibold text-ink-muted">—</span>
                <Badge tone="neutral">Cost withheld</Badge>
              </dd>
            ) : (
              <dd className="text-2xl font-semibold text-ink">
                {fmtVal(data.labor.cost_per_occupied_room, 'money')}
              </dd>
            )}
          </div>
        </dl>
        {data.labor.cost_suppressed && (
          <p className="mt-3 text-xs text-ink-muted">
            Labor cost is withheld for this window: a contributing day had too few priced
            employees to show cost without disclosing an individual&apos;s pay rate. Hours are
            always shown.
          </p>
        )}
      </Card>

      <Card role="region" aria-label="reconciliation">
        <h2 className="mb-3 text-sm font-semibold text-ink">PMS reconciliation</h2>
        {divergent.length > 0 ? (
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <Badge tone="danger">Divergence</Badge>
            <span className="text-sm text-ink-muted">
              Computed and ingested figures disagree on {divergent.map(([m]) => m).join(', ')}.
            </span>
          </div>
        ) : (
          <p className="mb-3 text-sm text-ink-muted">
            Computed figures agree with the ingested PMS statistics.
          </p>
        )}
        <ul className="flex flex-col gap-1 text-sm">
          {Object.entries(data.reconciliation).map(([metric, line]) => (
            <li key={metric} className="flex items-center gap-2">
              <span className="w-24 capitalize text-ink-muted">{metric}</span>
              <span className="tabular-nums text-ink">
                {`computed ${formatReconValue(metric, line.computed)} vs ingested ${formatReconValue(metric, line.ingested)}`}
              </span>
              {line.agrees === false && (
                <span className="text-xs font-semibold text-danger-red">does not reconcile</span>
              )}
            </li>
          ))}
        </ul>
      </Card>
    </>
  )
}

function DeltaPill({
  delta,
  lowerIsBetter,
}: {
  delta: { text: string; positive: boolean | null }
  lowerIsBetter: boolean
}) {
  if (delta.positive === null) {
    return (
      <span className="inline-flex items-center rounded-full bg-surface-sunken px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums text-ink-muted">
        {delta.text}
      </span>
    )
  }
  const favorable = lowerIsBetter ? !delta.positive : delta.positive
  const arrow = delta.positive ? '▲' : '▼'
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-mono text-[11px] font-semibold tabular-nums ${
        favorable
          ? 'bg-ok-green-soft text-ok-green'
          : 'bg-danger-red-soft text-danger-red'
      }`}
    >
      <span aria-hidden="true" className="text-[9px]">
        {arrow}
      </span>
      {delta.text}
    </span>
  )
}

function KpiCard({
  label,
  value,
  subtitle,
  badge,
  priorPeriod,
  priorYear,
  lowerIsBetter = false,
}: {
  label: string
  value: string
  subtitle?: string
  badge?: string
  priorPeriod: string | null | undefined
  priorYear: string | null | undefined
  lowerIsBetter?: boolean
}) {
  const pp = formatDelta(priorPeriod)
  const py = formatDelta(priorYear)

  return (
    <Card role="region" aria-label={`${label} KPI`}>
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">{label}</p>
        {badge && <Badge tone="neutral">{badge}</Badge>}
      </div>
      <p className="mt-1.5 text-2xl font-bold tabular-nums tracking-tight text-ink">{value}</p>
      {subtitle !== undefined && (
        <p className="mt-1 text-xs tabular-nums text-ink-muted">{subtitle}</p>
      )}
      <dl className="mt-3 flex flex-col gap-1.5 text-xs">
        <div className="flex items-center justify-between">
          <dt className="text-ink-muted">vs prior period</dt>
          <dd>
            <DeltaPill delta={pp} lowerIsBetter={lowerIsBetter} />
          </dd>
        </div>
        <div className="flex items-center justify-between">
          <dt className="text-ink-muted">vs prior year</dt>
          <dd>
            <DeltaPill delta={py} lowerIsBetter={lowerIsBetter} />
          </dd>
        </div>
      </dl>
    </Card>
  )
}
