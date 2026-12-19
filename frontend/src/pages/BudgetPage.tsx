import { useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  activateBudgetVersion,
  archiveBudgetVersion,
  cloneBudgetVersion,
  downloadBudgetTemplate,
  getBudgetVariance,
  getBudgetVersionDetail,
  getBudgetVersions,
  getMe,
  importBudgetFile,
  updateBudgetDraftLines,
} from '../api/client'
import type {
  BudgetVarianceRow,
  BudgetVersionDetail,
  BudgetVersionStatus,
  BudgetVersionSummary,
} from '../api/types'
import {
  amountHeadClass,
  Badge,
  Card,
  headCellClass,
  PageHeader,
  sectionHeadClass,
  tableClass,
  type BadgeTone,
} from '../components/ui'
import { errorMessage } from '../lib/errors'
import { fmtMoney, fmtStat } from '../lib/format'
import { useGlobalProperty } from '../lib/propertyContext'
import { hasRole } from '../lib/roles'

const PERIOD_NUMS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12] as const

function statusTone(v: BudgetVersionSummary): BadgeTone {
  if (v.is_baseline) return 'ok'
  if (v.status === 'draft') return 'info'
  if (v.status === 'active') return 'warn'
  return 'neutral'
}

function statusLabel(v: BudgetVersionSummary): string {
  if (v.is_baseline) return 'Reporting baseline'
  const labels: Record<BudgetVersionStatus, string> = {
    draft: 'Draft',
    active: 'Inactive',
    archived: 'Archived',
  }
  return labels[v.status]
}

function varianceColor(favorable: boolean | null): string {
  if (favorable === true) return 'text-ok-green'
  if (favorable === false) return 'text-danger-red'
  return 'text-ink-muted'
}

function formatCellValue(val: string | null, kind: string, code: string): string {
  if (val === null) return '—'
  if (kind === 'account' || kind === 'rollup' || code === 'ADR' || code === 'REVPAR') {
    return fmtMoney(val)
  }
  if (code === 'OCCUPANCY_PCT') return `${val}%`
  if (code === 'ROOMS_AVAILABLE' || code === 'ROOMS_OCCUPIED') return fmtStat(val)
  return val
}

function formatPct(pct: string | null): string {
  if (pct === null) return '—'
  const prefix = pct.startsWith('-') || pct === '0.00' ? '' : '+'
  return `${prefix}${pct}%`
}

export default function BudgetPage() {
  const { property, selected } = useGlobalProperty()
  const me = useQuery({ queryKey: ['me'], queryFn: getMe })
  const canEdit = hasRole(me.data, 'org_admin', 'accountant', 'property_gm')

  const defaultYear =
    selected?.last_date !== undefined && selected.last_date !== null
      ? Number(selected.last_date.slice(0, 4))
      : new Date().getFullYear()

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Budgets & Variance"
        subtitle="Import versioned annual budgets (GL accounts, statistics, and labor hours), manage the reporting baseline, and track Actual vs. Budget variance."
      />
      {property === undefined ? (
        <Card>
          <p className="text-sm text-ink-muted">No property selected yet.</p>
        </Card>
      ) : (
        <BudgetWorkspace
          key={property}
          propertyId={property}
          initialYear={Number.isFinite(defaultYear) ? defaultYear : new Date().getFullYear()}
          canEdit={canEdit}
        />
      )}
    </div>
  )
}

