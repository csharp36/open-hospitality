import { useState, useSyncExternalStore, type FormEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from '@tanstack/react-router'

import {
  createSupportGrant,
  endSupportSession,
  getMe,
  getSupportGrants,
  redeemSupportCode,
  revokeSupportGrant,
} from '../api/client'
import type {
  CreatedSupportGrant,
  SupportGrantScope,
  SupportGrantStatus,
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
import { hasRole } from '../lib/roles'
import {
  clearSupportSession,
  getSupportSession,
  setSupportSession,
  subscribeSupportSession,
} from '../lib/supportSession'

type SupportTab = 'owner' | 'redeem'

const STATUS_BADGE: Record<SupportGrantStatus, { label: string; tone: BadgeTone }> = {
  active: { label: 'Active', tone: 'warn' },
  pending: { label: 'Pending', tone: 'info' },
  revoked: { label: 'Revoked', tone: 'danger' },
  expired: { label: 'Expired', tone: 'neutral' },
}

function formatScope(scope: SupportGrantScope): string {
  return scope === 'read_only' ? 'Read-only' : 'Read + write'
}

function formatTimestamp(iso: string | null): string {
  if (!iso) return '—'
  const parsed = Date.parse(iso)
  if (Number.isNaN(parsed)) return iso
  return new Date(parsed).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

function OwnerSupportView() {
  const qc = useQueryClient()
  const [scope, setScope] = useState<SupportGrantScope>('read_only')
  const [ttlHours, setTtlHours] = useState<number>(4)
  const [reason, setReason] = useState('')
  const [createdGrant, setCreatedGrant] = useState<CreatedSupportGrant | null>(null)
  const [copied, setCopied] = useState(false)

  const grantsQuery = useQuery({
    queryKey: ['support-grants'],
    queryFn: getSupportGrants,
  })

  const createMutation = useMutation({
    mutationFn: () =>
      createSupportGrant({
        scope,
        ttl_hours: ttlHours,
        reason: reason.trim(),
      }),
    onSuccess: (grant) => {
      setCreatedGrant(grant)
      setCopied(false)
      setReason('')
      void qc.invalidateQueries({ queryKey: ['support-grants'] })
    },
  })

  const revokeMutation = useMutation({
    mutationFn: (grantId: number) => revokeSupportGrant(grantId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['support-grants'] })
    },
  })

  function handleCreate(e: FormEvent) {
    e.preventDefault()
    if (!reason.trim() || createMutation.isPending) return
    createMutation.mutate()
  }

  async function handleCopyCode(code: string) {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
    } catch {
      // Clipboard API may be unavailable in non-secure contexts; the code
      // remains selectable via select-all.
    }
  }

  const grants = grantsQuery.data?.grants ?? []
  const auditEvents = grantsQuery.data?.audit_events ?? []

  return (
    <div className="flex flex-col gap-5">
      <Card
        role="region"
        aria-label="Zero standing access posture"
        className="border-accent/25 bg-accent-soft/40"
      >
        <div className="flex flex-col gap-1.5">
          <p className={sectionHeadClass}>Zero Standing Access</p>
          <p className="text-sm leading-relaxed text-ink">
            Open Hospitality engineers hold zero standing access to your hotel&apos;s data.
            Generate a single-use, time-boxed code below whenever you want help troubleshooting
            an issue. Sealed employee PII (ADR-004) and suppressed single-employee wages
            (ADR-006) remain hidden even during a support session.
          </p>
        </div>
      </Card>

      <Card role="region" aria-label="Temporary Support Access">
        <div className="mb-4">
          <h2 className="text-base font-semibold text-ink">Temporary Support Access</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Issue a single-use code scoped to your organization. You can revoke access immediately
            at any time.
          </p>
        </div>

        <form onSubmit={handleCreate} className="grid grid-cols-1 gap-4 md:grid-cols-12">
          <label className="flex flex-col gap-1 md:col-span-3">
            <span className="text-xs font-medium text-ink-muted">Access scope</span>
            <select
              aria-label="Access scope"
              className={controlClass}
              value={scope}
              onChange={(e) => setScope(e.target.value as SupportGrantScope)}
            >
              <option value="read_only">Read-only (recommended)</option>
              <option value="read_write">Read + write</option>
            </select>
          </label>

          <label className="flex flex-col gap-1 md:col-span-2">
            <span className="text-xs font-medium text-ink-muted">Duration</span>
            <select
              aria-label="Duration"
              className={controlClass}
              value={ttlHours}
              onChange={(e) => setTtlHours(Number(e.target.value))}
            >
              <option value={1}>1 hour</option>
              <option value={4}>4 hours</option>
              <option value={24}>24 hours</option>
            </select>
          </label>

          <label className="flex flex-col gap-1 md:col-span-5">
            <span className="text-xs font-medium text-ink-muted">Reason / bug note</span>
            <input
              type="text"
              required
              aria-label="Reason / bug note"
              placeholder="e.g. Investigating missing Opera night audit room revenue line"
              className={controlClass}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>

          <div className="flex items-end md:col-span-2">
            <button
              type="submit"
              disabled={!reason.trim() || createMutation.isPending}
              className="w-full rounded-control bg-accent px-3 py-1.5 text-sm font-semibold text-accent-contrast transition-opacity hover:opacity-95 disabled:opacity-50"
            >
              {createMutation.isPending ? 'Generating…' : 'Generate one-time code'}
            </button>
          </div>
        </form>

        {createMutation.isError && (
          <p role="alert" className="mt-3 text-xs font-medium text-danger-red">
            {errorMessage(createMutation.error)}
          </p>
        )}

        {createdGrant !== null && (
          <div
            role="status"
            aria-label="One-time support code"
            className="mt-4 rounded-card border border-warn-amber/40 bg-warn-amber-soft p-4"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <p className="text-xs font-bold uppercase tracking-wide text-warn-amber">
                  One-Time Support Code — Shown Once
                </p>
                <p className="mt-1 text-xs text-ink">
                  Share this code with your Open Hospitality support engineer. For security, it
                  will not be shown again once you leave this page or dismiss this box.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setCreatedGrant(null)}
                className="text-xs font-medium text-ink-muted hover:text-ink"
              >
                Dismiss
              </button>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <code
                data-testid="one-time-support-code"
                className="flex-1 select-all rounded-control border border-line bg-surface-raised px-3 py-2 font-mono text-sm font-semibold text-ink"
              >
                {createdGrant.one_time_code}
              </code>
              <button
                type="button"
                onClick={() => void handleCopyCode(createdGrant.one_time_code)}
                className="rounded-control border border-line-strong bg-surface-raised px-3 py-2 text-xs font-semibold text-ink hover:bg-surface-sunken"
              >
                {copied ? 'Copied' : 'Copy code'}
              </button>
            </div>
            <p className="mt-2 text-xs text-ink-muted">
              Scope: {formatScope(createdGrant.scope)} · Expires{' '}
              {formatTimestamp(createdGrant.expires_at)}
            </p>
          </div>
        )}
      </Card>

      <Card role="region" aria-label="Active and Past Grants">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-ink">Active &amp; Past Grants</h2>
            <p className="mt-0.5 text-xs text-ink-muted">
              Revoking a pending or active grant invalidates the support session on the very next
              request.
            </p>
          </div>
        </div>

        {grantsQuery.isError && (
          <p role="alert" className="mb-2 text-xs font-medium text-danger-red">
            {errorMessage(grantsQuery.error)}
          </p>
        )}
        {revokeMutation.isError && (
          <p role="alert" className="mb-2 text-xs font-medium text-danger-red">
            {errorMessage(revokeMutation.error)}
          </p>
        )}

        {grantsQuery.isLoading ? (
          <p className="text-xs text-ink-muted">Loading support grants…</p>
        ) : grants.length === 0 ? (
          <p className="text-xs text-ink-muted">
            No support access grants have been issued for this organization.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead>
                <tr className="border-b border-line">
                  <th className={headCellClass}>Status</th>
                  <th className={headCellClass}>Scope</th>
                  <th className={headCellClass}>Reason</th>
                  <th className={headCellClass}>Created / Redeemed</th>
                  <th className={headCellClass}>Expires</th>
                  <th className="py-1.5 text-right text-xs font-semibold text-ink-muted">
                    Action
                  </th>
                </tr>
              </thead>
              <tbody>
                {grants.map((grant) => {
                  const statusMeta = STATUS_BADGE[grant.status]
                  const revocable = grant.status === 'pending' || grant.status === 'active'
                  return (
                    <tr key={grant.grant_id} className="border-b border-line/60">
                      <td className={cellClass}>
                        <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                      </td>
                      <td className={`${cellClass} whitespace-nowrap font-medium text-ink`}>
                        {formatScope(grant.scope)}
                      </td>
                      <td className={`${cellClass} text-ink`}>{grant.reason}</td>
                      <td className={`${cellClass} text-xs text-ink-muted`}>
                        <div>Created by {grant.created_by_username}</div>
                        {grant.redeemed_by_username ? (
                          <div className="text-ink">
                            Redeemed by {grant.redeemed_by_username} (
                            {formatTimestamp(grant.redeemed_at)})
                          </div>
                        ) : (
                          <div>Not yet redeemed</div>
                        )}
                      </td>
                      <td className={`${cellClass} whitespace-nowrap text-xs text-ink-muted`}>
                        {formatTimestamp(grant.expires_at)}
                      </td>
                      <td className="py-1.5 text-right align-top">
                        {revocable ? (
                          <button
                            type="button"
                            disabled={revokeMutation.isPending}
                            onClick={() => revokeMutation.mutate(grant.grant_id)}
                            className="rounded-control border border-danger-red/40 bg-danger-red-soft px-2.5 py-1 text-xs font-semibold text-danger-red hover:opacity-90 disabled:opacity-50"
                          >
                            Revoke immediately
                          </button>
                        ) : (
                          <span className="text-xs text-ink-faint">
                            {grant.revoked_at
                              ? `Revoked ${formatTimestamp(grant.revoked_at)}`
                              : 'Closed'}
                          </span>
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

      <Card role="region" aria-label="Support Activity Audit Log">
        <div className="mb-3">
          <h2 className="text-base font-semibold text-ink">Support Activity Audit Log</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Append-only record of every support grant creation, redemption, revocation, and
            session termination.
          </p>
        </div>

        {grantsQuery.isLoading ? (
          <p className="text-xs text-ink-muted">Loading audit activity…</p>
        ) : auditEvents.length === 0 ? (
          <p className="text-xs text-ink-muted">No support audit events recorded yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead>
                <tr className="border-b border-line">
                  <th className={headCellClass}>Occurred at</th>
                  <th className={headCellClass}>Action</th>
                  <th className={headCellClass}>Actor</th>
                  <th className={headCellClass}>Resource</th>
                </tr>
              </thead>
              <tbody>
                {auditEvents.map((ev) => (
                  <tr key={ev.event_id} className="border-b border-line/60">
                    <td className={`${cellClass} whitespace-nowrap text-xs text-ink-muted`}>
                      {formatTimestamp(ev.occurred_at)}
                    </td>
                    <td className={`${cellClass} font-mono text-xs font-medium text-ink`}>
                      {ev.action}
                    </td>
                    <td className={`${cellClass} font-mono text-xs text-ink-muted`}>
                      {ev.actor_subject}
                    </td>
                    <td className={`${cellClass} font-mono text-xs text-ink-muted`}>
                      {ev.resource_id}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}

function SupportEngineerRedeemView() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const activeSession = useSyncExternalStore(subscribeSupportSession, getSupportSession)
  const [code, setCode] = useState('')
  const [ending, setEnding] = useState(false)

  const redeemMutation = useMutation({
    mutationFn: (rawCode: string) => redeemSupportCode(rawCode),
    onSuccess: (res) => {
      setSupportSession({
        token: res.support_session_token,
        grant_id: res.grant_id,
        org_alias: res.org_alias,
        org_name: res.org_name,
        scope: res.scope,
        reason: res.reason,
        expires_at: res.expires_at,
      })
      setCode('')
      void qc.invalidateQueries()
      void navigate({ to: '/dashboard' })
    },
  })

  function handleRedeem(e: FormEvent) {
    e.preventDefault()
    if (!code.trim() || redeemMutation.isPending) return
    redeemMutation.mutate(code.trim())
  }

  async function handleEndActive() {
    setEnding(true)
    try {
      await endSupportSession()
    } catch {
      // Clear locally even if the grant was already revoked or expired.
    } finally {
      clearSupportSession()
      void qc.invalidateQueries()
      setEnding(false)
    }
  }

  return (
    <div className="flex flex-col gap-5">
      {activeSession !== null && (
        <Card
          role="region"
          aria-label="Current support session"
          className="border-warn-amber/40 bg-warn-amber-soft"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="text-xs font-bold uppercase tracking-wide text-warn-amber">
                Active Support Session in This Tab
              </p>
              <p className="mt-1 text-sm font-medium text-ink">
                {activeSession.org_name} ({activeSession.org_alias}) ·{' '}
                {formatScope(activeSession.scope)} · Expires{' '}
                {formatTimestamp(activeSession.expires_at)}
              </p>
              <p className="mt-0.5 text-xs text-ink-muted">Reason: {activeSession.reason}</p>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void navigate({ to: '/dashboard' })}
                className="rounded-control border border-line-strong bg-surface-raised px-3 py-1.5 text-xs font-semibold text-ink hover:bg-surface-sunken"
              >
                Open tenant dashboard
              </button>
              <button
                type="button"
                disabled={ending}
                onClick={() => void handleEndActive()}
                className="rounded-control border border-danger-red/40 bg-surface-raised px-3 py-1.5 text-xs font-semibold text-danger-red hover:bg-danger-red-soft disabled:opacity-50"
              >
                {ending ? 'Ending…' : 'End session'}
              </button>
            </div>
          </div>
        </Card>
      )}

      <Card role="region" aria-label="Redeem Support Code">
        <div className="mb-4">
          <h2 className="text-base font-semibold text-ink">Redeem Support Code</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Paste the single-use <code className="font-mono">&lt;org_alias&gt;.&lt;secret&gt;</code>{' '}
            code provided by the hotel&apos;s organization administrator. The resulting support
            session is strictly tab-scoped and automatically sends{' '}
            <code className="font-mono">X-Support-Grant</code> until ended or expired.
          </p>
        </div>

        <form onSubmit={handleRedeem} className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <label className="flex flex-1 flex-col gap-1">
            <span className="text-xs font-medium text-ink-muted">One-time support code</span>
            <input
              type="text"
              required
              autoComplete="off"
              spellCheck={false}
              aria-label="One-time support code"
              placeholder="e.g. harbor-hotel.a1b2c3d4e5f6..."
              className={`${controlClass} font-mono`}
              value={code}
              onChange={(e) => setCode(e.target.value)}
            />
          </label>
          <button
            type="submit"
            disabled={!code.trim() || redeemMutation.isPending}
            className="rounded-control bg-accent px-4 py-1.5 text-sm font-semibold text-accent-contrast transition-opacity hover:opacity-95 disabled:opacity-50"
          >
            {redeemMutation.isPending ? 'Starting session…' : 'Start support session'}
          </button>
        </form>

        {redeemMutation.isError && (
          <p role="alert" className="mt-3 text-xs font-medium text-danger-red">
            {errorMessage(redeemMutation.error)}
          </p>
        )}
      </Card>
    </div>
  )
}

export default function SupportPage() {
  const meQuery = useQuery({ queryKey: ['me'], queryFn: getMe })
  const isOrgAdmin = hasRole(meQuery.data, 'org_admin')
  const isPlatformSupport = hasRole(meQuery.data, 'platform_support')

  const [selectedTab, setSelectedTab] = useState<SupportTab | null>(null)
  const effectiveTab: SupportTab =
    selectedTab ?? (isOrgAdmin ? 'owner' : isPlatformSupport ? 'redeem' : 'owner')

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Support Access"
        subtitle="Consent-gated, time-boxed support grants with zero standing developer access and full tenant audit visibility."
        actions={
          isOrgAdmin && isPlatformSupport ? (
            <div
              role="tablist"
              aria-label="Support access views"
              className="inline-flex rounded-control border border-line bg-surface-sunken p-0.5"
            >
              <button
                type="button"
                role="tab"
                aria-selected={effectiveTab === 'owner'}
                onClick={() => setSelectedTab('owner')}
                className={`rounded-control px-3 py-1 text-xs font-semibold transition-colors ${
                  effectiveTab === 'owner'
                    ? 'bg-surface-raised text-ink shadow-xs'
                    : 'text-ink-muted hover:text-ink'
                }`}
              >
                Temporary Support Access
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={effectiveTab === 'redeem'}
                onClick={() => setSelectedTab('redeem')}
                className={`rounded-control px-3 py-1 text-xs font-semibold transition-colors ${
                  effectiveTab === 'redeem'
                    ? 'bg-surface-raised text-ink shadow-xs'
                    : 'text-ink-muted hover:text-ink'
                }`}
              >
                Redeem Support Code
              </button>
            </div>
          ) : undefined
        }
      />

      {meQuery.isLoading ? (
        <Card>
          <p className="text-sm text-ink-muted">Checking permissions…</p>
        </Card>
      ) : !isOrgAdmin && !isPlatformSupport ? (
        <Card>
          <h2 className="text-sm font-semibold text-ink">Access restricted</h2>
          <p className="mt-1 text-xs text-ink-muted">
            Issuing or revoking temporary support access grants requires the{' '}
            <code className="font-mono">org_admin</code> role. Redeeming a support code requires
            the <code className="font-mono">platform_support</code> role.
          </p>
        </Card>
      ) : effectiveTab === 'redeem' && isPlatformSupport ? (
        <SupportEngineerRedeemView />
      ) : (
        <OwnerSupportView />
      )}
    </div>
  )
}
