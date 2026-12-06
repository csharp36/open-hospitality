// Interactive USALI transaction-code mapping editor (OH-20 / ADR-013).
// Renders the merged global-base + per-org-override table and unmapped
// exception worklist for one (pms_source, usali_edition). Non-admins view
// read-only; org_admin can confirm base defaults, edit/add org overrides,
// reset overrides to the global base, and explicitly re-apply to open periods.

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  deleteMappingOverride,
  getMappings,
  getMe,
  putMappingOverride,
  reapplyMapping,
} from '../api/client'
import type {
  EffectiveMapping,
  GlAccountOption,
  MappingOrigin,
  MappingReviewStatus,
  OverridePutBody,
  ReapplyResponse,
  ScheduleOption,
  UnmappedCodeItem,
} from '../api/types'
import SlideOverShell from '../components/SlideOverShell'
import {
  Badge,
  cellClass,
  controlClass,
  headCellClass,
  sectionHeadClass,
  tableClass,
} from '../components/ui'
import { errorMessage } from '../lib/errors'
import type { BadgeTone } from '../lib/badgeTones'
import { hasRole } from '../lib/roles'

type FilterKind = 'all' | 'unmapped' | 'needs-review' | 'customized'

type EditorTarget =
  | { kind: 'existing'; mapping: EffectiveMapping }
  | { kind: 'unmapped'; item: UnmappedCodeItem }

const ORIGIN_LABEL: Record<MappingOrigin, string> = {
  base: 'Base',
  override: 'Override',
  custom: 'Custom',
}

const ORIGIN_TONE: Record<MappingOrigin, BadgeTone> = {
  base: 'neutral',
  override: 'info',
  custom: 'ok',
}

