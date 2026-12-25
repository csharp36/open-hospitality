import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'

import { getStrBenchmarks } from '../api/client'

function formatWeekEnd(iso: string | null): string {
  if (!iso) return ''
  const d = new Date(`${iso}T00:00:00Z`)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  })
}

function formatIndex(value: string | null | undefined): string {
  if (value === null || value === undefined) return '—'
  const n = Number(value)
  return Number.isFinite(n) ? n.toFixed(1) : '—'
}

function indexToneClass(value: string | null | undefined): string {
  if (value === null || value === undefined) {
    return 'border-line bg-surface-sunken text-ink-muted'
  }
  const n = Number(value)
  if (!Number.isFinite(n)) {
    return 'border-line bg-surface-sunken text-ink-muted'
  }
  if (n >= 100) return 'border-ok-green/25 bg-ok-green-soft text-ok-green'
  if (n >= 95) return 'border-warn-amber/25 bg-warn-amber-soft text-warn-amber'
  return 'border-danger-red/25 bg-danger-red-soft text-danger-red'
}

function IndexChip({ label, value }: { label: string; value: string | null | undefined }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold tabular-nums ${indexToneClass(value)}`}
    >
      <span className="opacity-80">{label}</span>
      <span>{formatIndex(value)}</span>
    </span>
  )
}

/**
 * Compact executive strip showing the latest STR Weekly STAR comp-set indexes
 * (MPI, ARI, RGI) and RevPAR Rank on the Dashboard and Performance pages.
 * Renders nothing while loading, on error, or when the property has no STR
 * reports yet so hotels without STR feeds stay completely uncluttered.
 */
export default function StrSummaryStrip({
  propertyId,
}: {
  propertyId: string | null | undefined
}) {
  const query = useQuery({
    queryKey: ['str-benchmarks', propertyId, 'latest'],
    queryFn: () => getStrBenchmarks(propertyId!),
    enabled: Boolean(propertyId),
    retry: false,
    staleTime: 60_000,
  })

  if (!propertyId || query.isPending || query.isError || !query.data?.has_data) {
    return null
  }

  const data = query.data
  const weekEndLabel = formatWeekEnd(data.selected_week_end)
  const mpi = data.weekly.occupancy?.index_value
  const ari = data.weekly.adr?.index_value
  const rgi = data.weekly.revpar?.index_value
  const rankPos = data.weekly.revpar?.rank_position
  const rankTotal = data.weekly.revpar?.rank_total

  return (
    <div
      role="region"
      aria-label="STR Comp-Set Summary"
      className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-line bg-surface-raised px-4 py-3 shadow-card"
    >
      <div className="flex flex-wrap items-center gap-2.5">
        <div className="flex items-center gap-2">
          <span
            aria-hidden="true"
            className="inline-block size-2 rounded-full bg-accent"
          />
          <span className="text-xs font-bold uppercase tracking-wider text-ink">
            STR Comp-Set
          </span>
          {weekEndLabel !== '' && (
            <span className="text-xs font-medium text-ink-muted">
              Wk end {weekEndLabel}
            </span>
          )}
        </div>

        <span aria-hidden="true" className="hidden h-4 w-px bg-line sm:inline-block" />

        <div className="flex flex-wrap items-center gap-1.5">
          <IndexChip label="MPI" value={mpi} />
          <IndexChip label="ARI" value={ari} />
          <IndexChip label="RGI" value={rgi} />
          {rankPos != null && rankTotal != null && (
            <span className="inline-flex items-center rounded-full border border-accent/25 bg-accent-soft px-2.5 py-0.5 text-xs font-semibold tabular-nums text-accent-ink">
              #{rankPos} of {rankTotal}
            </span>
          )}
        </div>
      </div>

      <Link
        to="/benchmarks"
        className="whitespace-nowrap text-xs font-semibold text-accent hover:underline"
      >
        View STR Benchmarks →
      </Link>
    </div>
  )
}
