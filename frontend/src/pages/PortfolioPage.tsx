import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'

import { getPortfolioRollup } from '../api/client'
import type { PortfolioRollupResponse } from '../api/types'
import { Badge, Card, PageHeader, controlClass } from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'

function fmtMoney(v: string | null): string {
  if (v === null) return '—'
  const n = Number(v)
  if (Number.isNaN(n)) return '—'
  return `$${n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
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
    (acc, p) => (acc === '' || p.last_date > acc ? p.last_date : acc),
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
            <div className="flex gap-1 rounded-md border border-border p-0.5 text-xs">
              <button
                type="button"
                className={`rounded px-3 py-1.5 font-medium ${mode === 'range' ? 'bg-brand-600 text-white' : 'text-ink-muted'}`}
                onClick={() => setMode('range')}
              >
                Date Range
              </button>
              <button
                type="button"
                className={`rounded px-3 py-1.5 font-medium ${mode === 'period' ? 'bg-brand-600 text-white' : 'text-ink-muted'}`}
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
                    className={`rounded-full border px-3 py-1 text-xs font-medium ${
                      on
                        ? 'border-brand-600 bg-brand-600/10 text-brand-700'
                        : 'border-border text-ink-muted'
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

function PortfolioBody({ data }: { data: PortfolioRollupResponse }) {
  return (
    <>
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
        <MetricTile label="Operating Revenue" value={fmtMoney(data.consolidated_sos.total_operating_revenue)} />
        <MetricTile label="Occupancy (Weighted)" value={fmtPct(data.kpis.occupancy)} />
        <MetricTile label="ADR (Weighted)" value={fmtMoney(data.kpis.adr)} />
        <MetricTile label="RevPAR (Weighted)" value={fmtMoney(data.kpis.revpar)} />
        <MetricTile label="TRevPAR (Weighted)" value={fmtMoney(data.kpis.trevpar)} />
        <MetricTile
          label="GOPPAR (Weighted)"
          value={fmtMoney(data.kpis.goppar)}
          note={data.kpis.gop_suppressed ? 'Withheld' : undefined}
        />
      </div>

      {data.kpis.gop_note && (
        <p className="text-xs text-ink-muted">{data.kpis.gop_note}</p>
      )}

      <Card role="region" aria-label="property comparison">
        <h2 className="mb-3 text-sm font-semibold text-ink">
          Property Comparison ({data.property_count})
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-border text-xs text-ink-muted">
                <th className="py-2 pr-3 font-medium">Property</th>
                <th className="py-2 pr-3 font-medium">Window</th>
                <th className="py-2 pr-3 text-right font-medium">Revenue</th>
                <th className="py-2 pr-3 text-right font-medium">Share</th>
                <th className="py-2 pr-3 text-right font-medium">Occ</th>
                <th className="py-2 pr-3 text-right font-medium">ADR</th>
                <th className="py-2 pr-3 text-right font-medium">RevPAR</th>
                <th className="py-2 pr-3 text-right font-medium">GOPPAR</th>
                <th className="py-2 text-right font-medium">Drill-Through</th>
              </tr>
            </thead>
            <tbody>
              {data.properties.map((row) => (
                <tr key={row.property_id} className="border-b border-border/60">
                  <td className="py-2 pr-3">
                    <div className="font-medium text-ink">{row.property_name}</div>
                    <div className="text-xs text-ink-muted">
                      {row.property_id} · {row.fiscal_calendar}
                    </div>
                  </td>
                  <td className="py-2 pr-3 font-mono text-xs text-ink-muted">
                    {row.window_start && row.window_end
                      ? `${row.window_start} – ${row.window_end}`
                      : row.excluded_reason ?? '—'}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono text-xs text-ink">
                    {fmtMoney(row.total_operating_revenue)}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono text-xs text-ink-muted">
                    {row.revenue_share_pct ? `${row.revenue_share_pct}%` : '—'}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono text-xs text-ink">
                    {fmtPct(row.occupancy)}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono text-xs text-ink">
                    {fmtMoney(row.adr)}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono text-xs font-semibold text-ink">
                    {fmtMoney(row.revpar)}
                  </td>
                  <td className="py-2 pr-3 text-right font-mono text-xs text-ink">
                    {row.gop_suppressed ? 'Withheld' : fmtMoney(row.goppar)}
                  </td>
                  <td className="py-2 text-right text-xs">
                    {row.window_start && row.window_end ? (
                      <span className="inline-flex gap-2">
                        <Link
                          to="/sos"
                          search={{
                            property: row.property_id,
                            from: row.window_start,
                            to: row.window_end,
                          }}
                          className="text-brand-600 hover:underline"
                        >
                          SOS
                        </Link>
                        <Link to="/performance" className="text-brand-600 hover:underline">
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
        <h2 className="mb-3 text-sm font-semibold text-ink">
          Consolidated USALI Operating Statement
        </h2>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-border text-xs text-ink-muted">
                <th className="py-1.5 pr-3 font-medium">USALI Section / Line Item</th>
                <th className="py-1.5 text-right font-medium">Consolidated Amount</th>
              </tr>
            </thead>
            <tbody>
              {data.consolidated_sos.operated_departments.map((dept) => (
                <tr key={dept.sub_category} className="border-b border-border/60">
                  <td className="py-1.5 pr-3 font-medium text-ink">{dept.sub_category}</td>
                  <td className="py-1.5 text-right font-mono text-xs text-ink">
                    {fmtMoney(dept.total)}
                  </td>
                </tr>
              ))}
              <tr className="border-b border-border/60">
                <td className="py-1.5 pr-3 text-ink-muted">Miscellaneous Income</td>
                <td className="py-1.5 text-right font-mono text-xs text-ink">
                  {fmtMoney(data.consolidated_sos.misc_income_total)}
                </td>
              </tr>
              <tr className="border-b border-border bg-surface-subtle/50 font-semibold">
                <td className="py-2 pr-3 text-ink">Total Operating Revenue</td>
                <td className="py-2 text-right font-mono text-xs text-ink">
                  {fmtMoney(data.consolidated_sos.total_operating_revenue)}
                </td>
              </tr>
              <tr className="border-b border-border/60">
                <td className="py-1.5 pr-3 text-ink-muted">Pass-Through Taxes</td>
                <td className="py-1.5 text-right font-mono text-xs text-ink">
                  {fmtMoney(data.consolidated_sos.taxes_total)}
                </td>
              </tr>
              <tr>
                <td className="py-1.5 pr-3 text-ink-muted">Settlements</td>
                <td className="py-1.5 text-right font-mono text-xs text-ink">
                  {fmtMoney(data.consolidated_sos.settlements_total)}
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
}: {
  label: string
  value: string
  note?: string
}) {
  return (
    <Card>
      <div className="flex items-center justify-between gap-1">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">{label}</p>
        {note && <Badge tone="neutral">{note}</Badge>}
      </div>
      <p className="mt-1 text-xl font-semibold text-ink">{value}</p>
    </Card>
  )
}