export default function MappingEditorSection({
  source,
  edition,
}: {
  source: string
  edition: number
}) {
  const qc = useQueryClient()
  const [filter, setFilter] = useState<FilterKind>('all')
  const [editing, setEditing] = useState<EditorTarget | null>(null)
  const [reapplyNotice, setReapplyNotice] = useState<ReapplyResponse | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const meQuery = useQuery({ queryKey: ['me'], queryFn: getMe })
  const isAdmin = hasRole(meQuery.data, 'org_admin')

  const mappingsQuery = useQuery({
    queryKey: ['mappings', source, edition],
    queryFn: () => getMappings(source, edition),
  })

  function invalidate() {
    void qc.invalidateQueries({ queryKey: ['mappings', source, edition] })
    void qc.invalidateQueries({ queryKey: ['coverage', edition] })
  }

  const confirmMutation = useMutation({
    mutationFn: (m: EffectiveMapping) =>
      putMappingOverride(source, edition, m.pms_trx_code, {
        usali_schedule_id: m.usali_schedule_id,
        usali_major_category: m.usali_major_category,
        usali_sub_category: m.usali_sub_category,
        usali_line_item: m.usali_line_item,
        gl_account_code: m.gl_account_code,
        review_status: 'reviewed',
        notes: m.notes,
      }),
    onSuccess: () => {
      setActionError(null)
      invalidate()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const reapplyMutation = useMutation({
    mutationFn: (trxCode: string) => reapplyMapping(source, edition, trxCode),
    onSuccess: (res) => {
      setActionError(null)
      setReapplyNotice(res)
      invalidate()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const data = mappingsQuery.data

  if (mappingsQuery.isPending) {
    return <p className="text-sm text-ink-muted">Loading mapping dictionary…</p>
  }
  if (mappingsQuery.isError) {
    return (
      <p className="text-sm text-danger-red">
        Failed to load mappings: {errorMessage(mappingsQuery.error)}
      </p>
    )
  }
  if (data === undefined) return null

  const needsReviewCount = data.entries.filter(
    (e) => e.mapping.review_status === 'needs-review',
  ).length
  const customizedCount = data.entries.filter((e) => e.mapping.origin !== 'base').length

  const visibleEntries = data.entries.filter((e) => {
    if (filter === 'unmapped') return false
    if (filter === 'needs-review') return e.mapping.review_status === 'needs-review'
    if (filter === 'customized') return e.mapping.origin !== 'base'
    return true
  })

  const showUnmapped =
    data.unmapped.length > 0 && (filter === 'all' || filter === 'unmapped')

  const filters: { key: FilterKind; label: string }[] = [
    { key: 'all', label: `All (${data.entries.length + data.unmapped.length})` },
    { key: 'unmapped', label: `Unmapped (${data.unmapped.length})` },
    { key: 'needs-review', label: `Needs review (${needsReviewCount})` },
    { key: 'customized', label: `Customized (${customizedCount})` },
  ]

  return (
    <section className="space-y-3 border-t border-line pt-4" aria-label={`Mappings: ${source}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className={sectionHeadClass}>Transaction code mappings</h3>
        <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter mappings">
          {filters.map((f) => (
            <button
              key={f.key}
              type="button"
              onClick={() => setFilter(f.key)}
              aria-pressed={filter === f.key}
              className={
                filter === f.key
                  ? 'rounded-control bg-accent px-2.5 py-1 text-xs font-medium text-accent-contrast'
                  : 'rounded-control border border-line bg-surface px-2.5 py-1 text-xs text-ink-muted hover:text-ink'
              }
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {actionError !== null && (
        <p className="text-sm text-danger-red" role="alert">
          {actionError}
        </p>
      )}

      {reapplyNotice !== null && (
        <div
          role="status"
          className="rounded-control border border-line bg-surface-sunken px-3 py-2 text-sm text-ink"
        >
          <p>
            Re-applied <strong>{reapplyNotice.pms_trx_code}</strong>:{' '}
            {reapplyNotice.reapplied_dates.length} open date
            {reapplyNotice.reapplied_dates.length === 1 ? '' : 's'} updated
            {reapplyNotice.exceptions_resolved > 0
              ? `, ${reapplyNotice.exceptions_resolved} exception${reapplyNotice.exceptions_resolved === 1 ? '' : 's'} resolved`
              : ''}
            {reapplyNotice.gl_reposted > 0
              ? `, ${reapplyNotice.gl_reposted} GL entr${reapplyNotice.gl_reposted === 1 ? 'y' : 'ies'} reposted`
              : ''}
            .
          </p>
          {reapplyNotice.skipped_closed_dates.length > 0 && (
            <p className="mt-1 text-xs text-ink-muted">
              Closed periods left untouched: {reapplyNotice.skipped_closed_dates.join(', ')}
            </p>
          )}
        </div>
      )}

      {showUnmapped && (
        <div className="space-y-2">
          <h4 className="text-xs font-medium text-danger-red">
            Unmapped codes ({data.unmapped.length})
          </h4>
          <table className={tableClass} aria-label={`${source} unmapped codes`}>
            <thead>
              <tr className="border-b border-line">
                <th className={headCellClass}>Code</th>
                <th className={headCellClass}>Description</th>
                <th className={headCellClass}>Exceptions</th>
                <th className={headCellClass}>Staged amount</th>
                {isAdmin && <th className={headCellClass}>Action</th>}
              </tr>
            </thead>
            <tbody>
              {data.unmapped.map((item) => (
                <tr key={item.pms_trx_code} className="border-b border-line">
                  <td className={`${cellClass} font-mono text-xs`}>{item.pms_trx_code}</td>
                  <td className={cellClass}>{item.sample_description ?? '—'}</td>
                  <td className={`${cellClass} tabular-nums`}>
                    <Badge tone="danger">{item.exception_count}</Badge>
                  </td>
                  <td className={`${cellClass} tabular-nums`}>{item.total_raw_amount}</td>
                  {isAdmin && (
                    <td className={cellClass}>
                      <button
                        type="button"
                        onClick={() => setEditing({ kind: 'unmapped', item })}
                        className="rounded-control bg-accent px-2.5 py-1 text-xs font-medium text-accent-contrast"
                      >
                        Map
                      </button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {visibleEntries.length === 0 ? (
        !showUnmapped && (
          <p className="text-sm text-ink-muted">No mappings match this filter.</p>
        )
      ) : (
        <div className="overflow-x-auto">
          <table className={tableClass} aria-label={`${source} mapping dictionary`}>
            <thead>
              <tr className="border-b border-line">
                <th className={headCellClass}>Code</th>
                <th className={headCellClass}>Source</th>
                <th className={headCellClass}>USALI line</th>
                <th className={headCellClass}>GL</th>
                <th className={headCellClass}>Status</th>
                {isAdmin && <th className={headCellClass}>Actions</th>}
              </tr>
            </thead>
            <tbody>
              {visibleEntries.map(({ mapping, exception_count, staged_count }) => (
                <tr key={mapping.pms_trx_code} className="border-b border-line">
                  <td className={`${cellClass} font-mono text-xs`}>{mapping.pms_trx_code}</td>
                  <td className={cellClass}>
                    <Badge tone={ORIGIN_TONE[mapping.origin]}>
                      {ORIGIN_LABEL[mapping.origin]}
                    </Badge>
                  </td>
                  <td className={cellClass}>
                    <div className="font-medium text-ink">{mapping.usali_line_item}</div>
                    <div className="text-xs text-ink-muted">
                      {mapping.usali_major_category} / {mapping.usali_sub_category}
                    </div>
                  </td>
                  <td className={`${cellClass} tabular-nums text-xs`}>
                    {mapping.gl_account_code ?? <span className="text-danger-red">—</span>}
                  </td>
                  <td className={cellClass}>
                    <Badge
                      tone={
                        mapping.review_status === 'reviewed'
                          ? 'ok'
                          : mapping.review_status === 'needs-review'
                            ? 'warn'
                            : 'neutral'
                      }
                    >
                      {mapping.review_status}
                    </Badge>
                  </td>
                  {isAdmin && (
                    <td className={cellClass}>
                      <div className="flex flex-wrap gap-1.5">
                        {mapping.origin === 'base' && mapping.review_status === 'needs-review' && (
                          <button
                            type="button"
                            disabled={confirmMutation.isPending}
                            onClick={() => confirmMutation.mutate(mapping)}
                            className="rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink hover:bg-surface-sunken disabled:opacity-50"
                          >
                            Confirm
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => setEditing({ kind: 'existing', mapping })}
                          className="rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink hover:bg-surface-sunken"
                        >
                          Edit
                        </button>
                        {data.can_reapply && (staged_count > 0 || exception_count > 0) && (
                          <button
                            type="button"
                            disabled={reapplyMutation.isPending}
                            onClick={() => reapplyMutation.mutate(mapping.pms_trx_code)}
                            className="rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink-muted hover:text-ink disabled:opacity-50"
                          >
                            Re-apply
                          </button>
                        )}
                      </div>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {editing !== null && (
        <MappingEditorDrawer
          source={source}
          edition={edition}
          target={editing}
          schedules={data.schedules}
          glAccounts={data.gl_accounts}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setActionError(null)
            setEditing(null)
            invalidate()
          }}
        />
      )}
    </section>
  )
}

function MappingEditorDrawer({
  source,
  edition,
  target,
  schedules,
  glAccounts,
  onClose,
  onSaved,
}: {
  source: string
  edition: number
  target: EditorTarget
  schedules: ScheduleOption[]
  glAccounts: GlAccountOption[]
  onClose: () => void
  onSaved: () => void
}) {
  const existing = target.kind === 'existing' ? target.mapping : null
  const trxCode =
    target.kind === 'existing' ? target.mapping.pms_trx_code : target.item.pms_trx_code

  const [scheduleId, setScheduleId] = useState<string>(
    existing?.usali_schedule_id !== null && existing?.usali_schedule_id !== undefined
      ? String(existing.usali_schedule_id)
      : '',
  )
  const [major, setMajor] = useState(existing?.usali_major_category ?? 'Operated Departments')
  const [sub, setSub] = useState(existing?.usali_sub_category ?? '')
  const [lineItem, setLineItem] = useState(
    existing?.usali_line_item ?? (target.kind === 'unmapped' ? target.item.sample_description ?? '' : ''),
  )
  const [glCode, setGlCode] = useState(existing?.gl_account_code ?? '')
  const [reviewStatus, setReviewStatus] = useState<MappingReviewStatus>(
    existing?.origin === 'base' ? 'reviewed' : existing?.review_status ?? 'reviewed',
  )
  const [notes, setNotes] = useState(existing?.notes ?? '')

  const save = useMutation({
    mutationFn: (body: OverridePutBody) => putMappingOverride(source, edition, trxCode, body),
    onSuccess: onSaved,
  })

  const reset = useMutation({
    mutationFn: () => deleteMappingOverride(source, edition, trxCode),
    onSuccess: onSaved,
  })

  return (
    <SlideOverShell
      label={`Edit mapping ${trxCode}`}
      title={`${source} · ${trxCode} (USALI ${edition}th ed.)`}
      onClose={onClose}
    >
      <div className="mt-4 space-y-4">
        {existing?.base !== null && existing?.base !== undefined && (
          <div className="rounded-control border border-line bg-surface-sunken p-3 text-xs text-ink-muted">
            <div className="font-medium text-ink">Global base default</div>
            <div className="mt-1">
              {existing.base.usali_major_category} / {existing.base.usali_sub_category} /{' '}
              <strong>{existing.base.usali_line_item}</strong> · GL{' '}
              {existing.base.gl_account_code ?? '—'} · {existing.base.review_status}
            </div>
          </div>
        )}

        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault()
            save.mutate({
              usali_schedule_id: scheduleId === '' ? null : Number(scheduleId),
              usali_major_category: major,
              usali_sub_category: sub,
              usali_line_item: lineItem,
              gl_account_code: glCode.trim() === '' ? null : glCode.trim(),
              review_status: reviewStatus,
              notes: notes.trim() === '' ? null : notes.trim(),
            })
          }}
        >
          <label className="flex flex-col gap-1 text-sm" htmlFor="map-schedule">
            <span className="text-xs font-medium text-ink-muted">USALI schedule</span>
            <select
              id="map-schedule"
              className={controlClass}
              value={scheduleId}
              onChange={(e) => setScheduleId(e.target.value)}
            >
              <option value="">None (Taxes / Settlements / Unscheduled)</option>
              {schedules.map((s) => (
                <option key={s.schedule_id} value={String(s.schedule_id)}>
                  Schedule {s.schedule_id} — {s.name}
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="map-major">
            <span className="text-xs font-medium text-ink-muted">Major category</span>
            <input
              id="map-major"
              type="text"
              required
              maxLength={100}
              className={controlClass}
              value={major}
              onChange={(e) => setMajor(e.target.value)}
            />
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="map-sub">
            <span className="text-xs font-medium text-ink-muted">Sub-category</span>
            <input
              id="map-sub"
              type="text"
              required
              maxLength={100}
              className={controlClass}
              value={sub}
              onChange={(e) => setSub(e.target.value)}
            />
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="map-line">
            <span className="text-xs font-medium text-ink-muted">Line item</span>
            <input
              id="map-line"
              type="text"
              required
              maxLength={100}
              className={controlClass}
              value={lineItem}
              onChange={(e) => setLineItem(e.target.value)}
            />
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="map-gl">
            <span className="text-xs font-medium text-ink-muted">GL account</span>
            {glAccounts.length > 0 ? (
              <select
                id="map-gl"
                className={controlClass}
                value={glCode}
                onChange={(e) => setGlCode(e.target.value)}
              >
                <option value="">Unassigned</option>
                {glAccounts.map((a) => (
                  <option key={a.account_code} value={a.account_code}>
                    {a.account_code} — {a.name} ({a.account_type})
                  </option>
                ))}
              </select>
            ) : (
              <input
                id="map-gl"
                type="text"
                maxLength={50}
                placeholder="e.g. 4000"
                className={controlClass}
                value={glCode}
                onChange={(e) => setGlCode(e.target.value)}
              />
            )}
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="map-review">
            <span className="text-xs font-medium text-ink-muted">Review status</span>
            <select
              id="map-review"
              className={controlClass}
              value={reviewStatus}
              onChange={(e) => setReviewStatus(e.target.value as MappingReviewStatus)}
            >
              <option value="reviewed">reviewed</option>
              <option value="needs-review">needs-review</option>
              <option value="unreviewed">unreviewed</option>
            </select>
          </label>

          <label className="flex flex-col gap-1 text-sm" htmlFor="map-notes">
            <span className="text-xs font-medium text-ink-muted">Notes</span>
            <textarea
              id="map-notes"
              rows={2}
              maxLength={500}
              className={controlClass}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
          </label>

          <p className="text-xs text-ink-muted">
            Saving applies to future ingests. Use <strong>Re-apply</strong> on the table to
            backfill open fiscal periods (closed periods are never modified).
          </p>

          {(save.isError || reset.isError) && (
            <p className="text-sm text-danger-red" role="alert">
              {errorMessage(save.error ?? reset.error)}
            </p>
          )}

          <div className="flex flex-wrap items-center gap-2 pt-2">
            <button
              type="submit"
              disabled={save.isPending || reset.isPending}
              className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
            >
              Save override
            </button>
            {existing !== null && existing.origin !== 'base' && (
              <button
                type="button"
                disabled={save.isPending || reset.isPending}
                onClick={() => reset.mutate()}
                className={`${controlClass} text-danger-red`}
              >
                {existing.origin === 'override' ? 'Reset to default' : 'Delete custom mapping'}
              </button>
            )}
          </div>
        </form>
      </div>
    </SlideOverShell>
  )
}
