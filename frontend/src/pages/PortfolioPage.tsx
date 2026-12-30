import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'

import { getPortfolioRollup } from '../api/client'
import type { PortfolioRollupResponse } from '../api/types'
import {
  BanknoteIcon,
  BuildingIcon,
  LayersIcon,
  ReportsIcon,
  TargetIcon,
  TrendUpIcon,
} from '../components/icons'
import { Badge, Card, PageHeader, controlClass } from '../components/ui'
import { errorMessage } from '../lib/errors'
import { fmtCompactCurrency, fmtCurrency, fmtMoney as fmtDecimalMoney } from '../lib/format'
import { useGlobalProperty } from '../lib/propertyContext'
import type { ReactNode } from 'react'

function fmtRowMoney(v: string | null, currency?: string | null, locale?: string): string {
  if (v === null) return '—'
  const n = Number(v)
  if (Number.isNaN(n)) return '—'
  return fmtCurrency(n, currency ?? 'USD', locale ?? 'en-US')
}

function fmtUnlabelledMoney(v: string | null): string {
  if (v === null) return '—'
  const n = Number(v)
  if (Number.isNaN(n)) return '—'
  return fmtDecimalMoney(v, 'en-US')
}

function fmtCompactPlain(n: number): string {
  return new Intl.NumberFormat('en-US', {
    notation: 'compact',
    maximumFractionDigits: 1,
  }).format(n === 0 ? 0 : n)
}

function fmtPct(v: string | null): string {
  if (v === null) return '—'
  const n = Number(v)
  if (Number.isNaN(n)) return '—'
  return `${(n * 100).toFixed(1)}%`
}