function BudgetWorkspace({
  propertyId,
  initialYear,
  canEdit,
}: {
  propertyId: string
  initialYear: number
  canEdit: boolean
}) {
  const qc = useQueryClient()
  const [fiscalYear, setFiscalYear] = useState<number>(initialYear)
  const [periodSelection, setPeriodSelection] = useState<string>('ALL')
  const [selectedVersionId, setSelectedVersionId] = useState<number | null>(null)
  const [showImport, setShowImport] = useState(false)
  const [templateError, setTemplateError] = useState<string | null>(null)

  const versionsQuery = useQuery({
    queryKey: ['budget-versions', propertyId, fiscalYear],
    queryFn: () => getBudgetVersions({ property_id: propertyId, fiscal_year: fiscalYear }),
  })

  const versions = versionsQuery.data?.versions ?? []
  const baseline = versions.find((v) => v.is_baseline) ?? null
  const activeVersion =
    versions.find((v) => v.budget_version_id === selectedVersionId) ??
    baseline ??
    versions[0] ??
    null

  const fromPeriod = periodSelection === 'ALL' ? 1 : Number(periodSelection)
  const toPeriod = periodSelection === 'ALL' ? 12 : Number(periodSelection)

  const varianceQuery = useQuery({
    queryKey: [
      'budget-variance',
      propertyId,
      fiscalYear,
      fromPeriod,
      toPeriod,
      activeVersion?.budget_version_id ?? null,
    ],
    queryFn: () =>
      getBudgetVariance({
        property_id: propertyId,
        fiscal_year: fiscalYear,
        from_period: fromPeriod,
        to_period: toPeriod,
        budget_version_id: activeVersion?.budget_version_id,
      }),
    enabled: activeVersion !== null,
  })

  const detailQuery = useQuery({
    queryKey: ['budget-detail', activeVersion?.budget_version_id ?? null],
    queryFn: () => getBudgetVersionDetail(activeVersion!.budget_version_id),
    enabled: activeVersion !== null && activeVersion.status === 'draft' && canEdit,
  })

  const invalidateAll = () => {
    void qc.invalidateQueries({ queryKey: ['budget-versions', propertyId] })
    void qc.invalidateQueries({ queryKey: ['budget-variance', propertyId] })
    void qc.invalidateQueries({ queryKey: ['budget-detail'] })
  }

  const activateMut = useMutation({
    mutationFn: (id: number) => activateBudgetVersion(id),
    onSuccess: (updated) => {
      setSelectedVersionId(updated.budget_version_id)
      invalidateAll()
    },
  })

  const archiveMut = useMutation({
    mutationFn: (id: number) => archiveBudgetVersion(id),
    onSuccess: () => invalidateAll(),
  })

  const cloneMut = useMutation({
    mutationFn: ({ id, name }: { id: number; name: string }) => cloneBudgetVersion(id, { name }),
    onSuccess: (cloned) => {
      setSelectedVersionId(cloned.budget_version_id)
      invalidateAll()
    },
  })

  async function handleDownloadTemplate() {
    setTemplateError(null)
    try {
      const csvText = await downloadBudgetTemplate(propertyId)
      const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `budget-template-${propertyId}-FY${fiscalYear}.csv`
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setTemplateError(errorMessage(err))
    }
  }

  return (
    <div className="flex flex-col gap-5">
      {/* Controls & actions bar */}
      <Card role="region" aria-label="Budget controls">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
              <span>Fiscal year</span>
              <input
                type="number"
                aria-label="Fiscal year"
                min={2000}
                max={2100}
                value={fiscalYear}
                onChange={(e) => {
                  const next = Number(e.target.value)
                  if (Number.isFinite(next)) {
                    setFiscalYear(next)
                    setSelectedVersionId(null)
                  }
                }}
                className="w-28 rounded-control border border-line bg-surface px-2.5 py-1.5 font-mono text-sm text-ink"
              />
            </label>
            <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
              <span>Period</span>
              <select
                aria-label="Fiscal period"
                value={periodSelection}
                onChange={(e) => setPeriodSelection(e.target.value)}
                className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
              >
                <option value="ALL">Full Year (P01–P12)</option>
                {PERIOD_NUMS.map((p) => (
                  <option key={p} value={String(p)}>
                    {fiscalYear}-P{String(p).padStart(2, '0')}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => void handleDownloadTemplate()}
              className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken"
            >
              Download CSV template
            </button>
            {canEdit && (
              <button
                type="button"
                onClick={() => setShowImport((prev) => !prev)}
                className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-contrast"
              >
                {showImport ? 'Close import' : 'Import budget (CSV / XLSX)'}
              </button>
            )}
          </div>
        </div>
        {templateError !== null && (
          <p className="mt-2 text-xs text-danger-red">{templateError}</p>
        )}
      </Card>

      {/* Import panel */}
      {canEdit && showImport && (
        <ImportBudgetCard
          propertyId={propertyId}
          fiscalYear={fiscalYear}
          onImported={(created) => {
            setShowImport(false)
            setSelectedVersionId(created.budget_version_id)
            invalidateAll()
          }}
        />
      )}

      {/* Versions strip */}
      <Card role="region" aria-label="Budget versions">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className={sectionHeadClass}>Budget versions — FY{fiscalYear}</h2>
          {(activateMut.isError || archiveMut.isError || cloneMut.isError) && (
            <span className="text-xs text-danger-red">
              {errorMessage(activateMut.error ?? archiveMut.error ?? cloneMut.error)}
            </span>
          )}
        </div>
        {versionsQuery.isPending && <p className="text-sm text-ink-muted">Loading versions…</p>}
        {versionsQuery.isError && (
          <p className="text-sm text-danger-red">
            Failed to load versions: {errorMessage(versionsQuery.error)}
          </p>
        )}
        {versionsQuery.data !== undefined && versions.length === 0 && (
          <p className="text-sm text-ink-muted">
            No budget versions for {propertyId} in FY{fiscalYear} yet. Download the CSV template and import a budget to compare Actual vs. Budget.
          </p>
        )}
        {versions.length > 0 && (
          <div className="flex flex-col gap-2">
            {versions.map((v) => {
              const isSelected = activeVersion?.budget_version_id === v.budget_version_id
              return (
                <div
                  key={v.budget_version_id}
                  className={`flex flex-wrap items-center justify-between gap-3 rounded-control border px-3.5 py-2.5 ${
                    isSelected ? 'border-accent bg-nav-active/30' : 'border-line'
                  }`}
                >
                  <div className="flex flex-wrap items-center gap-2.5">
                    <button
                      type="button"
                      onClick={() => setSelectedVersionId(v.budget_version_id)}
                      className="text-sm font-semibold text-ink hover:text-accent hover:underline"
                    >
                      {v.name}
                    </button>
                    <Badge tone={statusTone(v)}>{statusLabel(v)}</Badge>
                    <span className="text-xs text-ink-muted">
                      {v.line_count} cells · by {v.created_by}
                    </span>
                  </div>
                  {canEdit && (
                    <div className="flex flex-wrap items-center gap-2">
                      {!v.is_baseline && v.status !== 'archived' && (
                        <button
                          type="button"
                          disabled={activateMut.isPending}
                          onClick={() => activateMut.mutate(v.budget_version_id)}
                          className="rounded-control bg-accent px-2.5 py-1 text-xs font-medium text-accent-contrast disabled:opacity-50"
                        >
                          Set as baseline
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={cloneMut.isPending}
                        onClick={() =>
                          cloneMut.mutate({
                            id: v.budget_version_id,
                            name: `${v.name} (Reforecast ${new Date().toISOString().slice(0, 10)})`,
                          })
                        }
                        className="rounded-control border border-line px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-50"
                      >
                        Clone to draft
                      </button>
                      {!v.is_baseline && v.status !== 'archived' && (
                        <button
                          type="button"
                          disabled={archiveMut.isPending}
                          onClick={() => archiveMut.mutate(v.budget_version_id)}
                          className="rounded-control border border-line px-2.5 py-1 text-xs text-ink-muted hover:text-ink disabled:opacity-50"
                        >
                          Archive
                        </button>
                      )}
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </Card>

      {/* Variance report */}
      {activeVersion !== null && (
        <Card role="region" aria-label="Actual vs Budget variance">
          <div className="mb-4 flex flex-wrap items-baseline justify-between gap-2">
            <div>
              <h2 className="text-base font-semibold text-ink">
                Actual vs. Budget — {activeVersion.name}
              </h2>
              {varianceQuery.data !== undefined && (
                <p className="text-xs text-ink-muted">
                  {varianceQuery.data.period_label} ({varianceQuery.data.window_start} →{' '}
                  {varianceQuery.data.window_end}) · Labor basis:{' '}
                  <span className="font-medium text-ink">
                    {varianceQuery.data.labor_basis === 'actual'
                      ? 'Actual pay-run hours'
                      : varianceQuery.data.labor_basis === 'estimated'
                        ? 'Estimated timecard hours'
                        : 'No labor facts in window'}
                  </span>
                </p>
              )}
            </div>
            <Badge tone={statusTone(activeVersion)}>{statusLabel(activeVersion)}</Badge>
          </div>

          {varianceQuery.isPending && <p className="text-sm text-ink-muted">Computing variance…</p>}
          {varianceQuery.isError && (
            <p className="text-sm text-danger-red">{errorMessage(varianceQuery.error)}</p>
          )}
          {varianceQuery.data !== undefined && (
            <div className="flex flex-col gap-6">
              <ExecutiveVarianceStrip
                revenue={varianceQuery.data.totals.total_operating_revenue}
                expenses={varianceQuery.data.totals.total_operating_expenses}
                netContribution={varianceQuery.data.totals.net_operating_contribution}
              />
              <VarianceTable
                heading="Operating Statement (GL Accounts)"
                rows={varianceQuery.data.money}
                rollups={[
                  varianceQuery.data.totals.total_operating_revenue,
                  varianceQuery.data.totals.total_operating_expenses,
                  varianceQuery.data.totals.net_operating_contribution,
                ]}
              />
              {varianceQuery.data.statistics.length > 0 && (
                <VarianceTable
                  heading="Operating Statistics"
                  rows={varianceQuery.data.statistics}
                />
              )}
              {varianceQuery.data.labor_hours.length > 0 && (
                <VarianceTable
                  heading="Labor Hours"
                  rows={varianceQuery.data.labor_hours}
                />
              )}
            </div>
          )}
        </Card>
      )}

      {/* Inline Draft Editor */}
      {canEdit &&
        activeVersion !== null &&
        activeVersion.status === 'draft' &&
        detailQuery.data !== undefined && (
          <DraftEditorCard
            key={detailQuery.data.budget_version_id}
            detail={detailQuery.data}
            onSaved={invalidateAll}
          />
        )}
    </div>
  )
}

function ExecutiveVarianceStrip({
  revenue,
  expenses,
  netContribution,
}: {
  revenue: BudgetVarianceRow
  expenses: BudgetVarianceRow
  netContribution: BudgetVarianceRow
}) {
  const tiles = [
    { title: 'Operating Revenue', row: revenue },
    { title: 'Operating Expenses', row: expenses },
    { title: 'Net Contribution', row: netContribution },
  ]
  return (
    <div
      role="region"
      aria-label="Executive variance summary"
      className="grid gap-3 md:grid-cols-3"
    >
      {tiles.map(({ title, row }) => {
        const tone: BadgeTone =
          row.favorable === true ? 'ok' : row.favorable === false ? 'danger' : 'neutral'
        const statusText =
          row.favorable === true
            ? 'Favorable'
            : row.favorable === false
              ? 'Unfavorable'
              : 'On plan'
        return (
          <div
            key={title}
            className="rounded-xl border border-line bg-surface p-3.5"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
                {title}
              </span>
              <Badge tone={tone}>
                {statusText}
                {row.variance_pct !== null ? ` (${formatPct(row.variance_pct)})` : ''}
              </Badge>
            </div>
            <p className="mt-1.5 text-xl font-bold tabular-nums text-ink">
              {formatCellValue(row.actual, row.line_kind, row.line_code)}
            </p>
            <div className="mt-1 flex items-center justify-between text-xs tabular-nums text-ink-muted">
              <span>
                Budget {formatCellValue(row.budget, row.line_kind, row.line_code)}
              </span>
              <span className={`font-semibold ${varianceColor(row.favorable)}`}>
                {formatCellValue(row.variance, row.line_kind, row.line_code)}
              </span>
            </div>
          </div>
        )
      })}
    </div>
  )
}

function DivergingVarianceBar({
  pctStr,
  favorable,
}: {
  pctStr: string | null
  favorable: boolean | null
}) {
  if (pctStr === null) return null
  const val = Number(pctStr)
  if (!Number.isFinite(val) || val === 0) {
    return (
      <div className="relative h-2 w-20 rounded-full bg-surface-sunken">
        <span className="absolute left-1/2 top-0 h-full w-px bg-line-strong" />
      </div>
    )
  }
  const halfWidth = Math.min(50, Math.max(4, (Math.abs(val) / 25) * 50))
  const barColor =
    favorable === true
      ? 'bg-ok-green'
      : favorable === false
        ? 'bg-danger-red'
        : 'bg-accent'
  const isRight = favorable === true || (favorable === null && val > 0)
  return (
    <div className="relative h-2 w-20 overflow-hidden rounded-full bg-surface-sunken">
      <span className="absolute left-1/2 top-0 h-full w-px bg-line-strong" />
      <span
        className={`absolute top-0 h-full rounded-full ${barColor}`}
        style={
          isRight
            ? { left: '50%', width: `${halfWidth}%` }
            : { right: '50%', width: `${halfWidth}%` }
        }
      />
    </div>
  )
}

function VarianceTable({
  heading,
  rows,
  rollups = [],
}: {
  heading: string
  rows: BudgetVarianceRow[]
  rollups?: BudgetVarianceRow[]
}) {
  return (
    <div>
      <h3 className={`${sectionHeadClass} mb-2`}>{heading}</h3>
      <div className="overflow-x-auto">
        <table className={tableClass}>
          <thead>
            <tr className="border-b border-line text-[11px] uppercase tracking-wider">
              <th className={headCellClass}>Line</th>
              <th className={amountHeadClass}>Actual</th>
              <th className={amountHeadClass}>Budget</th>
              <th className={amountHeadClass}>Variance</th>
              <th className={amountHeadClass}>Var %</th>
              <th className={`${headCellClass} pl-2 text-center`}>Signal</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr
                key={`${r.line_kind}:${r.line_code}`}
                className="border-b border-line/70 transition-colors hover:bg-surface-sunken/40"
              >
                <td className="py-2 pr-3 text-ink">{r.label}</td>
                <td className="py-2 pr-2 text-right font-mono tabular-nums text-ink">
                  {formatCellValue(r.actual, r.line_kind, r.line_code)}
                </td>
                <td className="py-2 pr-2 text-right font-mono tabular-nums text-ink-muted">
                  {formatCellValue(r.budget, r.line_kind, r.line_code)}
                </td>
                <td className={`py-2 pr-2 text-right font-mono tabular-nums ${varianceColor(r.favorable)}`}>
                  {formatCellValue(r.variance, r.line_kind, r.line_code)}
                </td>
                <td className={`py-2 pr-2 text-right font-mono tabular-nums ${varianceColor(r.favorable)}`}>
                  {formatPct(r.variance_pct)}
                </td>
                <td className="py-2 pl-2">
                  <div className="flex justify-center">
                    <DivergingVarianceBar pctStr={r.variance_pct} favorable={r.favorable} />
                  </div>
                </td>
              </tr>
            ))}
            {rollups.map((r) => (
              <tr
                key={r.line_code}
                className="border-b border-line bg-surface-sunken/60 font-semibold"
              >
                <td className="py-2.5 pr-3 text-ink">{r.label}</td>
                <td className="py-2.5 pr-2 text-right font-mono tabular-nums text-ink">
                  {formatCellValue(r.actual, r.line_kind, r.line_code)}
                </td>
                <td className="py-2.5 pr-2 text-right font-mono tabular-nums text-ink-muted">
                  {formatCellValue(r.budget, r.line_kind, r.line_code)}
                </td>
                <td className={`py-2.5 pr-2 text-right font-mono tabular-nums ${varianceColor(r.favorable)}`}>
                  {formatCellValue(r.variance, r.line_kind, r.line_code)}
                </td>
                <td className={`py-2.5 pr-2 text-right font-mono tabular-nums ${varianceColor(r.favorable)}`}>
                  {formatPct(r.variance_pct)}
                </td>
                <td className="py-2.5 pl-2">
                  <div className="flex justify-center">
                    <DivergingVarianceBar pctStr={r.variance_pct} favorable={r.favorable} />
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function ImportBudgetCard({
  propertyId,
  fiscalYear,
  onImported,
}: {
  propertyId: string
  fiscalYear: number
  onImported: (created: BudgetVersionDetail) => void
}) {
  const fileRef = useRef<HTMLInputElement>(null)
  const [name, setName] = useState(`${fiscalYear} Annual Budget`)
  const [notes, setNotes] = useState('')
  const [setAsBaseline, setSetAsBaseline] = useState(true)
  const [file, setFile] = useState<File | null>(null)

  const imp = useMutation({
    mutationFn: () =>
      importBudgetFile({
        property_id: propertyId,
        fiscal_year: fiscalYear,
        name,
        notes,
        set_as_baseline: setAsBaseline,
        file: file!,
      }),
    onSuccess: onImported,
  })

  return (
    <Card role="region" aria-label="Import budget form">
      <h2 className={`${sectionHeadClass} mb-3`}>Import budget file (CSV or XLSX)</h2>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault()
          if (file !== null && name.trim() !== '') imp.mutate()
        }}
      >
        <label className="flex min-w-52 flex-1 flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>Version name</span>
          <input
            type="text"
            aria-label="Version name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            maxLength={120}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>
        <label className="flex min-w-52 flex-1 flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>Notes (optional)</span>
          <input
            type="text"
            aria-label="Budget notes"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            maxLength={500}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>CSV or XLSX file</span>
          <input
            ref={fileRef}
            type="file"
            aria-label="Budget file"
            accept=".csv,text/csv,.xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            className="text-xs text-ink"
          />
        </label>
        <label className="flex items-center gap-2 pb-1.5 text-xs text-ink-muted">
          <input
            type="checkbox"
            checked={setAsBaseline}
            onChange={(e) => setSetAsBaseline(e.target.checked)}
          />
          Activate as reporting baseline
        </label>
        <button
          type="submit"
          disabled={imp.isPending || file === null || name.trim() === ''}
          className="rounded-control bg-accent px-4 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {imp.isPending ? 'Importing…' : 'Upload & import'}
        </button>
      </form>
      {imp.isError && <p className="mt-2 text-xs text-danger-red">{errorMessage(imp.error)}</p>}
    </Card>
  )
}

function DraftEditorCard({
  detail,
  onSaved,
}: {
  detail: BudgetVersionDetail
  onSaved: () => void
}) {
  const [edits, setEdits] = useState<Record<string, string>>({})

  const saveMut = useMutation({
    mutationFn: () => {
      const cells = Object.entries(edits).map(([key, amount]) => {
        const [line_kind, line_code, periodStr] = key.split('|')
        return {
          line_kind: line_kind!,
          line_code: line_code!,
          period_num: Number(periodStr),
          amount: amount.trim(),
        }
      })
      return updateBudgetDraftLines(detail.budget_version_id, cells)
    },
    onSuccess: () => {
      setEdits({})
      onSaved()
    },
  })

  const dirtyCount = Object.keys(edits).length

  return (
    <Card role="region" aria-label="Edit draft budget">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className={sectionHeadClass}>Edit draft cells — {detail.name}</h2>
          <p className="text-xs text-ink-muted">
            Draft versions stay editable until activated as a reporting baseline.
          </p>
        </div>
        <button
          type="button"
          disabled={dirtyCount === 0 || saveMut.isPending}
          onClick={() => saveMut.mutate()}
          className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {saveMut.isPending ? 'Saving…' : `Save ${dirtyCount} change${dirtyCount === 1 ? '' : 's'}`}
        </button>
      </div>
      {saveMut.isError && (
        <p className="mb-2 text-xs text-danger-red">{errorMessage(saveMut.error)}</p>
      )}
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b border-line text-ink-muted">
              <th className="py-1.5 pr-3 text-left font-semibold">Line</th>
              {PERIOD_NUMS.map((p) => (
                <th key={p} className="px-1 py-1.5 text-right font-mono font-semibold">
                  P{String(p).padStart(2, '0')}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {detail.lines.map((line) => (
              <tr key={`${line.line_kind}:${line.line_code}`} className="border-b border-line">
                <td className="whitespace-nowrap py-1.5 pr-3 text-ink">{line.label}</td>
                {PERIOD_NUMS.map((p) => {
                  const pKey = `P${String(p).padStart(2, '0')}`
                  const editKey = `${line.line_kind}|${line.line_code}|${p}`
                  const val = edits[editKey] ?? line.periods[pKey] ?? ''
                  return (
                    <td key={p} className="px-1 py-1">
                      <input
                        type="text"
                        aria-label={`${line.line_code} ${pKey}`}
                        value={val}
                        onChange={(e) =>
                          setEdits((prev) => ({ ...prev, [editKey]: e.target.value }))
                        }
                        className="w-20 rounded border border-line bg-surface px-1.5 py-0.5 text-right font-mono text-xs text-ink"
                      />
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}
