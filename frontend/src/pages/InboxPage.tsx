import { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { Link } from '@tanstack/react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  downloadInboxItem,
  getInboxItem,
  getInboxItems,
  getInboxPreview,
  getMe,
  reprocessInboxItem,
} from '../api/client'
import type {
  InboxChannel,
  InboxDateSource,
  InboxDetailResponse,
  InboxFormat,
  InboxItem,
  InboxPreviewResponse,
  InboxReprocessBody,
  InboxStatus,
  InboxStatusFilter,
  PropertyInfo,
} from '../api/types'
import {
  Badge,
  Card,
  PageHeader,
  cellClass,
  controlClass,
  headCellClass,
  sectionHeadClass,
  tableClass,
  type BadgeTone,
} from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'
import { hasRole } from '../lib/roles'

type StatusTabKey = 'needs_attention' | 'all' | 'processed' | 'duplicate'

const STATUS_TABS: { key: StatusTabKey; label: string; apiStatus?: InboxStatusFilter }[] = [
  { key: 'needs_attention', label: 'Needs attention', apiStatus: 'needs_attention' },
  { key: 'all', label: 'All' },
  { key: 'processed', label: 'Processed', apiStatus: 'processed' },
  { key: 'duplicate', label: 'Duplicates', apiStatus: 'duplicate' },
]

const STATUS_META: Record<InboxStatus, { label: string; tone: BadgeTone }> = {
  processed: { label: 'Processed', tone: 'ok' },
  failed: { label: 'Failed', tone: 'danger' },
  unsupported: { label: 'Unsupported', tone: 'warn' },
  duplicate: { label: 'Duplicate', tone: 'neutral' },
  wrong_property: { label: 'Wrong property', tone: 'danger' },
  needs_review: { label: 'Needs review', tone: 'warn' },
}

const FORMAT_LABELS: Record<InboxFormat, string> = {
  xml: 'XML',
  pdf: 'PDF',
  xlsx: 'XLSX',
  text: 'TEXT',
  unknown: 'OTHER',
}

const DATE_SOURCE_META: Record<
  InboxDateSource,
  { label: string; tone: BadgeTone; title?: string }
> = {
  report_body: { label: 'From report', tone: 'ok' },
  email_subject: { label: 'Email subject', tone: 'info' },
  paired_trial_balance: {
    label: 'Paired Trial Balance',
    tone: 'info',
    title: 'Matched to a Trial Balance received in the same night-audit run',
  },
  email_date_inferred: {
    label: 'Inferred (-1d)',
    tone: 'warn',
    title: 'Inferred as email date minus 1 day in property timezone — double-check and override if needed',
  },
  night_audit_state: { label: 'Night audit state', tone: 'neutral' },
  manual_override: { label: 'Manual override', tone: 'info' },
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function formatRelativeTime(iso: string): string {
  const ms = Date.parse(iso)
  if (Number.isNaN(ms)) return iso
  const diffSec = Math.floor((Date.now() - ms) / 1000)
  if (diffSec < 60 && diffSec >= 0) return 'just now'
  const diffMin = Math.floor(diffSec / 60)
  if (diffMin < 60 && diffMin > 0) return `${diffMin}m ago`
  const diffHr = Math.floor(diffMin / 60)
  if (diffHr < 24 && diffHr > 0) return `${diffHr}h ago`
  const diffDay = Math.floor(diffHr / 24)
  if (diffDay < 7 && diffDay > 0) return `${diffDay}d ago`
  return new Date(ms).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

function formatFullTimestamp(iso: string | null): string {
  if (!iso) return '—'
  const ms = Date.parse(iso)
  if (Number.isNaN(ms)) return iso
  return new Date(ms).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

function MailBadgeIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width={14}
      height={14}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className="shrink-0"
    >
      <rect x="3" y="5" width="18" height="14" rx="2" />
      <path d="M4 7l8 6 8-6" />
    </svg>
  )
}

function UploadBadgeIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width={14}
      height={14}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className="shrink-0"
    >
      <path d="M12 15V4m0 0L8 8m4-4l4 4" />
      <path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3" />
    </svg>
  )
}

function LockIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width={20}
      height={20}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className="shrink-0 text-warn-amber"
    >
      <rect x="5" y="11" width="14" height="10" rx="2" />
      <path d="M8 11V7a4 4 0 0 1 8 0v4" />
    </svg>
  )
}

