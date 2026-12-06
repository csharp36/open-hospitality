import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  getDailyReportDays,
  getDailyReportDetail,
  getDailyReports,
  getMe,
  postDailyReportReview,
  postSignOffDay,
} from '../api/client'
import type {
  DailyReportDayStatus,
  DailyReportDaySummary,
  DailyReportDetail,
  DailyReportIntakeChannel,
  DailyReportReviewStatus,
  DailyReportSummary,
} from '../api/types'
import { Badge, Card, PageHeader, sectionHeadClass, type BadgeTone } from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'
import { hasRole } from '../lib/roles'

const CHANNEL_LABELS: Record<DailyReportIntakeChannel, string> = {
  email: 'Email intake',
  night_audit: 'Night audit',
  upload: 'Upload',
  cli: 'CLI',
}

function reviewTone(status: DailyReportReviewStatus): BadgeTone {
  if (status === 'approved') return 'ok'
  if (status === 'flagged') return 'danger'
  return 'warn'
}

function reviewLabel(status: DailyReportReviewStatus): string {
  if (status === 'approved') return 'Approved'
  if (status === 'flagged') return 'Flagged'
  return 'Needs review'
}

function dayTone(status: DailyReportDayStatus): BadgeTone {
  if (status === 'complete_approved') return 'ok'
  if (status === 'flagged') return 'danger'
  if (status === 'pending_review') return 'info'
  return 'warn'
}

function dayStatusLabel(status: DailyReportDayStatus): string {
  if (status === 'complete_approved') return 'Signed off'
  if (status === 'flagged') return 'Flagged'
  if (status === 'pending_review') return 'Ready for sign-off'
  return 'Incomplete'
}

