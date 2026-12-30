import { useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'

import { getMe, getStrBenchmarks, uploadStrReport } from '../api/client'
import type {
  PropertyInfo,
  StrDailyPoint,
  StrDowRow,
  StrMetricCard,
  StrReconciliation,
  StrSegmentRow,
  StrWeeklyTrendPoint,
} from '../api/types'
import { UploadIcon } from '../components/icons'
import {
  Badge,
  Card,
  amountCellClass,
  amountHeadClass,
  cellClass,
  controlClass,
  headCellClass,
  sectionHeadClass,
  tableClass,
} from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'
import { usePropertyFormat } from '../lib/usePropertyFormat'
import { fmtDate } from '../lib/format'
import { hasRole } from '../lib/roles'

// --- formatting helpers ------------------------------------------------------

const DOW_LABELS: Record<StrDowRow['day_of_week'], string> = {
  sun: 'Sun',
  mon: 'Mon',
  tue: 'Tue',
  wed: 'Wed',
  thu: 'Thu',
  fri: 'Fri',
  sat: 'Sat',
}

const SEGMENT_LABELS: Record<StrSegmentRow['segment'], string> = {
  total: 'Total',
  transient: 'Transient',
  group: 'Group',
  contract: 'Contract',
}

function propertyDisplayName(p: PropertyInfo | undefined): string | null {
  if (p === undefined) return null
  if (p.name === null) return p.property_id
  return p.name
    .toLowerCase()
    .replace(/(^|[\s(/-])[a-z]/g, (m) => m.toUpperCase())
}

function formatShortDate(iso: string | null | undefined, locale = 'en-US'): string {
  if (!iso) return '—'
  return fmtDate(iso, locale)
}

function formatCompactDate(iso: string, locale = 'en-US'): string {
  const d = new Date(`${iso}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso.slice(5)
  return d.toLocaleDateString(locale, {
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  })
}

function makeCurrencyFormatter(currency: string, locale = 'en-US'): Intl.NumberFormat {
  try {
    return new Intl.NumberFormat(locale, {
      style: 'currency',
      currency: currency || 'USD',
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })
  } catch {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency: 'USD',
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    })
  }
}

function formatOcc(value: string | null | undefined): string {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  return Number.isFinite(n) ? `${n.toFixed(1)}%` : '—'
}

function formatCurrency(
  value: string | null | undefined,
  formatter: Intl.NumberFormat,
): string {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  return Number.isFinite(n) ? formatter.format(n) : '—'
}

function formatIndex(value: string | null | undefined): string {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  return Number.isFinite(n) ? n.toFixed(1) : '—'
}

function formatSignedPct(value: string | null | undefined): {
  text: string
  positive: boolean | null
} {
  if (value === null || value === undefined) return { text: '—', positive: null }
  const n = Number(value)
  if (!Number.isFinite(n)) return { text: '—', positive: null }
  const sign = n > 0 ? '+' : ''
  return { text: `${sign}${n.toFixed(1)}%`, positive: n === 0 ? null : n > 0 }
}

function formatDiff(
  value: string | null | undefined,
  kind: 'occ' | 'money',
  formatter: Intl.NumberFormat,
): string {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  if (!Number.isFinite(n)) return '—'
  if (kind === 'occ') {
    const sign = n > 0 ? '+' : ''
    return `${sign}${n.toFixed(2)} pts`
  }
  const absFormatted = formatter.format(Math.abs(n))
  if (n > 0) return `+${absFormatted}`
  if (n < 0) return `-${absFormatted}`
  return absFormatted
}

function indexBadgeClass(value: string | null | undefined): string {
  if (value === null || value === undefined) {
    return 'border-line bg-surface-sunken text-ink-muted'
  }
  const n = Number(value)
  if (!Number.isFinite(n)) return 'border-line bg-surface-sunken text-ink-muted'
  if (n >= 100) return 'border-ok-green/25 bg-ok-green-soft text-ok-green'
  if (n >= 95) return 'border-warn-amber/25 bg-warn-amber-soft text-warn-amber'
  return 'border-danger-red/25 bg-danger-red-soft text-danger-red'
}

function indexBandLabel(value: string | null | undefined): string {
  if (value === null || value === undefined) return ''
  const n = Number(value)
  if (!Number.isFinite(n)) return ''
  if (n >= 100) return 'Outperforming fair share'
  if (n >= 95) return 'Near fair share'
  return 'Below fair share'
}

function parseNumeric(value: string | null | undefined): number | null {
  if (value === null || value === undefined) return null
  const n = Number(value)
  return Number.isFinite(n) ? n : null
}

// --- small UI pieces ---------------------------------------------------------

function YoyPill({ value }: { value: string | null | undefined }) {
  const { text, positive } = formatSignedPct(value)
  if (positive === null) {
    return (
      <span className="inline-flex items-center rounded-full bg-surface-sunken px-2 py-0.5 font-mono text-[11px] font-medium tabular-nums text-ink-muted">
        {text}
      </span>
    )
  }
  return (
    <span
      className={`inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 font-mono text-[11px] font-semibold tabular-nums ${
        positive
          ? 'bg-ok-green-soft text-ok-green'
          : 'bg-danger-red-soft text-danger-red'
      }`}
    >
      <span aria-hidden="true" className="text-[9px]">
        {positive ? '▲' : '▼'}
      </span>
      {text}
    </span>
  )
}

function RankPill({
  position,
  total,
}: {
  position: number | null | undefined
  total: number | null | undefined
}) {
  if (position == null || total == null) return null
  return (
    <span className="inline-flex items-center rounded-full border border-accent/25 bg-accent-soft px-2.5 py-0.5 text-xs font-semibold tabular-nums text-accent-ink">
      #{position} of {total}
    </span>
  )
}

function IndexPill({
  code,
  value,
  size = 'sm',
}: {
  code?: string
  value: string | null | undefined
  size?: 'sm' | 'lg'
}) {
  const sizeClass =
    size === 'lg'
      ? 'px-3 py-1 text-base font-bold'
      : 'px-2 py-0.5 text-xs font-semibold'
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border tabular-nums ${sizeClass} ${indexBadgeClass(value)}`}
    >
      {code !== undefined && <span className="text-[0.8em] opacity-80">{code}</span>}
      <span>{formatIndex(value)}</span>
    </span>
  )
}

// --- Hero KPI Card -----------------------------------------------------------

function HeroMetricCard({
  title,
  indexCode,
  kind,
  card,
  currencyFormatter,
}: {
  title: string
  indexCode: 'MPI' | 'ARI' | 'RGI'
  kind: 'occ' | 'money'
  card: StrMetricCard | null
  currencyFormatter: Intl.NumberFormat
}) {
  const fmt = (v: string | null | undefined) =>
    kind === 'occ' ? formatOcc(v) : formatCurrency(v, currencyFormatter)

  const band = indexBandLabel(card?.index_value)

  return (
    <Card role="region" aria-label={`${title} ${indexCode}`} className="flex flex-col gap-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <p className={sectionHeadClass}>
            {title} · {indexCode}
          </p>
          {band !== '' && (
            <p className="mt-0.5 text-xs text-ink-muted">{band}</p>
          )}
        </div>
        <RankPill position={card?.rank_position} total={card?.rank_total} />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <IndexPill code={indexCode} value={card?.index_value} size="lg" />
        <div className="flex items-center gap-1.5 text-xs text-ink-muted">
          <span>Index YoY</span>
          <YoyPill value={card?.index_yoy_pct} />
        </div>
      </div>

      <dl className="grid grid-cols-2 gap-3 border-t border-line pt-3">
        <div className="flex flex-col gap-1">
          <dt className="text-xs font-medium text-ink-muted">My Property</dt>
          <dd className="text-xl font-bold tabular-nums tracking-tight text-ink">
            {fmt(card?.my_value)}
          </dd>
          <dd className="flex items-center gap-1.5 text-[11px] text-ink-muted">
            <span>YoY</span>
            <YoyPill value={card?.my_yoy_pct} />
          </dd>
        </div>
        <div className="flex flex-col gap-1 border-l border-line pl-3">
          <dt className="text-xs font-medium text-ink-muted">Comp Set</dt>
          <dd className="text-xl font-bold tabular-nums tracking-tight text-ink">
            {fmt(card?.comp_set_value)}
          </dd>
          <dd className="flex items-center gap-1.5 text-[11px] text-ink-muted">
            <span>YoY</span>
            <YoyPill value={card?.comp_set_yoy_pct} />
          </dd>
        </div>
      </dl>
    </Card>
  )
}

// --- Pure-SVG Index Trend Chart ----------------------------------------------

interface ChartPoint {
  key: string
  label: string
  detailLabel: string
  mpi: number | null
  ari: number | null
  rgi: number | null
  rankLabel?: string
}

function buildLinePath(
  coords: ({ x: number; y: number } | null)[],
): string {
  const parts: string[] = []
  let penDown = false
  for (const pt of coords) {
    if (pt === null) {
      penDown = false
      continue
    }
    parts.push(`${penDown ? 'L' : 'M'}${pt.x.toFixed(1)},${pt.y.toFixed(1)}`)
    penDown = true
  }
  return parts.join(' ')
}

function IndexTrendChart({
  mode,
  onModeChange,
  weeklyTrend,
  dailySeries,
}: {
  mode: 'weekly' | 'daily'
  onModeChange: (next: 'weekly' | 'daily') => void
  weeklyTrend: StrWeeklyTrendPoint[]
  dailySeries: StrDailyPoint[]
}) {
  const { locale } = usePropertyFormat()
  const [activeIdx, setActiveIdx] = useState<number | null>(null)

  const points: ChartPoint[] = useMemo(() => {
    if (mode === 'weekly') {
      return weeklyTrend.map((w) => ({
        key: w.week_end,
        label: formatCompactDate(w.week_end, locale),
        detailLabel: `Wk ${formatCompactDate(w.week_start, locale)} – ${formatShortDate(w.week_end, locale)}`,
        mpi: parseNumeric(w.mpi),
        ari: parseNumeric(w.ari),
        rgi: parseNumeric(w.rgi),
        rankLabel:
          w.revpar_rank_position != null && w.revpar_rank_total != null
            ? `#${w.revpar_rank_position} of ${w.revpar_rank_total}`
            : undefined,
      }))
    }
    return dailySeries.map((d) => ({
      key: d.business_date,
      label: formatCompactDate(d.business_date, locale),
      detailLabel: formatShortDate(d.business_date, locale),
      mpi: parseNumeric(d.mpi),
      ari: parseNumeric(d.ari),
      rgi: parseNumeric(d.rgi),
    }))
  }, [mode, weeklyTrend, dailySeries, locale])

  const W = 680
  const H = 240
  const PAD = { top: 18, right: 20, bottom: 32, left: 46 }
  const innerW = W - PAD.left - PAD.right
  const innerH = H - PAD.top - PAD.bottom

  const allValues = points
    .flatMap((p) => [p.mpi, p.ari, p.rgi])
    .filter((v): v is number => v !== null)

  const rawMin = allValues.length > 0 ? Math.min(92, ...allValues) : 80
  const rawMax = allValues.length > 0 ? Math.max(108, ...allValues) : 120
  const yMin = Math.floor((rawMin - 4) / 5) * 5
  const yMax = Math.ceil((rawMax + 4) / 5) * 5
  const ySpan = Math.max(10, yMax - yMin)

  const yPos = (v: number) => PAD.top + innerH * (1 - (v - yMin) / ySpan)
  const xPos = (i: number) =>
    points.length <= 1
      ? PAD.left + innerW / 2
      : PAD.left + (i / (points.length - 1)) * innerW

  const yTicks = useMemo(() => {
    const mid = Math.round((yMin + yMax) / 2)
    const set = new Set<number>([yMin, mid, 100, yMax])
    return Array.from(set).sort((a, b) => a - b)
  }, [yMin, yMax])

  const mpiPath = buildLinePath(
    points.map((p, i) => (p.mpi === null ? null : { x: xPos(i), y: yPos(p.mpi) })),
  )
  const ariPath = buildLinePath(
    points.map((p, i) => (p.ari === null ? null : { x: xPos(i), y: yPos(p.ari) })),
  )
  const rgiPath = buildLinePath(
    points.map((p, i) => (p.rgi === null ? null : { x: xPos(i), y: yPos(p.rgi) })),
  )

  const clampedActive =
    activeIdx !== null && activeIdx < points.length ? activeIdx : null
  const activePoint = clampedActive !== null ? points[clampedActive] : undefined
  const labelStride = Math.max(1, Math.ceil(points.length / 8))
  const hitWidth = points.length > 1 ? innerW / (points.length - 1) : innerW

  return (
    <Card role="region" aria-label="Index trend">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className={sectionHeadClass}>Index Trend (MPI · ARI · RGI)</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            {mode === 'weekly'
              ? 'Weekly comp-set index history against 100 fair-share parity.'
              : 'Daily comp-set index series against 100 fair-share parity.'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-3 text-xs text-ink-muted">
            <span className="inline-flex items-center gap-1.5">
              <span
                aria-hidden="true"
                className="inline-block size-2.5 rounded-full bg-cat-1"
              />
              MPI
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span
                aria-hidden="true"
                className="inline-block size-2.5 rounded-full bg-cat-3"
              />
              ARI
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span
                aria-hidden="true"
                className="inline-block size-2.5 rounded-full bg-cat-2"
              />
              RGI
            </span>
            <span className="inline-flex items-center gap-1.5">
              <svg width="16" height="6" aria-hidden="true">
                <line
                  x1="0"
                  y1="3"
                  x2="16"
                  y2="3"
                  strokeWidth="1.5"
                  strokeDasharray="4 3"
                  className="stroke-ink-muted"
                />
              </svg>
              100 Fair Share
            </span>
          </div>

          <div
            role="group"
            aria-label="Chart series mode"
            className="inline-flex rounded-control border border-line bg-surface-sunken p-0.5 text-xs font-medium"
          >
            <button
              type="button"
              aria-pressed={mode === 'weekly'}
              onClick={() => {
                setActiveIdx(null)
                onModeChange('weekly')
              }}
              className={`rounded-md px-2.5 py-1 transition-colors ${
                mode === 'weekly'
                  ? 'bg-surface-raised font-semibold text-ink shadow-xs'
                  : 'text-ink-muted hover:text-ink'
              }`}
            >
              Weekly Trend
            </button>
            <button
              type="button"
              aria-pressed={mode === 'daily'}
              onClick={() => {
                setActiveIdx(null)
                onModeChange('daily')
              }}
              className={`rounded-md px-2.5 py-1 transition-colors ${
                mode === 'daily'
                  ? 'bg-surface-raised font-semibold text-ink shadow-xs'
                  : 'text-ink-muted hover:text-ink'
              }`}
            >
              Daily Series
            </button>
          </div>
        </div>
      </div>

      {points.length === 0 ? (
        <p className="py-10 text-center text-sm text-ink-muted">
          No {mode === 'weekly' ? 'weekly' : 'daily'} index points available yet.
        </p>
      ) : (
        <div className="relative" onMouseLeave={() => setActiveIdx(null)}>
          {activePoint !== undefined && clampedActive !== null && (
            <div
              role="status"
              aria-live="polite"
              style={{
                left: `${Math.min(82, Math.max(18, (xPos(clampedActive) / W) * 100))}%`,
              }}
              className="pointer-events-none absolute top-1 z-10 -translate-x-1/2 rounded-lg border border-line bg-surface-raised/95 px-3 py-2 text-xs shadow-card backdrop-blur"
            >
              <p className="font-semibold tabular-nums text-ink">
                {activePoint.detailLabel}
              </p>
              <div className="mt-1 flex flex-col gap-0.5 tabular-nums text-ink-muted">
                <span className="flex items-center justify-between gap-4">
                  <span>MPI</span>
                  <strong className="font-semibold text-ink">
                    {activePoint.mpi === null ? '—' : activePoint.mpi.toFixed(1)}
                  </strong>
                </span>
                <span className="flex items-center justify-between gap-4">
                  <span>ARI</span>
                  <strong className="font-semibold text-ink">
                    {activePoint.ari === null ? '—' : activePoint.ari.toFixed(1)}
                  </strong>
                </span>
                <span className="flex items-center justify-between gap-4">
                  <span>RGI</span>
                  <strong className="font-semibold text-ink">
                    {activePoint.rgi === null ? '—' : activePoint.rgi.toFixed(1)}
                  </strong>
                </span>
                {activePoint.rankLabel !== undefined && (
                  <span className="flex items-center justify-between gap-4 border-t border-line pt-0.5">
                    <span>RevPAR Rank</span>
                    <strong className="font-semibold text-accent-ink">
                      {activePoint.rankLabel}
                    </strong>
                  </span>
                )}
              </div>
            </div>
          )}

          <svg
            viewBox={`0 0 ${W} ${H}`}
            className="w-full"
            role="img"
            aria-label={
              mode === 'weekly'
                ? 'STR weekly MPI, ARI, and RGI index trend chart with 100 fair-share reference line'
                : 'STR daily MPI, ARI, and RGI index series chart with 100 fair-share reference line'
            }
          >
            {/* Horizontal grid lines */}
            {yTicks.map((tick) => {
              const isFairShare = tick === 100
              const y = yPos(tick)
              return (
                <g key={tick}>
                  <line
                    x1={PAD.left}
                    x2={W - PAD.right}
                    y1={y}
                    y2={y}
                    className={isFairShare ? 'stroke-ink-muted' : 'stroke-line'}
                    strokeWidth={isFairShare ? 1.4 : 1}
                    strokeDasharray={isFairShare ? '5 4' : undefined}
                  />
                  <text
                    x={PAD.left - 8}
                    y={y + 3.5}
                    textAnchor="end"
                    className={`text-[10px] tabular-nums ${
                      isFairShare
                        ? 'fill-ink font-semibold'
                        : 'fill-ink-faint'
                    }`}
                  >
                    {tick}
                  </text>
                </g>
              )
            })}

            {/* Fair Share label on right edge of 100 line */}
            <text
              x={W - PAD.right}
              y={yPos(100) - 5}
              textAnchor="end"
              className="fill-ink-muted text-[9.5px] font-semibold"
            >
              Fair Share (100)
            </text>

            {/* Bottom axis line */}
            <line
              x1={PAD.left}
              x2={W - PAD.right}
              y1={PAD.top + innerH}
              y2={PAD.top + innerH}
              className="stroke-line-strong"
              strokeWidth={1}
            />

            {/* Active vertical guide */}
            {clampedActive !== null && (
              <line
                x1={xPos(clampedActive)}
                x2={xPos(clampedActive)}
                y1={PAD.top}
                y2={PAD.top + innerH}
                className="stroke-accent/40"
                strokeWidth={1}
                strokeDasharray="3 3"
              />
            )}

            {/* Series paths */}
            {mpiPath !== '' && (
              <path
                d={mpiPath}
                fill="none"
                strokeWidth={2.2}
                strokeLinecap="round"
                strokeLinejoin="round"
                className="stroke-cat-1"
              />
            )}
            {ariPath !== '' && (
              <path
                d={ariPath}
                fill="none"
                strokeWidth={2.2}
                strokeLinecap="round"
                strokeLinejoin="round"
                className="stroke-cat-3"
              />
            )}
            {rgiPath !== '' && (
              <path
                d={rgiPath}
                fill="none"
                strokeWidth={2.5}
                strokeLinecap="round"
                strokeLinejoin="round"
                className="stroke-cat-2"
              />
            )}

            {/* Interactive columns + data points + X labels */}
            {points.map((pt, i) => {
              const cx = xPos(i)
              const isActive = clampedActive === i
              const showXLabel =
                i === 0 || i === points.length - 1 || i % labelStride === 0
              const dotR = isActive ? 4.5 : points.length > 20 ? 2.2 : 3.2
              return (
                <g
                  key={pt.key}
                  tabIndex={0}
                  onMouseEnter={() => setActiveIdx(i)}
                  onFocus={() => setActiveIdx(i)}
                  onBlur={() => setActiveIdx((cur) => (cur === i ? null : cur))}
                  className="cursor-pointer focus:outline-none"
                >
                  <rect
                    x={Math.max(PAD.left, cx - hitWidth / 2)}
                    y={PAD.top}
                    width={hitWidth}
                    height={innerH}
                    fill="transparent"
                  />
                  {pt.mpi !== null && (
                    <circle
                      cx={cx}
                      cy={yPos(pt.mpi)}
                      r={dotR}
                      className="fill-cat-1"
                    >
                      <title>{`${pt.detailLabel} · MPI ${pt.mpi.toFixed(1)}`}</title>
                    </circle>
                  )}
                  {pt.ari !== null && (
                    <circle
                      cx={cx}
                      cy={yPos(pt.ari)}
                      r={dotR}
                      className="fill-cat-3"
                    >
                      <title>{`${pt.detailLabel} · ARI ${pt.ari.toFixed(1)}`}</title>
                    </circle>
                  )}
                  {pt.rgi !== null && (
                    <circle
                      cx={cx}
                      cy={yPos(pt.rgi)}
                      r={dotR}
                      className="fill-cat-2"
                    >
                      <title>{`${pt.detailLabel} · RGI ${pt.rgi.toFixed(1)}`}</title>
                    </circle>
                  )}
                  {showXLabel && (
                    <text
                      x={cx}
                      y={H - 10}
                      textAnchor="middle"
                      className="fill-ink-faint text-[9.5px] tabular-nums"
                    >
                      {pt.label}
                    </text>
                  )}
                </g>
              )
            })}
          </svg>
        </div>
      )}
    </Card>
  )
}

// --- Day-of-Week Comp-Set Table ----------------------------------------------

function DowTable({
  rows,
  windowLabel,
  currencyFormatter,
}: {
  rows: StrDowRow[]
  windowLabel: string
  currencyFormatter: Intl.NumberFormat
}) {
  const { strongestDay, weakestDay } = useMemo(() => {
    const scored = rows
      .map((r) => ({
        day: r.day_of_week,
        rgi: parseNumeric(r.revpar?.index_value),
      }))
      .filter((x): x is { day: StrDowRow['day_of_week']; rgi: number } => x.rgi !== null)

    if (scored.length < 2) {
      return { strongestDay: null, weakestDay: null }
    }
    let max = scored[0]!
    let min = scored[0]!
    for (const s of scored) {
      if (s.rgi > max.rgi) max = s
      if (s.rgi < min.rgi) min = s
    }
    if (max.day === min.day) {
      return { strongestDay: null, weakestDay: null }
    }
    return { strongestDay: max.day, weakestDay: min.day }
  }, [rows])

  return (
    <Card role="region" aria-label="Day of week performance">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <h2 className={sectionHeadClass}>Day-of-Week Comp-Set Performance</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            {windowLabel} · weekday vs. weekend pricing &amp; share diagnostics
          </p>
        </div>
      </div>

      {rows.length === 0 ? (
        <p className="text-sm text-ink-muted">No day-of-week breakdown available for this period.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className={`${tableClass} border-collapse`}>
            <thead>
              <tr className="border-b border-line">
                <th className={headCellClass}>Day</th>
                <th className={amountHeadClass}>Occ (My / Comp)</th>
                <th className={amountHeadClass}>MPI</th>
                <th className={amountHeadClass}>ADR (My / Comp)</th>
                <th className={amountHeadClass}>ARI</th>
                <th className={amountHeadClass}>RevPAR (My / Comp)</th>
                <th className={amountHeadClass}>RGI</th>
                <th className={amountHeadClass}>RevPAR Rank</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const isStrongest = row.day_of_week === strongestDay
                const isWeakest = row.day_of_week === weakestDay
                const rowTint = isStrongest
                  ? 'bg-ok-green-soft/35'
                  : isWeakest
                    ? 'bg-danger-red-soft/30'
                    : 'hover:bg-surface-sunken/40'
                return (
                  <tr
                    key={row.day_of_week}
                    className={`border-b border-line/70 transition-colors ${rowTint}`}
                  >
                    <td className={`${cellClass} font-semibold text-ink whitespace-nowrap`}>
                      <div className="flex items-center gap-2">
                        <span>{DOW_LABELS[row.day_of_week]}</span>
                        {isStrongest && <Badge tone="ok">Strongest</Badge>}
                        {isWeakest && <Badge tone="danger">Weakest</Badge>}
                      </div>
                    </td>
                    <td className={amountCellClass}>
                      <span className="font-medium text-ink">
                        {formatOcc(row.occupancy?.my_value)}
                      </span>
                      <span className="text-ink-muted">
                        {' '}
                        / {formatOcc(row.occupancy?.comp_set_value)}
                      </span>
                    </td>
                    <td className={amountCellClass}>
                      <IndexPill value={row.occupancy?.index_value} />
                    </td>
                    <td className={amountCellClass}>
                      <span className="font-medium text-ink">
                        {formatCurrency(row.adr?.my_value, currencyFormatter)}
                      </span>
                      <span className="text-ink-muted">
                        {' '}
                        / {formatCurrency(row.adr?.comp_set_value, currencyFormatter)}
                      </span>
                    </td>
                    <td className={amountCellClass}>
                      <IndexPill value={row.adr?.index_value} />
                    </td>
                    <td className={amountCellClass}>
                      <span className="font-medium text-ink">
                        {formatCurrency(row.revpar?.my_value, currencyFormatter)}
                      </span>
                      <span className="text-ink-muted">
                        {' '}
                        / {formatCurrency(row.revpar?.comp_set_value, currencyFormatter)}
                      </span>
                    </td>
                    <td className={amountCellClass}>
                      <IndexPill value={row.revpar?.index_value} />
                    </td>
                    <td className={amountCellClass}>
                      {row.revpar?.rank_position != null &&
                      row.revpar?.rank_total != null ? (
                        <RankPill
                          position={row.revpar.rank_position}
                          total={row.revpar.rank_total}
                        />
                      ) : (
                        <span className="text-ink-muted">—</span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

// --- Segmentation Table ------------------------------------------------------

function SegmentationTable({
  rows,
  windowLabel,
  currencyFormatter,
}: {
  rows: StrSegmentRow[]
  windowLabel: string
  currencyFormatter: Intl.NumberFormat
}) {
  return (
    <Card role="region" aria-label="Segmentation breakdown">
      <div className="mb-3">
        <h2 className={sectionHeadClass}>Segmentation Breakdown</h2>
        <p className="mt-0.5 text-xs text-ink-muted">
          {windowLabel} · Transient, Group, and Contract splits (dashes indicate comp set does not report segment splits)
        </p>
      </div>

      {rows.length === 0 ? (
        <p className="text-sm text-ink-muted">No segmentation rows recorded for this period.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className={`${tableClass} border-collapse`}>
            <thead>
              <tr className="border-b border-line">
                <th className={headCellClass}>Segment</th>
                <th className={amountHeadClass}>Occ (My / Comp)</th>
                <th className={amountHeadClass}>MPI</th>
                <th className={amountHeadClass}>ADR (My / Comp)</th>
                <th className={amountHeadClass}>ARI</th>
                <th className={amountHeadClass}>RevPAR (My / Comp)</th>
                <th className={amountHeadClass}>RGI</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const isTotal = row.segment === 'total'
                return (
                  <tr
                    key={row.segment}
                    className={`border-b border-line/70 ${
                      isTotal ? 'bg-surface-sunken/50 font-semibold' : 'hover:bg-surface-sunken/30'
                    }`}
                  >
                    <td className={`${cellClass} text-ink whitespace-nowrap`}>
                      {SEGMENT_LABELS[row.segment]}
                    </td>
                    <td className={amountCellClass}>
                      <span className="text-ink">{formatOcc(row.occupancy?.my_value)}</span>
                      <span className="text-ink-muted">
                        {' '}
                        / {formatOcc(row.occupancy?.comp_set_value)}
                      </span>
                    </td>
                    <td className={amountCellClass}>
                      {row.occupancy?.index_value != null ? (
                        <IndexPill value={row.occupancy.index_value} />
                      ) : (
                        <span className="text-ink-muted">—</span>
                      )}
                    </td>
                    <td className={amountCellClass}>
                      <span className="text-ink">
                        {formatCurrency(row.adr?.my_value, currencyFormatter)}
                      </span>
                      <span className="text-ink-muted">
                        {' '}
                        / {formatCurrency(row.adr?.comp_set_value, currencyFormatter)}
                      </span>
                    </td>
                    <td className={amountCellClass}>
                      {row.adr?.index_value != null ? (
                        <IndexPill value={row.adr.index_value} />
                      ) : (
                        <span className="text-ink-muted">—</span>
                      )}
                    </td>
                    <td className={amountCellClass}>
                      <span className="text-ink">
                        {formatCurrency(row.revpar?.my_value, currencyFormatter)}
                      </span>
                      <span className="text-ink-muted">
                        {' '}
                        / {formatCurrency(row.revpar?.comp_set_value, currencyFormatter)}
                      </span>
                    </td>
                    <td className={amountCellClass}>
                      {row.revpar?.index_value != null ? (
                        <IndexPill value={row.revpar.index_value} />
                      ) : (
                        <span className="text-ink-muted">—</span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

// --- STAR vs. PMS Reconciliation Card ----------------------------------------

function ReconciliationCard({
  reconciliation,
  weekStart,
  weekEnd,
  currencyFormatter,
}: {
  reconciliation: StrReconciliation
  weekStart: string | null
  weekEnd: string | null
  currencyFormatter: Intl.NumberFormat
}) {
  return (
    <Card role="region" aria-label="STAR vs PMS reconciliation">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className={sectionHeadClass}>STAR vs. PMS Reconciliation</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Compares STAR My Property against platform-computed PMS figures
            {weekStart && weekEnd ? ` (${weekStart} – ${weekEnd})` : ''}.
          </p>
        </div>
        {reconciliation.available && reconciliation.basis && (
          <Badge tone="neutral">Basis: {reconciliation.basis}</Badge>
        )}
      </div>

      {!reconciliation.available ? (
        <p className="text-sm text-ink-muted">
          {reconciliation.reason ??
            'Reconciliation unavailable: no overlapping PMS daily statistics for this week yet or room inventory is not configured.'}
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className={`${tableClass} border-collapse`}>
            <thead>
              <tr className="border-b border-line">
                <th className={headCellClass}>Metric</th>
                <th className={amountHeadClass}>STAR My Property</th>
                <th className={amountHeadClass}>PMS Computed</th>
                <th className={amountHeadClass}>Variance (STAR − PMS)</th>
              </tr>
            </thead>
            <tbody>
              <tr className="border-b border-line/70">
                <td className={`${cellClass} font-medium text-ink`}>Occupancy</td>
                <td className={amountCellClass}>
                  {formatOcc(reconciliation.star_occupancy)}
                </td>
                <td className={amountCellClass}>
                  {formatOcc(reconciliation.pms_occupancy)}
                </td>
                <td className={`${amountCellClass} font-semibold text-ink`}>
                  {formatDiff(reconciliation.occupancy_diff, 'occ', currencyFormatter)}
                </td>
              </tr>
              <tr className="border-b border-line/70">
                <td className={`${cellClass} font-medium text-ink`}>ADR</td>
                <td className={amountCellClass}>
                  {formatCurrency(reconciliation.star_adr, currencyFormatter)}
                </td>
                <td className={amountCellClass}>
                  {formatCurrency(reconciliation.pms_adr, currencyFormatter)}
                </td>
                <td className={`${amountCellClass} font-semibold text-ink`}>
                  {formatDiff(reconciliation.adr_diff, 'money', currencyFormatter)}
                </td>
              </tr>
              <tr>
                <td className={`${cellClass} font-medium text-ink`}>RevPAR</td>
                <td className={amountCellClass}>
                  {formatCurrency(reconciliation.star_revpar, currencyFormatter)}
                </td>
                <td className={amountCellClass}>
                  {formatCurrency(reconciliation.pms_revpar, currencyFormatter)}
                </td>
                <td className={`${amountCellClass} font-semibold text-ink`}>
                  {formatDiff(reconciliation.revpar_diff, 'money', currencyFormatter)}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

// --- Page --------------------------------------------------------------------

export default function BenchmarksPage() {
  const queryClient = useQueryClient()
  const { property, selected } = useGlobalProperty()
  const { currency: propCurrency, locale } = usePropertyFormat()
  const fileInputRef = useRef<HTMLInputElement>(null)

  const meQuery = useQuery({ queryKey: ['me'], queryFn: getMe })
  const canUpload = hasRole(meQuery.data, 'org_admin', 'property_gm')

  // Scope selected week to the active property so switching properties never
  // requests a week_end belonging to another hotel.
  const [weekPick, setWeekPick] = useState<{ key: string; weekEnd: string } | null>(null)
  if (weekPick !== null && weekPick.key !== property) setWeekPick(null)
  const selectedWeekEnd =
    weekPick !== null && weekPick.key === property ? weekPick.weekEnd : undefined

  const [windowMode, setWindowMode] = useState<'weekly' | 'running_28d'>('weekly')
  const [chartMode, setChartMode] = useState<'weekly' | 'daily'>('weekly')
  const [uploadNotice, setUploadNotice] = useState<{
    tone: 'ok' | 'danger'
    message: string
  } | null>(null)

  const benchmarksQuery = useQuery({
    queryKey: ['str-benchmarks', property, selectedWeekEnd ?? 'latest'],
    queryFn: () => getStrBenchmarks(property!, selectedWeekEnd),
    enabled: property !== undefined,
  })

  const uploadMutation = useMutation({
    mutationFn: (file: File) => uploadStrReport(property!, file),
    onSuccess: (res) => {
      if (property !== undefined) {
        setWeekPick({ key: property, weekEnd: res.week_end })
      }
      setUploadNotice({
        tone: 'ok',
        message: res.duplicate
          ? `Weekly STAR report ending ${formatShortDate(res.week_end, locale)} was already ingested (duplicate skipped).`
          : `Uploaded Weekly STAR report (${res.week_start} – ${res.week_end}, ${res.row_count} benchmark facts).`,
      })
      void queryClient.invalidateQueries({ queryKey: ['str-benchmarks'] })
    },
    onError: (err) => {
      setUploadNotice({
        tone: 'danger',
        message: `Upload failed: ${errorMessage(err)}`,
      })
    },
  })

  function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file || !property) return
    setUploadNotice(null)
    uploadMutation.mutate(file)
  }

  function triggerUploadPicker() {
    fileInputRef.current?.click()
  }

  const data = benchmarksQuery.data
  const currencyFormatter = useMemo(
    () => makeCurrencyFormatter(data?.currency ?? propCurrency, locale),
    [data?.currency, propCurrency, locale],
  )

  const displayName = propertyDisplayName(selected)
  const activeTriplet =
    data !== undefined
      ? windowMode === 'weekly'
        ? data.weekly
        : data.running_28d
      : undefined
  const activeDow =
    data !== undefined
      ? windowMode === 'weekly'
        ? data.dow_weekly
        : data.dow_28d
      : []
  const activeSegments =
    data !== undefined
      ? windowMode === 'weekly'
        ? data.segmentation.weekly
        : data.segmentation.running_28d
      : []
  const windowLabel =
    windowMode === 'weekly'
      ? data?.selected_week_start && data?.selected_week_end
        ? `Selected Week (${data.selected_week_start} – ${data.selected_week_end})`
        : 'Selected Week'
      : data?.selected_week_end
        ? `Running 28 Days ending ${data.selected_week_end}`
        : 'Running 28 Days'

  return (
    <div className="flex flex-col gap-5">
      {/* Hidden file input shared by header & empty-state upload buttons */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        aria-label="Upload Weekly STAR workbook"
        className="sr-only"
        onChange={handleFileChange}
      />

      {/* Header bar */}
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="flex flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-xl font-semibold text-ink">
              STR Benchmarks{displayName ? ` · ${displayName}` : ''}
            </h1>
            {data?.str_property_id && (
              <Badge tone="info">STR ID {data.str_property_id}</Badge>
            )}
            {data?.comp_set_size != null && (
              <Badge tone="neutral">Comp Set: {data.comp_set_size}</Badge>
            )}
          </div>
          <p className="text-sm text-ink-muted">
            Weekly STAR comp-set indexes (MPI, ARI, RGI), rank positioning, day-of-week share, and PMS reconciliation.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          {data?.has_data && data.available_weeks.length > 0 && (
            <label className="flex items-center gap-2 text-xs font-medium text-ink-muted">
              <span className="sr-only">Report week</span>
              <select
                aria-label="Report week"
                className={controlClass}
                value={selectedWeekEnd ?? data.selected_week_end ?? ''}
                onChange={(e) => {
                  if (property !== undefined && e.target.value !== '') {
                    setWeekPick({ key: property, weekEnd: e.target.value })
                  }
                }}
              >
                {data.available_weeks.map((wk) => (
                  <option key={wk.run_id} value={wk.week_end}>
                    Wk end {formatShortDate(wk.week_end, locale)} ({wk.week_start} – {wk.week_end})
                  </option>
                ))}
              </select>
            </label>
          )}

          {data?.has_data && (
            <div
              role="group"
              aria-label="Reporting window"
              className="inline-flex rounded-control border border-line bg-surface-sunken p-0.5 text-xs font-medium"
            >
              <button
                type="button"
                aria-pressed={windowMode === 'weekly'}
                onClick={() => setWindowMode('weekly')}
                className={`rounded-md px-2.5 py-1 transition-colors ${
                  windowMode === 'weekly'
                    ? 'bg-surface-raised font-semibold text-ink shadow-xs'
                    : 'text-ink-muted hover:text-ink'
                }`}
              >
                Selected Week
              </button>
              <button
                type="button"
                aria-pressed={windowMode === 'running_28d'}
                onClick={() => setWindowMode('running_28d')}
                className={`rounded-md px-2.5 py-1 transition-colors ${
                  windowMode === 'running_28d'
                    ? 'bg-surface-raised font-semibold text-ink shadow-xs'
                    : 'text-ink-muted hover:text-ink'
                }`}
              >
                Running 28 Days
              </button>
            </div>
          )}

          {canUpload && property !== undefined && (
            <button
              type="button"
              disabled={uploadMutation.isPending}
              onClick={triggerUploadPicker}
              className="inline-flex items-center gap-1.5 rounded-control bg-accent px-3 py-1.5 text-xs font-semibold text-accent-contrast transition-opacity hover:opacity-90 disabled:opacity-50"
            >
              <UploadIcon width={14} height={14} />
              {uploadMutation.isPending ? 'Uploading…' : 'Upload STAR .xlsx'}
            </button>
          )}
        </div>
      </header>

      {/* Upload feedback banner */}
      {uploadNotice !== null && (
        <div
          role={uploadNotice.tone === 'danger' ? 'alert' : 'status'}
          className={`flex items-center justify-between gap-3 rounded-card border px-4 py-2.5 text-sm ${
            uploadNotice.tone === 'ok'
              ? 'border-ok-green/30 bg-ok-green-soft text-ok-green'
              : 'border-danger-red/30 bg-danger-red-soft text-danger-red'
          }`}
        >
          <span className="font-medium">{uploadNotice.message}</span>
          <button
            type="button"
            onClick={() => setUploadNotice(null)}
            className="text-xs font-semibold underline opacity-80 hover:opacity-100"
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

      {property !== undefined && benchmarksQuery.isPending && (
        <Card>
          <p className="text-sm text-ink-muted">Loading STR benchmarks…</p>
        </Card>
      )}

      {property !== undefined && benchmarksQuery.isError && (
        <Card>
          <p className="text-sm text-danger-red">
            Failed to load STR benchmarks: {errorMessage(benchmarksQuery.error)}
          </p>
        </Card>
      )}

      {/* Empty state */}
      {property !== undefined && data !== undefined && !data.has_data && (
        <Card role="region" aria-label="No STR benchmarks yet" className="flex flex-col gap-4 py-8">
          <div className="max-w-2xl space-y-2">
            <h2 className="text-base font-semibold text-ink">
              No STR Weekly STAR reports yet
            </h2>
            <p className="text-sm leading-relaxed text-ink-muted">
              Bring your hotel&apos;s licensed STR Weekly STAR <code className="font-mono text-xs">.xlsx</code> workbooks into Open Hospitality to track MPI, ARI, RGI, Comp-Set Rank, and PMS reconciliation side by side.
            </p>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div className="rounded-xl border border-line bg-surface p-4">
              <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">
                Option 1 · Automatic Email Intake
              </p>
              <p className="mt-1.5 text-sm text-ink">
                Forward your Weekly STAR <code className="font-mono text-xs">.xlsx</code> emails directly to this hotel&apos;s{' '}
                <code className="font-mono text-xs">@intake.mandati.ai</code> address.
              </p>
              <div className="mt-3 flex flex-wrap gap-3 text-xs font-semibold">
                <Link to="/property-config" className="text-accent hover:underline">
                  View intake address in Property config →
                </Link>
                <Link to="/inbox" className="text-accent hover:underline">
                  Open Inbox →
                </Link>
              </div>
            </div>

            <div className="rounded-xl border border-line bg-surface p-4">
              <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">
                Option 2 · Direct Workbook Upload
              </p>
              <p className="mt-1.5 text-sm text-ink">
                Upload a Weekly STAR <code className="font-mono text-xs">.xlsx</code> file right here to parse Summary, Running 28-Day, and Daily by Month sheets immediately.
              </p>
              {canUpload && (
                <button
                  type="button"
                  disabled={uploadMutation.isPending}
                  onClick={triggerUploadPicker}
                  className="mt-3 inline-flex items-center gap-1.5 rounded-control bg-accent px-3 py-1.5 text-xs font-semibold text-accent-contrast transition-opacity hover:opacity-90 disabled:opacity-50"
                >
                  <UploadIcon width={14} height={14} />
                  {uploadMutation.isPending ? 'Uploading…' : 'Upload STAR .xlsx'}
                </button>
              )}
            </div>
          </div>
        </Card>
      )}

      {/* Populated state */}
      {property !== undefined && data !== undefined && data.has_data && activeTriplet && (
        <>
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <HeroMetricCard
              title="Occupancy"
              indexCode="MPI"
              kind="occ"
              card={activeTriplet.occupancy}
              currencyFormatter={currencyFormatter}
            />
            <HeroMetricCard
              title="ADR"
              indexCode="ARI"
              kind="money"
              card={activeTriplet.adr}
              currencyFormatter={currencyFormatter}
            />
            <HeroMetricCard
              title="RevPAR"
              indexCode="RGI"
              kind="money"
              card={activeTriplet.revpar}
              currencyFormatter={currencyFormatter}
            />
          </div>

          <IndexTrendChart
            mode={chartMode}
            onModeChange={setChartMode}
            weeklyTrend={data.weekly_trend}
            dailySeries={data.daily_series}
          />

          <DowTable
            rows={activeDow}
            windowLabel={windowLabel}
            currencyFormatter={currencyFormatter}
          />

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            <SegmentationTable
              rows={activeSegments}
              windowLabel={windowLabel}
              currencyFormatter={currencyFormatter}
            />
            <ReconciliationCard
              reconciliation={data.reconciliation}
              weekStart={data.selected_week_start}
              weekEnd={data.selected_week_end}
              currencyFormatter={currencyFormatter}
            />
          </div>
        </>
      )}
    </div>
  )
}