export default function PortfolioPage() {
  const { properties: rawProperties } = useGlobalProperty()
  const properties = rawProperties ?? []
  const [mode, setMode] = useState<'range' | 'period'>('range')
  const [selectedIds, setSelectedIds] = useState<string[] | null>(null)

  // Default range derived from the widest available date span across properties.
  const latestEnd = properties.reduce(
    (acc, p) => (p.last_date !== null && (acc === '' || p.last_date > acc) ? p.last_date : acc),
    '',
  )
  const defaultFrom = latestEnd ? `${latestEnd.slice(0, 7)}-01` : ''
  const [fromOverride, setFromOverride] = useState<string | null>(null)
  const [toOverride, setToOverride] = useState<string | null>(null)
  const [period, setPeriod] = useState(() => {
    const now = new Date()
    return `${now.getFullYear()}-P${String(now.getMonth() + 1).padStart(2, '0')}`
  })

  const from = fromOverride ?? defaultFrom
  const to = toOverride ?? latestEnd
  const activeProps = selectedIds ?? properties.map((p) => p.property_id)

  const rollup = useQuery({
    queryKey: ['portfolio-rollup', mode, from, to, period, activeProps.join(',')],
    queryFn: () =>
      getPortfolioRollup(
        mode === 'period'
          ? { period, properties: activeProps }
          : { from, to, properties: activeProps },
      ),
    enabled:
      activeProps.length > 0 &&
      (mode === 'period' ? /^\d{4}-P\d{2}$/.test(period) : from !== '' && to !== ''),
  })

  function toggleProperty(pid: string) {
    const cur = new Set(activeProps)
    if (cur.has(pid)) {
      if (cur.size === 1) return // keep at least one property selected
      cur.delete(pid)
    } else {
      cur.add(pid)
    }
    setSelectedIds(Array.from(cur))
  }

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Portfolio Roll-Up"
        subtitle="Consolidated USALI operating statement and rooms-weighted KPIs across properties, with explicit fiscal-calendar mismatch handling."
      />

      <Card role="region" aria-label="portfolio controls">
        <div className="flex flex-col gap-4">
          <div className="flex flex-wrap items-end gap-4">
            <div className="flex gap-1 rounded-md border border-line p-0.5 text-xs">
              <button
                type="button"
                className={`rounded px-3 py-1.5 font-medium transition-colors ${mode === 'range' ? 'bg-accent text-accent-contrast' : 'text-ink-muted hover:text-ink'}`}
                onClick={() => setMode('range')}
              >
                Date Range
              </button>
              <button
                type="button"
                className={`rounded px-3 py-1.5 font-medium transition-colors ${mode === 'period' ? 'bg-accent text-accent-contrast' : 'text-ink-muted hover:text-ink'}`}
                onClick={() => setMode('period')}
              >
                Fiscal Period
              </button>
            </div>

            {mode === 'range' ? (
              <>
                <label className="flex flex-col gap-1 text-sm">
                  <span className="text-xs font-medium text-ink-muted">From</span>
                  <input
                    type="date"
                    aria-label="From"
                    className={controlClass}
                    value={from}
                    onChange={(e) => setFromOverride(e.target.value)}
                  />
                </label>
                <label className="flex flex-col gap-1 text-sm">
                  <span className="text-xs font-medium text-ink-muted">To</span>
                  <input
                    type="date"
                    aria-label="To"
                    className={controlClass}
                    value={to}
                    onChange={(e) => setToOverride(e.target.value)}
                  />
                </label>
              </>
            ) : (
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-xs font-medium text-ink-muted">Fiscal Period</span>
                <input
                  type="text"
                  aria-label="Fiscal Period"
                  placeholder="2026-P07"
                  className={controlClass}
                  value={period}
                  onChange={(e) => setPeriod(e.target.value)}
                />
              </label>
            )}
          </div>

          {properties.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-ink-muted">Properties:</span>
              {properties.map((p) => {
                const on = activeProps.includes(p.property_id)
                return (
                  <button
                    key={p.property_id}
                    type="button"
                    onClick={() => toggleProperty(p.property_id)}
                    className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                      on
                        ? 'border-accent bg-accent-soft text-accent-ink'
                        : 'border-line text-ink-muted hover:bg-surface-sunken hover:text-ink'
                    }`}
                  >
                    {p.name ?? p.property_id} ({p.property_id})
                  </button>
                )
              })}
            </div>
          )}
        </div>
      </Card>

      {rollup.isError && (
        <Card>
          <p className="text-sm text-danger-red">Failed to load: {errorMessage(rollup.error)}</p>
        </Card>
      )}

      {rollup.isPending && activeProps.length > 0 && (
        <Card>
          <p className="text-sm text-ink-muted">Loading portfolio roll-up…</p>
        </Card>
      )}

      {rollup.data && <PortfolioBody data={rollup.data} />}
    </div>
  )
}

const CAT_COLORS = [
  'var(--color-cat-1)',
  'var(--color-cat-2)',
  'var(--color-cat-3)',
  'var(--color-cat-4)',
  'var(--color-cat-5)',
  'var(--color-cat-6)',
] as const

function PortfolioVisuals({ data }: { data: PortfolioRollupResponse }) {
  const currenciesAligned = data.currencies_aligned ?? true
  const consolidatedCurrency = currenciesAligned
    ? (data.currency ?? data.properties[0]?.currency ?? 'USD')
    : null
  const consolidatedLocale = currenciesAligned
    ? (data.properties[0]?.locale ?? 'en-US')
    : 'en-US'
  const rows = data.properties.filter(
    (r) => r.total_operating_revenue !== null && Number(r.total_operating_revenue) > 0,
  )
  const totalRev = rows.reduce((sum, r) => sum + Number(r.total_operating_revenue ?? 0), 0)

  const chartRows = data.properties.filter((r) => r.revpar !== null || r.goppar !== null)
  const maxUnit = Math.max(
    1,
    ...chartRows.map((r) =>
      Math.max(
        r.revpar !== null ? Number(r.revpar) : 0,
        !r.gop_suppressed && r.goppar !== null ? Number(r.goppar) : 0,
      ),
    ),
  )

  if (rows.length === 0 && chartRows.length === 0) return null

  return (
    <div className="grid gap-4 xl:grid-cols-2">
      {rows.length > 0 && totalRev > 0 && (
        <Card role="region" aria-label="portfolio revenue mix">
          <div className="mb-3 flex items-baseline justify-between gap-2">
            <div>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                Portfolio Revenue Mix
              </h2>
              <p className="mt-0.5 text-xs text-ink-muted">
                Share of consolidated operating revenue by property
              </p>
            </div>
            <span className="font-mono text-xs font-semibold tabular-nums text-ink">
              {consolidatedCurrency !== null
                ? fmtCompactCurrency(totalRev, consolidatedCurrency, consolidatedLocale)
                : fmtCompactPlain(totalRev)}
            </span>
          </div>

          <div className="flex h-7 w-full gap-0.5 overflow-hidden rounded-lg bg-surface-sunken p-0.5">
            {rows.map((r, idx) => {
              const rev = Number(r.total_operating_revenue ?? 0)
              const pct = (rev / totalRev) * 100
              const color = CAT_COLORS[idx % CAT_COLORS.length] ?? 'var(--color-cat-other)'
              return (
                <div
                  key={r.property_id}
                  title={`${r.property_id}: ${fmtRowMoney(r.total_operating_revenue, r.currency, r.locale)} (${pct.toFixed(1)}%)`}
                  style={{ width: `${Math.max(2, pct)}%`, backgroundColor: color }}
                  className="h-full rounded-[5px] transition-all"
                />
              )
            })}
          </div>

          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-2">
            {rows.map((r, idx) => {
              const rev = Number(r.total_operating_revenue ?? 0)
              const pct = (rev / totalRev) * 100
              const color = CAT_COLORS[idx % CAT_COLORS.length] ?? 'var(--color-cat-other)'
              return (
                <div key={r.property_id} className="flex items-center gap-2 text-xs">
                  <span
                    aria-hidden="true"
                    className="inline-block size-2.5 shrink-0 rounded-sm"
                    style={{ backgroundColor: color }}
                  />
                  <span className="font-semibold text-ink">{r.property_id}</span>
                  <span className="font-mono tabular-nums text-ink-muted">
                    {pct.toFixed(1)}% · {fmtCompactCurrency(rev, r.currency ?? 'USD', r.locale ?? 'en-US')}
                  </span>
                </div>
              )
            })}
          </div>
        </Card>
      )}

      {chartRows.length > 0 && (
        <Card role="region" aria-label="property revpar vs goppar">
          <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                RevPAR vs. GOPPAR by Property
              </h2>
              <p className="mt-0.5 text-xs text-ink-muted">
                Per-available-room yield &amp; flow-through comparison
              </p>
            </div>
            <div className="flex items-center gap-3 text-[11px] text-ink-muted">
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block size-2.5 rounded-sm bg-chart-1" />
                RevPAR
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block size-2.5 rounded-sm bg-chart-2" />
                GOPPAR
              </span>
            </div>
          </div>

          <svg
            viewBox={`0 0 460 ${Math.max(76, chartRows.length * 46 + 12)}`}
            className="w-full"
            role="img"
            aria-label="Property RevPAR versus GOPPAR horizontal comparison chart"
          >
            {chartRows.map((row, idx) => {
              const yBase = 10 + idx * 46
              const revparVal = row.revpar !== null ? Number(row.revpar) : 0
              const gopparVal =
                !row.gop_suppressed && row.goppar !== null ? Number(row.goppar) : null
              const barLeft = 64
              const barMaxW = 310
              const revW = Math.max(3, (Math.max(0, revparVal) / maxUnit) * barMaxW)
              const gopW =
                gopparVal !== null
                  ? Math.max(3, (Math.max(0, gopparVal) / maxUnit) * barMaxW)
                  : 0
              return (
                <g key={row.property_id}>
                  <text
                    x={barLeft - 10}
                    y={yBase + 19}
                    textAnchor="end"
                    className="fill-ink text-[11px] font-semibold"
                  >
                    {row.property_id}
                  </text>
                  {/* RevPAR bar */}
                  <rect
                    x={barLeft}
                    y={yBase + 2}
                    width={barMaxW}
                    height={12}
                    rx={4}
                    className="fill-surface-sunken"
                  />
                  <rect
                    x={barLeft}
                    y={yBase + 2}
                    width={revW}
                    height={12}
                    rx={4}
                    style={{ fill: 'var(--color-chart-1)' }}
                  >
                    <title>{`${row.property_id} RevPAR ${fmtRowMoney(row.revpar, row.currency, row.locale)}`}</title>
                  </rect>
                  <text
                    x={barLeft + barMaxW + 8}
                    y={yBase + 11.5}
                    className="fill-ink text-[10.5px] font-semibold tabular-nums"
                  >
                    {row.revpar !== null
                      ? fmtCurrency(Math.round(revparVal), row.currency ?? 'USD', row.locale ?? 'en-US', {
                          decimals: 0,
                        })
                      : '—'}
                  </text>

                  {/* GOPPAR bar */}
                  <rect
                    x={barLeft}
                    y={yBase + 18}
                    width={barMaxW}
                    height={12}
                    rx={4}
                    className="fill-surface-sunken"
                  />
                  {gopparVal !== null && (
                    <rect
                      x={barLeft}
                      y={yBase + 18}
                      width={gopW}
                      height={12}
                      rx={4}
                      style={{ fill: 'var(--color-chart-2)' }}
                    >
                      <title>{`${row.property_id} GOPPAR ${fmtRowMoney(row.goppar, row.currency, row.locale)}`}</title>
                    </rect>
                  )}
                  <text
                    x={barLeft + barMaxW + 8}
                    y={yBase + 27.5}
                    className="fill-ink-muted text-[10.5px] tabular-nums"
                  >
                    {row.gop_suppressed
                      ? 'Withheld'
                      : gopparVal !== null
                        ? fmtCurrency(Math.round(gopparVal), row.currency ?? 'USD', row.locale ?? 'en-US', {
                            decimals: 0,
                          })
                        : '—'}
                  </text>
                </g>
              )
            })}
          </svg>
        </Card>
      )}
    </div>
  )
}

function PortfolioBody({ data }: { data: PortfolioRollupResponse }) {
  const currenciesAligned = data.currencies_aligned ?? true
  const consolidatedCurrency = currenciesAligned
    ? (data.currency ?? data.properties[0]?.currency ?? 'USD')
    : null
  const consolidatedLocale = currenciesAligned
    ? (data.properties[0]?.locale ?? 'en-US')
    : 'en-US'
  const distinctCurrencies = Array.from(
    new Set(data.properties.map((p) => p.currency ?? 'USD')),
  ).sort()

  const fmtConsolidated = (v: string | null): string =>
    consolidatedCurrency !== null
      ? fmtRowMoney(v, consolidatedCurrency, consolidatedLocale)
      : fmtUnlabelledMoney(v)

  return (
    <>
      {!currenciesAligned && (
        <Card role="region" aria-label="mixed currency notice">
          <div className="mb-1 flex items-center gap-2">
            <Badge tone="warn">Mixed Currencies</Badge>
            <span className="text-xs font-medium text-ink">
              {distinctCurrencies.join(' · ')}
            </span>
          </div>
          <p className="text-xs text-ink-muted">
            Selected properties report in multiple currencies. Each property row is formatted in
            its native currency; consolidated totals are shown without a currency symbol because
            no FX conversion is applied.
          </p>
        </Card>
      )}

      {data.calendar_warnings.length > 0 && (
        <Card role="region" aria-label="fiscal calendar warnings">
          <div className="mb-1 flex items-center gap-2">
            <Badge tone="warn">Fiscal Calendar Mismatch</Badge>
            <span className="text-xs font-medium text-ink">
              {data.fiscal_calendars_aligned ? 'Aligned' : 'Divergent calendars detected'}
            </span>
          </div>
          <ul className="list-disc pl-5 text-xs text-ink-muted">
            {data.calendar_warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </Card>
      )}

      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-6">
        <MetricTile
          label="Operating Revenue"
          value={fmtConsolidated(data.consolidated_sos.total_operating_revenue)}
          note={!currenciesAligned ? 'Mixed' : undefined}
          tone="bg-accent-soft text-accent-ink"
          icon={<BanknoteIcon width={16} height={16} />}
        />
        <MetricTile
          label="Occupancy (Weighted)"
          value={fmtPct(data.kpis.occupancy)}
          tone="bg-info-blue-soft text-info-blue"
          icon={<BuildingIcon width={16} height={16} />}
        />
        <MetricTile
          label="ADR (Weighted)"
          value={fmtConsolidated(data.kpis.adr)}
          note={!currenciesAligned ? 'Mixed' : undefined}
          tone="bg-ok-green-soft text-ok-green"
          icon={<ReportsIcon width={16} height={16} />}
        />
        <MetricTile
          label="RevPAR (Weighted)"
          value={fmtConsolidated(data.kpis.revpar)}
          note={!currenciesAligned ? 'Mixed' : undefined}
          tone="bg-accent-soft text-accent-ink"
          icon={<TrendUpIcon width={16} height={16} />}
        />
        <MetricTile
          label="TRevPAR (Weighted)"
          value={fmtConsolidated(data.kpis.trevpar)}
          note={!currenciesAligned ? 'Mixed' : undefined}
          tone="bg-warn-amber-soft text-warn-amber"
          icon={<TargetIcon width={16} height={16} />}
        />
        <MetricTile
          label="GOPPAR (Weighted)"
          value={fmtConsolidated(data.kpis.goppar)}
          note={data.kpis.gop_suppressed ? 'Withheld' : !currenciesAligned ? 'Mixed' : undefined}
          tone="bg-ok-green-soft text-ok-green"
          icon={<LayersIcon width={16} height={16} />}
        />
      </div>

      {data.kpis.gop_note && (
        <p className="text-xs text-ink-muted">{data.kpis.gop_note}</p>
      )}

      <PortfolioVisuals data={data} />

      <Card role="region" aria-label="property comparison">
        <h2 className="mb-3 text-sm font-semibold text-ink">
          Property Comparison ({data.property_count})
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-line text-[11px] uppercase tracking-wider text-ink-muted">
                <th className="py-2 pr-3 font-semibold">Property</th>
                <th className="py-2 pr-3 font-semibold">Window</th>
                <th className="py-2 pr-3 text-right font-semibold">Revenue</th>
                <th className="py-2 pr-3 text-right font-semibold">Share</th>
                <th className="py-2 pr-3 text-right font-semibold">Occ</th>
                <th className="py-2 pr-3 text-right font-semibold">ADR</th>
                <th className="py-2 pr-3 text-right font-semibold">RevPAR</th>
                <th className="py-2 pr-3 text-right font-semibold">GOPPAR</th>
                <th className="py-2 text-right font-semibold">Drill-Through</th>
              </tr>
            </thead>
            <tbody>
              {data.properties.map((row) => (
                <tr
                  key={row.property_id}
                  className="border-b border-line/70 transition-colors hover:bg-surface-sunken/40"
                >
                  <td className="py-2.5 pr-3">
                    <div className="font-medium text-ink">{row.property_name}</div>
                    <div className="text-xs text-ink-muted">
                      {row.property_id} · {row.fiscal_calendar}
                      {row.currency ? ` · ${row.currency}` : ''}
                    </div>
                  </td>
                  <td className="py-2.5 pr-3 font-mono text-xs tabular-nums text-ink-muted">
                    {row.window_start && row.window_end
                      ? `${row.window_start} – ${row.window_end}`
                      : row.excluded_reason ?? '—'}
                  </td>
                  <td className="py-2.5 pr-3 text-right font-mono text-xs tabular-nums text-ink">
                    {fmtRowMoney(row.total_operating_revenue, row.currency, row.locale)}
                  </td>
                  <td className="py-2.5 pr-3 text-right font-mono text-xs tabular-nums text-ink-muted">
                    {row.revenue_share_pct ? `${row.revenue_share_pct}%` : '—'}
                  </td>
                  <td className="py-2.5 pr-3 text-right font-mono text-xs tabular-nums text-ink">
                    {fmtPct(row.occupancy)}
                  </td>
                  <td className="py-2.5 pr-3 text-right font-mono text-xs tabular-nums text-ink">
                    {fmtRowMoney(row.adr, row.currency, row.locale)}
                  </td>
                  <td className="py-2.5 pr-3 text-right font-mono text-xs font-semibold tabular-nums text-ink">
                    {fmtRowMoney(row.revpar, row.currency, row.locale)}
                  </td>
                  <td className="py-2.5 pr-3 text-right font-mono text-xs tabular-nums text-ink">
                    {row.gop_suppressed ? 'Withheld' : fmtRowMoney(row.goppar, row.currency, row.locale)}
                  </td>
                  <td className="py-2.5 text-right text-xs">
                    {row.window_start && row.window_end ? (
                      <span className="inline-flex gap-2">
                        <Link
                          to="/sos"
                          search={{
                            property: row.property_id,
                            from: row.window_start,
                            to: row.window_end,
                          }}
                          className="font-medium text-accent hover:underline"
                        >
                          SOS
                        </Link>
                        <Link to="/performance" className="font-medium text-accent hover:underline">
                          Perf
                        </Link>
                      </span>
                    ) : (
                      '—'
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card role="region" aria-label="consolidated operating statement">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink">
            Consolidated USALI Operating Statement
          </h2>
          {!currenciesAligned && <Badge tone="warn">Mixed currencies (no FX conversion)</Badge>}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-line text-[11px] uppercase tracking-wider text-ink-muted">
                <th className="py-2 pr-3 font-semibold">USALI Section / Line Item</th>
                <th className="py-2 text-right font-semibold">Consolidated Amount</th>
              </tr>
            </thead>
            <tbody>
              {data.consolidated_sos.operated_departments.map((dept) => (
                <tr
                  key={dept.sub_category}
                  className="border-b border-line/70 transition-colors hover:bg-surface-sunken/40"
                >
                  <td className="py-2 pr-3 font-medium text-ink">{dept.sub_category}</td>
                  <td className="py-2 text-right font-mono text-xs tabular-nums text-ink">
                    {fmtConsolidated(dept.total)}
                  </td>
                </tr>
              ))}
              <tr className="border-b border-line/70 transition-colors hover:bg-surface-sunken/40">
                <td className="py-2 pr-3 text-ink-muted">Miscellaneous Income</td>
                <td className="py-2 text-right font-mono text-xs tabular-nums text-ink">
                  {fmtConsolidated(data.consolidated_sos.misc_income_total)}
                </td>
              </tr>
              <tr className="border-b border-line bg-surface-sunken/60 font-semibold">
                <td className="py-2.5 pr-3 text-ink">Total Operating Revenue</td>
                <td className="py-2.5 text-right font-mono text-xs tabular-nums text-ink">
                  {fmtConsolidated(data.consolidated_sos.total_operating_revenue)}
                </td>
              </tr>
              <tr className="border-b border-line/70 transition-colors hover:bg-surface-sunken/40">
                <td className="py-2 pr-3 text-ink-muted">Pass-Through Taxes</td>
                <td className="py-2 text-right font-mono text-xs tabular-nums text-ink">
                  {fmtConsolidated(data.consolidated_sos.taxes_total)}
                </td>
              </tr>
              <tr className="transition-colors hover:bg-surface-sunken/40">
                <td className="py-2 pr-3 text-ink-muted">Settlements</td>
                <td className="py-2 text-right font-mono text-xs tabular-nums text-ink">
                  {fmtConsolidated(data.consolidated_sos.settlements_total)}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </Card>
    </>
  )
}

function MetricTile({
  label,
  value,
  note,
  icon,
  tone,
}: {
  label: string
  value: string
  note?: string
  icon: ReactNode
  tone: string
}) {
  return (
    <Card className="flex flex-col justify-between gap-2">
      <div className="flex items-start justify-between gap-2">
        <span className={`grid size-8 shrink-0 place-items-center rounded-lg ${tone}`}>{icon}</span>
        {note && <Badge tone="neutral">{note}</Badge>}
      </div>
      <div>
        <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">{label}</p>
        <p className="mt-1 text-xl font-bold tabular-nums tracking-tight text-ink">{value}</p>
      </div>
    </Card>
  )
}