function formatTimestamp(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

function downloadRedactedJson(report: DailyReportDetail): void {
  const payload = {
    report_id: report.report_id,
    property_id: report.property_id,
    pms_source: report.pms_source,
    report_type: report.report_type,
    business_date: report.business_date,
    title: report.title,
    source_file: report.source_file,
    file_sha256: report.file_sha256,
    kind: report.kind,
    intake_channel: report.intake_channel,
    sections_dropped: report.sections_dropped,
    redaction_stats: report.redaction_stats,
    words: report.words,
  }
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${report.property_id}-${report.business_date}-${report.report_type}.redacted.json`
  a.click()
  URL.revokeObjectURL(url)
}

export default function DailyReportsPage() {
  const { property } = useGlobalProperty()
  const me = useQuery({ queryKey: ['me'], queryFn: getMe })
  const canReview = hasRole(me.data, 'org_admin', 'property_gm', 'accountant')

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Daily Reports"
        subtitle="Durable, redacted night-audit report extracts searchable by business date and content, with append-only compliance sign-off."
      />
      {property === undefined ? (
        <Card>
          <p className="text-sm text-ink-muted">No property selected yet.</p>
        </Card>
      ) : (
        /* key={property}: filters, selected report, and draft notes reset cleanly
           on property switch without effect-driven setState. */
        <DailyReportsWorkspace key={property} propertyId={property} canReview={canReview} />
      )}
    </div>
  )
}

function DailyReportsWorkspace({
  propertyId,
  canReview,
}: {
  propertyId: string
  canReview: boolean
}) {
  const qc = useQueryClient()
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [reviewFilter, setReviewFilter] = useState<'all' | DailyReportReviewStatus>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [includeSuperseded, setIncludeSuperseded] = useState(false)
  const [selectedReportId, setSelectedReportId] = useState<number | null>(null)

  const daysQuery = useQuery({
    queryKey: ['daily-report-days', propertyId, fromDate, toDate],
    queryFn: () =>
      getDailyReportDays({
        property_id: propertyId,
        from_date: fromDate || undefined,
        to_date: toDate || undefined,
      }),
  })

  const reportsQuery = useQuery({
    queryKey: [
      'daily-reports',
      propertyId,
      fromDate,
      toDate,
      reviewFilter,
      searchQuery,
      includeSuperseded,
    ],
    queryFn: () =>
      getDailyReports({
        property_id: propertyId,
        from_date: fromDate || undefined,
        to_date: toDate || undefined,
        review_status: reviewFilter,
        q: searchQuery || undefined,
        include_superseded: includeSuperseded,
      }),
  })

  const detailQuery = useQuery({
    queryKey: ['daily-report-detail', selectedReportId],
    queryFn: () => getDailyReportDetail(selectedReportId!),
    enabled: selectedReportId !== null,
  })

  const signOffDay = useMutation({
    mutationFn: (businessDate: string) =>
      postSignOffDay({ property_id: propertyId, business_date: businessDate }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['daily-report-days', propertyId] })
      void qc.invalidateQueries({ queryKey: ['daily-reports', propertyId] })
      if (selectedReportId !== null) {
        void qc.invalidateQueries({ queryKey: ['daily-report-detail', selectedReportId] })
      }
    },
  })

  const days = daysQuery.data?.days ?? []
  const reports = reportsQuery.data?.reports ?? []

  return (
    <div className="flex flex-col gap-5">
      {/* Filter bar */}
      <Card role="region" aria-label="Report filters">
        <div className="flex flex-wrap items-end gap-3">
          <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
            <span>From date</span>
            <input
              type="date"
              aria-label="From date"
              value={fromDate}
              onChange={(e) => setFromDate(e.target.value)}
              className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
            <span>To date</span>
            <input
              type="date"
              aria-label="To date"
              value={toDate}
              onChange={(e) => setToDate(e.target.value)}
              className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
            <span>Review status</span>
            <select
              aria-label="Review status"
              value={reviewFilter}
              onChange={(e) =>
                setReviewFilter(e.target.value as 'all' | DailyReportReviewStatus)
              }
              className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
            >
              <option value="all">All statuses</option>
              <option value="unreviewed">Needs review</option>
              <option value="approved">Approved</option>
              <option value="flagged">Flagged</option>
            </select>
          </label>
          <label className="flex min-w-56 flex-1 flex-col gap-1 text-xs font-medium text-ink-muted">
            <span>Search inside redacted extracts</span>
            <input
              type="search"
              aria-label="Search reports"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search report title, filename, or extracted line…"
              className="rounded-control border border-line bg-surface px-3 py-1.5 text-sm text-ink placeholder:text-ink-faint"
            />
          </label>
          <label className="flex items-center gap-2 pb-1.5 text-xs text-ink-muted">
            <input
              type="checkbox"
              checked={includeSuperseded}
              onChange={(e) => setIncludeSuperseded(e.target.checked)}
            />
            Show superseded revisions
          </label>
        </div>
      </Card>

      {/* Day-by-day sign-off overview */}
      <Card role="region" aria-label="Business date sign-off">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className={sectionHeadClass}>Business-date sign-off</h2>
          {signOffDay.isError && (
            <span className="text-xs text-danger-red">{errorMessage(signOffDay.error)}</span>
          )}
        </div>
        {daysQuery.isPending && <p className="text-sm text-ink-muted">Loading business dates…</p>}
        {daysQuery.isError && (
          <p className="text-sm text-danger-red">
            Failed to load business dates: {errorMessage(daysQuery.error)}
          </p>
        )}
        {daysQuery.data !== undefined && days.length === 0 && (
          <p className="text-sm text-ink-muted">
            No archived reports yet for {propertyId}. Reports appear here automatically after night-audit upload, manual upload, or emailed intake.
          </p>
        )}
        {days.length > 0 && (
          <div className="flex flex-col gap-2">
            {days.map((day) => (
              <DayRow
                key={day.business_date}
                day={day}
                canReview={canReview}
                signingOff={signOffDay.isPending && signOffDay.variables === day.business_date}
                onSignOff={() => signOffDay.mutate(day.business_date)}
                onFilterDate={() => {
                  setFromDate(day.business_date)
                  setToDate(day.business_date)
                }}
              />
            ))}
          </div>
        )}
      </Card>

      {/* Repository list + inspector */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <Card className="lg:col-span-5" role="region" aria-label="Archived reports">
          <h2 className={`${sectionHeadClass} mb-3`}>
            Archived extracts ({reports.length})
          </h2>
          {reportsQuery.isPending && <p className="text-sm text-ink-muted">Loading reports…</p>}
          {reportsQuery.isError && (
            <p className="text-sm text-danger-red">
              Failed to load reports: {errorMessage(reportsQuery.error)}
            </p>
          )}
          {reportsQuery.data !== undefined && reports.length === 0 && (
            <p className="text-sm text-ink-muted">No reports match the current filters.</p>
          )}
          {reports.length > 0 && (
            <ul className="flex flex-col gap-2">
              {reports.map((report) => (
                <ReportListItem
                  key={report.report_id}
                  report={report}
                  selected={selectedReportId === report.report_id}
                  onSelect={() => setSelectedReportId(report.report_id)}
                />
              ))}
            </ul>
          )}
        </Card>

        <Card className="lg:col-span-7" role="region" aria-label="Report inspector">
          {selectedReportId === null && (
            <p className="text-sm text-ink-muted">
              Select an archived report to inspect its redacted extract, redaction proof, and append-only sign-off history.
            </p>
          )}
          {selectedReportId !== null && detailQuery.isPending && (
            <p className="text-sm text-ink-muted">Loading redacted extract…</p>
          )}
          {selectedReportId !== null && detailQuery.isError && (
            <p className="text-sm text-danger-red">
              Failed to load report: {errorMessage(detailQuery.error)}
            </p>
          )}
          {detailQuery.data !== undefined && (
            <ReportInspector
              key={detailQuery.data.report_id}
              report={detailQuery.data}
              canReview={canReview}
              onSelectRevision={(id) => setSelectedReportId(id)}
              onReviewed={(updated) => {
                qc.setQueryData(['daily-report-detail', updated.report_id], updated)
                void qc.invalidateQueries({ queryKey: ['daily-report-days', propertyId] })
                void qc.invalidateQueries({ queryKey: ['daily-reports', propertyId] })
              }}
            />
          )}
        </Card>
      </div>
    </div>
  )
}

function DayRow({
  day,
  canReview,
  signingOff,
  onSignOff,
  onFilterDate,
}: {
  day: DailyReportDaySummary
  canReview: boolean
  signingOff: boolean
  onSignOff: () => void
  onFilterDate: () => void
}) {
  const needsSignOff = day.unreviewed_count > 0 || day.flagged_count > 0
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-control border border-line px-3.5 py-2.5">
      <div className="flex flex-wrap items-center gap-2.5">
        <button
          type="button"
          onClick={onFilterDate}
          className="font-mono text-sm font-semibold text-ink hover:text-accent hover:underline"
        >
          {day.business_date}
        </button>
        <Badge tone={dayTone(day.day_status)}>{dayStatusLabel(day.day_status)}</Badge>
        <span className="text-xs text-ink-muted">
          {day.received_count}
          {day.expected_count > 0 ? ` / ${day.expected_count}` : ''} reports ·{' '}
          {day.approved_count} approved
          {day.flagged_count > 0 ? ` · ${day.flagged_count} flagged` : ''}
          {day.unreviewed_count > 0 ? ` · ${day.unreviewed_count} unreviewed` : ''}
        </span>
        {day.missing_reports.length > 0 && (
          <span className="text-xs text-warn-amber">
            Missing: {day.missing_reports.map((m) => m.label).join(', ')}
          </span>
        )}
      </div>
      <div className="flex items-center gap-3">
        {day.last_reviewed_by !== null && (
          <span className="text-xs text-ink-muted">
            Last reviewed by <b className="text-ink">{day.last_reviewed_by}</b>
          </span>
        )}
        {canReview && needsSignOff && (
          <button
            type="button"
            disabled={signingOff}
            onClick={onSignOff}
            className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-50"
          >
            {signingOff ? 'Signing off…' : `Sign off ${day.business_date}`}
          </button>
        )}
      </div>
    </div>
  )
}

function ReportListItem({
  report,
  selected,
  onSelect,
}: {
  report: DailyReportSummary
  selected: boolean
  onSelect: () => void
}) {
  return (
    <li>
      <button
        type="button"
        onClick={onSelect}
        aria-pressed={selected}
        className={`flex w-full flex-col gap-1 rounded-control border p-3 text-left transition-colors ${
          selected
            ? 'border-accent bg-nav-active/40'
            : 'border-line bg-surface hover:bg-surface-sunken'
        }`}
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-semibold text-ink">{report.report_label}</span>
          <Badge tone={reviewTone(report.review_status)}>
            {reviewLabel(report.review_status)}
          </Badge>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
          <span className="font-mono">{report.business_date}</span>
          <span>·</span>
          <span>{CHANNEL_LABELS[report.intake_channel]}</span>
          {report.revision_count > 1 && (
            <>
              <span>·</span>
              <span>
                {report.is_latest
                  ? `Latest (${report.revision_count} rev)`
                  : 'Superseded'}
              </span>
            </>
          )}
        </div>
        <div className="truncate text-xs text-ink-faint">{report.source_file}</div>
        {report.reviewed_by !== null && (
          <div className="text-xs text-ink-muted">
            {report.review_status === 'flagged' ? 'Flagged' : 'Approved'} by{' '}
            <span className="font-medium text-ink">{report.reviewed_by}</span>
          </div>
        )}
      </button>
    </li>
  )
}

function ReportInspector({
  report,
  canReview,
  onSelectRevision,
  onReviewed,
}: {
  report: DailyReportDetail
  canReview: boolean
  onSelectRevision: (reportId: number) => void
  onReviewed: (updated: DailyReportDetail) => void
}) {
  const [note, setNote] = useState('')
  const [actionMode, setActionMode] = useState<'approved' | 'flagged'>('approved')

  const review = useMutation({
    mutationFn: () =>
      postDailyReportReview(report.report_id, {
        status: actionMode,
        note: note.trim() === '' ? null : note.trim(),
      }),
    onSuccess: (updated) => {
      setNote('')
      onReviewed(updated)
    },
  })

  const pansMasked = report.redaction_stats.pans_masked ?? 0
  const cellsDropped = report.redaction_stats.cells_dropped ?? 0
  const headerDropped = report.redaction_stats.header_cells_dropped ?? 0
  const flagNeedsNote = actionMode === 'flagged' && note.trim().length < 3

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-ink">
              {report.report_label} — {report.business_date}
            </h2>
            <Badge tone={reviewTone(report.review_status)}>
              {reviewLabel(report.review_status)}
            </Badge>
            {!report.is_latest && <Badge tone="neutral">Superseded</Badge>}
          </div>
          <p className="mt-1 text-xs text-ink-muted">
            {report.pms_source} · {CHANNEL_LABELS[report.intake_channel]} ·{' '}
            <span className="font-mono">sha256:{report.file_sha256.slice(0, 12)}</span> ·{' '}
            {report.source_file}
          </p>
        </div>
        <button
          type="button"
          onClick={() => downloadRedactedJson(report)}
          className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken"
        >
          Download redacted JSON
        </button>
      </div>

      {/* Revision switcher when multiple revisions exist */}
      {report.revisions.length > 1 && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="font-semibold uppercase tracking-wide text-ink-muted">Revisions:</span>
          {report.revisions.map((rev, idx) => (
            <button
              key={rev.report_id}
              type="button"
              onClick={() => onSelectRevision(rev.report_id)}
              className={`rounded-full border px-2.5 py-0.5 font-mono ${
                rev.report_id === report.report_id
                  ? 'border-accent bg-accent-soft text-accent-ink font-semibold'
                  : 'border-line text-ink-muted hover:text-ink'
              }`}
            >
              Rev {report.revisions.length - idx}
              {rev.is_latest ? ' (latest)' : ''}
            </button>
          ))}
        </div>
      )}

      {/* OH-32 redaction proof */}
      <div className="rounded-control border border-line bg-surface p-3 text-xs text-ink-muted">
        <div className="font-semibold uppercase tracking-wide text-ink">
          Ingestion-boundary redaction proof (OH-32)
        </div>
        <p className="mt-1">
          Raw bytes were never stored. Extract holds redacted figures only: {pansMasked} PANs
          masked · {cellsDropped} non-allowlisted cells dropped · {headerDropped} operator header
          cells dropped.
        </p>
        {report.sections_dropped.length > 0 && (
          <p className="mt-1">
            Discarded pack sections (never stored):{' '}
            <span className="font-medium text-ink">{report.sections_dropped.join(', ')}</span>
          </p>
        )}
      </div>

      {/* Redacted text extract viewer */}
      <div>
        <h3 className={`${sectionHeadClass} mb-2`}>Redacted extract</h3>
        <pre
          aria-label="Redacted report extract"
          className="max-h-96 overflow-auto rounded-control border border-line bg-surface p-3 font-mono text-xs leading-relaxed text-ink whitespace-pre"
        >
          {report.rendered_text || '(empty extract)'}
        </pre>
      </div>

      {/* Sign-off / Flag form */}
      {canReview && (
        <form
          aria-label="Report sign-off form"
          className="flex flex-col gap-3 rounded-control border border-line bg-surface p-3.5"
          onSubmit={(e) => {
            e.preventDefault()
            if (!flagNeedsNote) review.mutate()
          }}
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className={sectionHeadClass}>Record compliance review</h3>
            <div className="flex items-center gap-2 text-xs">
              <button
                type="button"
                aria-pressed={actionMode === 'approved'}
                onClick={() => setActionMode('approved')}
                className={`rounded-control border px-2.5 py-1 font-medium ${
                  actionMode === 'approved'
                    ? 'border-ok-green bg-ok-green-soft text-ok-green'
                    : 'border-line text-ink-muted'
                }`}
              >
                Approve
              </button>
              <button
                type="button"
                aria-pressed={actionMode === 'flagged'}
                onClick={() => setActionMode('flagged')}
                className={`rounded-control border px-2.5 py-1 font-medium ${
                  actionMode === 'flagged'
                    ? 'border-danger-red bg-danger-red-soft text-danger-red'
                    : 'border-line text-ink-muted'
                }`}
              >
                Flag issue
              </button>
            </div>
          </div>
          <label className="flex flex-col gap-1 text-xs text-ink-muted">
            <span>
              {actionMode === 'flagged'
                ? 'Issue note (required, at least 3 characters)'
                : 'Review note (optional)'}
            </span>
            <input
              type="text"
              aria-label="Review note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={
                actionMode === 'flagged'
                  ? 'Describe what needs investigation…'
                  : 'e.g. Verified against bank deposit and PMS flash'
              }
              maxLength={500}
              className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 text-sm text-ink"
            />
          </label>
          <div className="flex items-center gap-3">
            <button
              type="submit"
              disabled={review.isPending || flagNeedsNote}
              className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
            >
              {review.isPending
                ? 'Saving…'
                : actionMode === 'flagged'
                  ? 'Submit flag'
                  : 'Approve report'}
            </button>
            {review.isError && (
              <span className="text-xs text-danger-red">{errorMessage(review.error)}</span>
            )}
          </div>
        </form>
      )}

      {/* Append-only review history */}
      <div>
        <h3 className={`${sectionHeadClass} mb-2`}>
          Sign-off history ({report.reviews.length})
        </h3>
        {report.reviews.length === 0 ? (
          <p className="text-xs text-ink-muted">No sign-off recorded yet.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {report.reviews.map((rev) => (
              <li
                key={rev.review_id}
                className="flex flex-wrap items-baseline justify-between gap-2 rounded-control border border-line px-3 py-2 text-xs"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={reviewTone(rev.status)}>{reviewLabel(rev.status)}</Badge>
                  <span className="font-semibold text-ink">{rev.reviewer_username}</span>
                  {rev.note !== null && <span className="text-ink-muted">— {rev.note}</span>}
                </div>
                <span className="font-mono text-ink-faint">{formatTimestamp(rev.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}