function ChannelPill({ channel }: { channel: InboxChannel }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-line bg-surface-sunken px-2 py-0.5 text-[11px] font-medium text-ink-muted">
      {channel === 'email' ? <MailBadgeIcon /> : <UploadBadgeIcon />}
      {channel === 'email' ? 'Email' : 'Upload'}
    </span>
  )
}

function FormatChip({ format }: { format: InboxFormat }) {
  return (
    <span className="inline-flex items-center rounded-control border border-line bg-surface px-1.5 py-0.5 font-mono text-[10.5px] font-semibold uppercase tracking-wide text-ink">
      {FORMAT_LABELS[format]}
    </span>
  )
}

function SafePreviewCard({
  preview,
  isLoading,
  isError,
  error,
}: {
  preview: InboxPreviewResponse | undefined
  isLoading: boolean
  isError: boolean
  error: unknown
}) {
  const summaryChips: string[] = []
  if (preview?.summary) {
    const s = preview.summary
    if (s.root_tag) summaryChips.push(`<${s.root_tag}>`)
    if (s.detected_pms) summaryChips.push(`PMS: ${s.detected_pms}`)
    if (s.detected_report_type) summaryChips.push(`Report: ${s.detected_report_type}`)
    if (s.resort_code) summaryChips.push(`Resort: ${s.resort_code}`)
    if (s.detected_date) summaryChips.push(`Date: ${s.detected_date}`)
    if (s.page_count !== null) {
      summaryChips.push(`${s.page_count} ${s.page_count === 1 ? 'page' : 'pages'}`)
    }
    if (s.sheet_names && s.sheet_names.length > 0) {
      summaryChips.push(`Sheets: ${s.sheet_names.join(', ')}`)
    }
    if (s.row_count !== null) {
      summaryChips.push(`${s.row_count} ${s.row_count === 1 ? 'row' : 'rows'}`)
    }
  }

  return (
    <Card role="region" aria-label="Safe preview" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className={sectionHeadClass}>Safe Preview</p>
          <p className="mt-0.5 text-xs text-ink-muted">
            Magic-byte inspected, PAN-masked, and rendered strictly as plain text or table cells.
          </p>
        </div>
        {preview && (
          <span className="font-mono text-xs text-ink-faint">
            {FORMAT_LABELS[preview.detected_format]} · {formatBytes(preview.byte_size)}
          </span>
        )}
      </div>

      {isLoading && <p className="text-sm text-ink-muted">Loading safe preview…</p>}

      {isError && (
        <p role="alert" className="text-sm text-danger-red">
          Failed to load preview: {errorMessage(error)}
        </p>
      )}

      {preview && (
        <>
          {summaryChips.length > 0 && (
            <div className="flex flex-wrap gap-1.5" aria-label="Detected preview summary">
              {summaryChips.map((chip) => (
                <span
                  key={chip}
                  className="inline-flex items-center rounded-full border border-line bg-surface-sunken px-2.5 py-0.5 font-mono text-xs text-ink"
                >
                  {chip}
                </span>
              ))}
            </div>
          )}

          {!preview.renderable ? (
            <div
              role="status"
              aria-label="Preview unavailable"
              className="flex items-start gap-3 rounded-control border border-warn-amber/40 bg-warn-amber-soft p-4"
            >
              <LockIcon />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold text-ink">Safe preview disabled</p>
                <p className="mt-1 text-xs text-ink-muted">
                  {preview.refusal_reason ??
                    'Preview is unavailable for this file format or archived object.'}
                </p>
                {preview.magic_hex && (
                  <p className="mt-2 font-mono text-xs text-ink-muted">
                    Magic bytes: <span className="text-ink">{preview.magic_hex}</span>
                  </p>
                )}
              </div>
            </div>
          ) : preview.table_preview !== null ? (
            <div className="flex flex-col gap-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-ink-muted">
                <span>
                  Sheet: <strong className="font-mono text-ink">{preview.table_preview.sheet_name}</strong>
                </span>
                {preview.truncated && (
                  <span className="font-medium text-warn-amber">
                    Preview truncated — showing initial rows only
                  </span>
                )}
              </div>
              {preview.table_preview.rows.length === 0 ? (
                <p className="text-xs text-ink-muted">No rows detected in this worksheet.</p>
              ) : (
                <div className="max-h-[420px] overflow-auto rounded-control border border-line bg-surface">
                  <table className={tableClass}>
                    <thead>
                      <tr className="border-b border-line bg-surface-sunken">
                        {(preview.table_preview.rows[0] ?? []).map((header, ci) => (
                          <th key={`h-${ci}`} className={`${headCellClass} px-2.5 py-1.5 whitespace-nowrap`}>
                            {header || `Col ${ci + 1}`}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {preview.table_preview.rows.slice(1).map((row, ri) => (
                        <tr key={`r-${ri}`} className="border-b border-line/60">
                          {row.map((cell, ci) => (
                            <td
                              key={`c-${ri}-${ci}`}
                              className={`${cellClass} px-2.5 py-1.5 font-mono text-xs text-ink whitespace-nowrap`}
                            >
                              {cell}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ) : preview.text_preview !== null ? (
            <div className="flex flex-col gap-2">
              {preview.truncated && (
                <p className="rounded-control border border-warn-amber/40 bg-warn-amber-soft px-3 py-1.5 text-xs font-medium text-warn-amber">
                  Preview truncated to 200 KB to keep inspection fast and safe.
                </p>
              )}
              <pre
                data-testid="safe-text-preview"
                className="max-h-[440px] overflow-auto whitespace-pre rounded-control border border-line bg-surface-sunken p-3 font-mono text-xs leading-relaxed text-ink"
              >
                <code>{preview.text_preview}</code>
              </pre>
            </div>
          ) : (
            <p className="text-xs text-ink-muted">No preview content available for this item.</p>
          )}
        </>
      )}
    </Card>
  )
}

function InboxDetailPane({
  fallbackItem,
  properties,
}: {
  fallbackItem: InboxItem
  properties: PropertyInfo[]
}) {
  const qc = useQueryClient()

  const detailQuery = useQuery<InboxDetailResponse>({
    queryKey: ['inbox-item', fallbackItem.item_id],
    queryFn: () => getInboxItem(fallbackItem.item_id),
  })

  const previewQuery = useQuery<InboxPreviewResponse>({
    queryKey: ['inbox-preview', fallbackItem.item_id],
    queryFn: () => getInboxPreview(fallbackItem.item_id),
  })

  const item = detailQuery.data?.item ?? fallbackItem
  const batch = detailQuery.data?.batch ?? null

  const [overrideDate, setOverrideDate] = useState<string>(fallbackItem.business_date ?? '')
  const [overrideProperty, setOverrideProperty] = useState<string>(fallbackItem.property_id ?? '')
  const [reprocessNotice, setReprocessNotice] = useState<string | null>(null)

  const reprocessMutation = useMutation({
    mutationFn: (body: InboxReprocessBody) => reprocessInboxItem(item.item_id, body),
    onSuccess: (res) => {
      setOverrideDate(res.item.business_date ?? '')
      setOverrideProperty(res.item.property_id ?? '')
      setReprocessNotice(
        res.item.status === 'processed'
          ? `Reprocessed cleanly (${res.item.business_date ?? 'no date'}).`
          : `Reprocess finished with status "${STATUS_META[res.item.status].label}".`,
      )
      void qc.invalidateQueries({ queryKey: ['inbox'] })
      void qc.invalidateQueries({ queryKey: ['inbox-item', item.item_id] })
      void qc.invalidateQueries({ queryKey: ['inbox-preview', item.item_id] })
      void qc.invalidateQueries({ queryKey: ['inbox-badge'] })
    },
  })

  const downloadMutation = useMutation({
    mutationFn: () => downloadInboxItem(item.item_id, item.filename),
  })

  const statusMeta = STATUS_META[item.status]
  const dateSourceMeta = item.date_source ? DATE_SOURCE_META[item.date_source] : null
  const isProcessed = item.status === 'processed'
  const dateChanged = overrideDate !== '' && overrideDate !== (item.business_date ?? '')
  const propertyChanged =
    overrideProperty !== '' && overrideProperty !== (item.property_id ?? '')

  const dateOverrideBlocked = isProcessed && dateChanged
  const propertyReassignBlocked = isProcessed && propertyChanged

  function handleReprocess() {
    setReprocessNotice(null)
    const body: InboxReprocessBody = {}
    if (propertyChanged) body.property_id = overrideProperty
    reprocessMutation.mutate(body)
  }

  function handleReprocessWithDate() {
    setReprocessNotice(null)
    const body: InboxReprocessBody = {
      business_date: overrideDate || null,
    }
    if (propertyChanged) body.property_id = overrideProperty
    reprocessMutation.mutate(body)
  }

  const isAttentionStatus =
    item.status === 'failed' ||
    item.status === 'unsupported' ||
    item.status === 'wrong_property' ||
    item.status === 'needs_review'

  const isDangerStatus = item.status === 'failed' || item.status === 'wrong_property'

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <Card className="flex flex-col gap-4">
        {/* Header */}
        <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-3">
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="truncate text-base font-semibold text-ink" title={item.filename}>
                {item.filename}
              </h2>
              <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
              <ChannelPill channel={item.channel} />
              <FormatChip format={item.detected_format} />
            </div>
            {item.channel === 'email' && (item.sender || item.subject) && (
              <div className="mt-2 flex flex-col gap-0.5 text-xs text-ink-muted">
                {item.sender && (
                  <p className="truncate">
                    <span className="font-medium text-ink">From:</span> {item.sender}
                  </p>
                )}
                {item.subject && (
                  <p className="truncate">
                    <span className="font-medium text-ink">Subject:</span> {item.subject}
                  </p>
                )}
              </div>
            )}
          </div>
          <div className="text-right text-xs text-ink-muted">
            <div>Received {formatFullTimestamp(item.received_at)}</div>
            {item.reprocessed_at && (
              <div className="mt-0.5 text-ink-faint">
                Reprocessed {formatFullTimestamp(item.reprocessed_at)}
              </div>
            )}
          </div>
        </div>

        {/* Metadata grid */}
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2.5 text-xs sm:grid-cols-3">
          <div>
            <dt className="font-medium text-ink-muted">Property</dt>
            <dd className="mt-0.5 font-medium text-ink">
              {item.property_id ?? <span className="text-ink-faint">Unassigned</span>}
            </dd>
          </div>
          <div>
            <dt className="font-medium text-ink-muted">Detected format (magic bytes)</dt>
            <dd className="mt-0.5 font-mono text-ink">
              {FORMAT_LABELS[item.detected_format]}
              {item.declared_content_type ? (
                <span className="ml-1.5 font-sans text-ink-faint">
                  ({item.declared_content_type})
                </span>
              ) : null}
            </dd>
          </div>
          <div>
            <dt className="font-medium text-ink-muted">Size · SHA-256</dt>
            <dd className="mt-0.5 font-mono text-ink">
              {formatBytes(item.byte_size)} · {item.sha256.slice(0, 12)}
            </dd>
          </div>
          <div>
            <dt className="font-medium text-ink-muted">Business date</dt>
            <dd className="mt-0.5 flex flex-wrap items-center gap-1.5">
              <span className="font-mono font-medium text-ink">
                {item.business_date ?? '—'}
              </span>
              {dateSourceMeta && (
                <span title={dateSourceMeta.title}>
                  <Badge tone={dateSourceMeta.tone}>{dateSourceMeta.label}</Badge>
                </span>
              )}
            </dd>
          </div>
          <div>
            <dt className="font-medium text-ink-muted">PMS / Report</dt>
            <dd className="mt-0.5 text-ink">
              {item.pms_source || item.report_type ? (
                <span className="font-mono">
                  {[item.pms_source, item.report_type].filter(Boolean).join(' · ')}
                </span>
              ) : (
                <span className="text-ink-faint">Unrecognized</span>
              )}
            </dd>
          </div>
          <div>
            <dt className="font-medium text-ink-muted">Archive retention</dt>
            <dd className="mt-0.5 text-ink-muted">
              Expires {formatFullTimestamp(item.expires_at)}
            </dd>
          </div>
        </dl>

        {/* Status / error callout */}
        {isAttentionStatus && (
          <div
            role="status"
            aria-label="Attention required"
            className={`rounded-control border p-3 text-sm ${
              isDangerStatus
                ? 'border-danger-red/40 bg-danger-red-soft text-ink'
                : 'border-warn-amber/40 bg-warn-amber-soft text-ink'
            }`}
          >
            <p
              className={`text-xs font-bold uppercase tracking-wide ${
                isDangerStatus ? 'text-danger-red' : 'text-warn-amber'
              }`}
            >
              {statusMeta.label}
            </p>
            <p className="mt-1 text-sm text-ink">
              {item.error_message ??
                'This file requires administrator review before it can be ingested.'}
            </p>
            {item.status === 'wrong_property' && (
              <p className="mt-1 text-xs text-ink-muted">
                Select the correct property below and click Reprocess to ingest it into that hotel.
              </p>
            )}
          </div>
        )}

        {item.status === 'duplicate' && (
          <div
            role="status"
            className="rounded-control border border-line bg-surface-sunken p-3 text-xs text-ink-muted"
          >
            <span className="font-semibold text-ink">Duplicate file detected.</span>{' '}
            {item.error_message ??
              'An identical SHA-256 file was already ingested. You can still trigger Reprocess below if needed.'}
          </div>
        )}

        {item.status === 'processed' && (
          <div
            role="status"
            aria-label="Processed summary"
            className="flex flex-wrap items-center justify-between gap-3 rounded-control border border-ok-green/40 bg-ok-green-soft p-3"
          >
            <div>
              <p className="text-xs font-bold uppercase tracking-wide text-ok-green">
                Ingested cleanly
              </p>
              {batch ? (
                <p className="mt-0.5 text-sm text-ink">
                  Batch <span className="font-mono">#{batch.batch_id}</span> ·{' '}
                  <strong className="font-mono">{batch.staged}</strong> staged ·{' '}
                  <strong className="font-mono">{batch.mapped}</strong> mapped ·{' '}
                  <strong
                    className={`font-mono ${batch.unmapped > 0 ? 'text-warn-amber' : 'text-ok-green'}`}
                  >
                    {batch.unmapped}
                  </strong>{' '}
                  unmapped
                </p>
              ) : (
                <p className="mt-0.5 text-sm text-ink">
                  Report processed into the property&apos;s night-audit pipeline.
                </p>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {batch && batch.unmapped > 0 && (
                <Link
                  to="/coverage"
                  className="rounded-control border border-warn-amber/50 bg-surface-raised px-3 py-1.5 text-xs font-semibold text-ink hover:bg-surface-sunken"
                >
                  Review unmapped codes
                </Link>
              )}
              <Link
                to="/night-audit"
                className="rounded-control border border-line bg-surface-raised px-3 py-1.5 text-xs font-semibold text-ink hover:bg-surface-sunken"
              >
                Open Night Audit
              </Link>
            </div>
          </div>
        )}

        {/* Action bar */}
        <div className="flex flex-col gap-3 rounded-control border border-line bg-surface p-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-muted">Property</span>
              <select
                aria-label="Reassign property"
                className={controlClass}
                value={overrideProperty}
                onChange={(e) => setOverrideProperty(e.target.value)}
              >
                <option value="">Unassigned</option>
                {properties.map((p) => (
                  <option key={p.property_id} value={p.property_id}>
                    {p.property_id}
                    {p.name ? ` — ${p.name}` : ` (${p.pms_source})`}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1">
              <span className="text-xs font-medium text-ink-muted">Business date</span>
              <input
                type="date"
                aria-label="Business date override"
                className={`${controlClass} font-mono`}
                value={overrideDate}
                onChange={(e) => setOverrideDate(e.target.value)}
              />
            </label>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={reprocessMutation.isPending || propertyReassignBlocked}
                title={
                  propertyReassignBlocked
                    ? 'Already processed items cannot be moved to a different property'
                    : 'Re-run ingestion on archived bytes'
                }
                onClick={handleReprocess}
                className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-semibold text-accent-contrast transition-opacity hover:opacity-95 disabled:opacity-45"
              >
                {reprocessMutation.isPending ? 'Reprocessing…' : 'Reprocess'}
              </button>

              <button
                type="button"
                disabled={
                  reprocessMutation.isPending ||
                  overrideDate === '' ||
                  dateOverrideBlocked ||
                  propertyReassignBlocked
                }
                title={
                  dateOverrideBlocked
                    ? 'Already processed items cannot be reprocessed onto a different business date'
                    : propertyReassignBlocked
                      ? 'Already processed items cannot be moved to a different property'
                      : 'Re-run ingestion with the selected business date'
                }
                onClick={handleReprocessWithDate}
                className="rounded-control border border-line-strong bg-surface-raised px-3.5 py-1.5 text-xs font-semibold text-ink hover:bg-surface-sunken disabled:opacity-45"
              >
                Reprocess with date
              </button>

              <button
                type="button"
                disabled={downloadMutation.isPending}
                title="Download original archived file"
                onClick={() => downloadMutation.mutate()}
                className="rounded-control border border-line-strong bg-surface-raised px-3.5 py-1.5 text-xs font-semibold text-ink hover:bg-surface-sunken disabled:opacity-45"
              >
                {downloadMutation.isPending ? 'Downloading…' : 'Download'}
              </button>
            </div>
          </div>

          {downloadMutation.isError && (
            <p role="alert" className="text-xs text-danger-red">
              Download failed: {errorMessage(downloadMutation.error)}
            </p>
          )}

          {(dateOverrideBlocked || propertyReassignBlocked) && (
            <p className="text-xs text-ink-muted">
              Already processed items cannot be reprocessed onto a different business date or
              property so previously posted facts are never orphaned.
            </p>
          )}

          {reprocessNotice && !reprocessMutation.isError && (
            <p role="status" className="text-xs font-medium text-ok-green">
              {reprocessNotice}
            </p>
          )}

          {reprocessMutation.isError && (
            <p role="alert" className="text-xs font-medium text-danger-red">
              Reprocess failed: {errorMessage(reprocessMutation.error)}
            </p>
          )}
        </div>
      </Card>

      <SafePreviewCard
        preview={previewQuery.data}
        isLoading={previewQuery.isLoading}
        isError={previewQuery.isError}
        error={previewQuery.error}
      />
    </div>
  )
}

function AdminInboxWorkspace() {
  const { properties } = useGlobalProperty()
  const orgProperties = properties ?? []

  const [statusTab, setStatusTab] = useState<StatusTabKey>('all')
  const [propertyFilter, setPropertyFilter] = useState<string>('')
  const [formatFilter, setFormatFilter] = useState<InboxFormat | ''>('')
  const [channelFilter, setChannelFilter] = useState<InboxChannel | ''>('')
  const [searchQuery, setSearchQuery] = useState<string>('')
  const [dateFrom, setDateFrom] = useState<string>('')
  const [dateTo, setDateTo] = useState<string>('')
  const [pickedItemId, setPickedItemId] = useState<number | null>(null)

  const apiStatus = STATUS_TABS.find((t) => t.key === statusTab)?.apiStatus
  const trimmedSearch = searchQuery.trim()
  const hasSearchFilters = trimmedSearch !== '' || dateFrom !== '' || dateTo !== ''

  const listQuery = useQuery({
    queryKey: [
      'inbox',
      {
        status: apiStatus,
        propertyFilter,
        formatFilter,
        channelFilter,
        q: trimmedSearch,
        dateFrom,
        dateTo,
      },
    ],
    queryFn: () =>
      getInboxItems({
        status: apiStatus,
        property_id: propertyFilter || undefined,
        format: formatFilter || undefined,
        channel: channelFilter || undefined,
        q: trimmedSearch || undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        limit: 100,
      }),
  })

  const items = listQuery.data?.items ?? []
  const counts = listQuery.data?.counts ?? {
    all: 0,
    needs_attention: 0,
    processed: 0,
    duplicate: 0,
  }

  const selectedItem = useMemo<InboxItem | null>(() => {
    if (items.length === 0) return null
    if (pickedItemId !== null) {
      const match = items.find((it) => it.item_id === pickedItemId)
      if (match) return match
    }
    return items[0] ?? null
  }, [items, pickedItemId])

  const tabCount = (key: StatusTabKey): number => {
    switch (key) {
      case 'needs_attention':
        return counts.needs_attention
      case 'all':
        return counts.all
      case 'processed':
        return counts.processed
      case 'duplicate':
        return counts.duplicate
    }
  }

  const [topbarSlot, setTopbarSlot] = useState<HTMLElement | null>(null)
  useEffect(() => {
    setTopbarSlot(document.getElementById('topbar-slot'))
  }, [])

  const propertyFilterSelect = (
    <select
      aria-label="Filter by property"
      title="Filter inbox by property"
      className={
        topbarSlot !== null
          ? 'rounded-full border border-line bg-surface px-3 py-1.5 text-sm font-medium text-ink'
          : controlClass
      }
      value={propertyFilter}
      onChange={(e) => setPropertyFilter(e.target.value)}
    >
      <option value="">All properties</option>
      {orgProperties.map((p) => (
        <option key={p.property_id} value={p.property_id}>
          {p.property_id}
          {p.name ? ` — ${p.name}` : ''}
        </option>
      ))}
    </select>
  )

  return (
    <div className="flex flex-col gap-4">
      {topbarSlot !== null && createPortal(propertyFilterSelect, topbarSlot)}
      {/* Top filter bar */}
      <Card className="flex flex-col gap-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div
            role="tablist"
            aria-label="Inbox status filter"
            className="inline-flex flex-wrap rounded-control border border-line bg-surface-sunken p-0.5"
          >
            {STATUS_TABS.map((tab) => {
              const active = statusTab === tab.key
              const count = tabCount(tab.key)
              return (
                <button
                  key={tab.key}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setStatusTab(tab.key)}
                  className={`inline-flex items-center gap-1.5 rounded-control px-3 py-1.5 text-xs font-semibold transition-colors ${
                    active
                      ? 'bg-surface-raised text-ink shadow-xs'
                      : 'text-ink-muted hover:text-ink'
                  }`}
                >
                  <span>{tab.label}</span>
                  <span
                    className={`rounded-full px-1.5 py-0.5 font-mono text-[10.5px] ${
                      tab.key === 'needs_attention' && count > 0
                        ? 'bg-warn-amber-soft text-warn-amber'
                        : 'bg-surface-sunken text-ink-muted'
                    }`}
                  >
                    {count}
                  </span>
                </button>
              )
            })}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {topbarSlot === null && propertyFilterSelect}

            <select
              aria-label="Filter by format"
              className={controlClass}
              value={formatFilter}
              onChange={(e) => setFormatFilter(e.target.value as InboxFormat | '')}
            >
              <option value="">All formats</option>
              <option value="xml">XML</option>
              <option value="pdf">PDF</option>
              <option value="xlsx">XLSX</option>
              <option value="text">Text</option>
              <option value="unknown">Other</option>
            </select>

            <select
              aria-label="Filter by channel"
              className={controlClass}
              value={channelFilter}
              onChange={(e) => setChannelFilter(e.target.value as InboxChannel | '')}
            >
              <option value="">All channels</option>
              <option value="email">Email</option>
              <option value="upload">Upload</option>
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 border-t border-line/70 pt-3">
          <input
            type="search"
            aria-label="Search inbox"
            placeholder="Search filename, sender, subject, report, or error…"
            className={`${controlClass} min-w-[16rem] flex-1`}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
          <div className="flex flex-wrap items-center gap-2">
            <label className="flex items-center gap-1.5 text-xs text-ink-muted">
              <span>From</span>
              <input
                type="date"
                aria-label="Business date from"
                className={controlClass}
                value={dateFrom}
                onChange={(e) => setDateFrom(e.target.value)}
              />
            </label>
            <label className="flex items-center gap-1.5 text-xs text-ink-muted">
              <span>To</span>
              <input
                type="date"
                aria-label="Business date to"
                className={controlClass}
                value={dateTo}
                onChange={(e) => setDateTo(e.target.value)}
              />
            </label>
            {hasSearchFilters && (
              <button
                type="button"
                onClick={() => {
                  setSearchQuery('')
                  setDateFrom('')
                  setDateTo('')
                }}
                className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 text-xs font-medium text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
              >
                Clear filters
              </button>
            )}
          </div>
        </div>
      </Card>

      {listQuery.isError && (
        <Card>
          <p role="alert" className="text-sm text-danger-red">
            Failed to load inbox: {errorMessage(listQuery.error)}
          </p>
        </Card>
      )}

      {/* Two-pane split layout */}
      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(300px,24rem)_minmax(0,1fr)]">
        {/* Left pane: message/file list */}
        <Card role="region" aria-label="Inbox items" className="overflow-hidden p-0">
          <div className="flex items-center justify-between border-b border-line bg-surface-sunken px-4 py-2.5">
            <span className={sectionHeadClass}>Received Files</span>
            <span className="font-mono text-xs text-ink-muted">
              {listQuery.data ? `${items.length} of ${listQuery.data.total}` : '—'}
            </span>
          </div>

          {listQuery.isLoading ? (
            <p className="p-4 text-sm text-ink-muted">Loading inbox items…</p>
          ) : items.length === 0 ? (
            <div className="p-6 text-center">
              <p className="text-sm font-medium text-ink">No files match these filters</p>
              <p className="mt-1 text-xs text-ink-muted">
                Forwarded night-audit emails and manual uploads will appear here automatically.
              </p>
            </div>
          ) : (
            <ul className="max-h-[72vh] divide-y divide-line overflow-y-auto">
              {items.map((item) => {
                const isSelected = selectedItem?.item_id === item.item_id
                const meta = STATUS_META[item.status]
                return (
                  <li key={item.item_id}>
                    <button
                      type="button"
                      aria-pressed={isSelected}
                      onClick={() => setPickedItemId(item.item_id)}
                      className={`flex w-full flex-col gap-1.5 px-4 py-3 text-left transition-colors ${
                        isSelected
                          ? 'border-l-2 border-l-accent bg-accent-soft/50'
                          : 'hover:bg-surface-sunken/70'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span
                          className="min-w-0 flex-1 truncate text-sm font-semibold text-ink"
                          title={item.filename}
                        >
                          {item.filename}
                        </span>
                        <span className="shrink-0 text-[11px] text-ink-faint">
                          {formatRelativeTime(item.received_at)}
                        </span>
                      </div>

                      <div className="flex flex-wrap items-center gap-1.5">
                        <ChannelPill channel={item.channel} />
                        <FormatChip format={item.detected_format} />
                        <Badge tone={meta.tone}>{meta.label}</Badge>
                        {item.property_id && (
                          <span className="rounded-control bg-surface-sunken px-1.5 py-0.5 font-mono text-[10.5px] font-medium text-ink-muted">
                            {item.property_id}
                          </span>
                        )}
                      </div>

                      {(item.sender || item.subject) && (
                        <p className="truncate text-xs text-ink-muted">
                          {item.subject ? item.subject : item.sender}
                        </p>
                      )}

                      <div className="flex items-center justify-between gap-2 text-[11px] text-ink-faint">
                        <span className="font-mono">
                          {item.business_date ? `Date: ${item.business_date}` : 'No business date'}
                        </span>
                        <span>{formatBytes(item.byte_size)}</span>
                      </div>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </Card>

        {/* Right pane: detail + safe preview */}
        <div role="region" aria-label="Item details" className="min-w-0">
          {selectedItem !== null ? (
            <InboxDetailPane
              key={selectedItem.item_id}
              fallbackItem={selectedItem}
              properties={orgProperties}
            />
          ) : (
            <Card>
              <p className="text-sm text-ink-muted">
                Select a received file on the left to inspect metadata, view a safe preview, or
                trigger reprocessing.
              </p>
            </Card>
          )}
        </div>
      </div>
    </div>
  )
}

export default function InboxPage() {
  const meQuery = useQuery({ queryKey: ['me'], queryFn: getMe })
  const isOrgAdmin = hasRole(meQuery.data, 'org_admin')

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Night-Audit Inbox"
        subtitle="Inspect every emailed attachment and manual upload across your properties, preview safely, override dates, and reprocess in one click."
      />

      {meQuery.isLoading ? (
        <Card>
          <p className="text-sm text-ink-muted">Checking permissions…</p>
        </Card>
      ) : !isOrgAdmin ? (
        <Card role="region" aria-label="Access restricted">
          <h2 className="text-sm font-semibold text-ink">Access restricted</h2>
          <p className="mt-1 text-xs text-ink-muted">
            The Admin Night-Audit Inbox is limited to organization administrators (
            <code className="font-mono">org_admin</code>). Contact your organization admin if you
            need to inspect or reprocess raw night-audit files.
          </p>
        </Card>
      ) : (
        <AdminInboxWorkspace />
      )}
    </div>
  )
}
