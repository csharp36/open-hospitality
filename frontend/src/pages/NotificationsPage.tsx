import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  createNotificationRoute,
  deactivateNotificationRoute,
  dispatchDailyDigest,
  getNotificationDeliveries,
  getNotificationRoutes,
} from '../api/client'
import type { NotificationChannel, NotificationEventType } from '../api/types'
import { Badge, Card, PageHeader, controlClass } from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'

const EVENT_LABELS: Record<NotificationEventType, string> = {
  daily_digest: 'Daily Operating Digest',
  night_audit_flagged: 'Night Audit Flagged',
  ap_bill_approval: 'AP Bill Approval',
  dscr_breach: 'DSCR Covenant Breach',
  mapping_exception: 'USALI Mapping Exception',
}

export default function NotificationsPage() {
  const { property, selected } = useGlobalProperty()
  const qc = useQueryClient()

  const routesQuery = useQuery({
    queryKey: ['notification-routes', property],
    queryFn: () => getNotificationRoutes(property),
  })

  const deliveriesQuery = useQuery({
    queryKey: ['notification-deliveries', property],
    queryFn: () => getNotificationDeliveries(property),
  })

  const [scope, setScope] = useState<'property' | 'org'>('property')
  const [channel, setChannel] = useState<NotificationChannel>('email')
  const [eventType, setEventType] = useState<NotificationEventType>('daily_digest')
  const [recipient, setRecipient] = useState('')
  const [recipientName, setRecipientName] = useState('')
  const [digestDateOverride, setDigestDateOverride] = useState<string | null>(null)
  const digestDate = digestDateOverride ?? selected?.last_date ?? ''

  const addRoute = useMutation({
    mutationFn: () =>
      createNotificationRoute({
        property_id: scope === 'property' ? (property ?? null) : null,
        channel,
        event_type: eventType,
        recipient,
        recipient_name: recipientName.trim() || null,
      }),
    onSuccess: () => {
      setRecipient('')
      setRecipientName('')
      void qc.invalidateQueries({ queryKey: ['notification-routes'] })
    },
  })

  const removeRoute = useMutation({
    mutationFn: (id: number) => deactivateNotificationRoute(id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['notification-routes'] }),
  })

  const sendDigest = useMutation({
    mutationFn: () =>
      dispatchDailyDigest({
        property_id: property!,
        business_date: digestDate,
      }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['notification-deliveries'] }),
  })

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Notifications"
        subtitle="Per-property and org-wide recipients across Email, Slack, and SMS — honoring API disclosure suppression rules with an append-only audit log."
      />

      <Card role="region" aria-label="add notification route">
        <h2 className="mb-3 text-sm font-semibold text-ink">Add Notification Recipient</h2>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-6">
          <select
            aria-label="Scope"
            className={controlClass}
            value={scope}
            onChange={(e) => setScope(e.target.value as 'property' | 'org')}
          >
            <option value="property">Active property ({property ?? 'none'})</option>
            <option value="org">All properties (org-wide)</option>
          </select>
          <select
            aria-label="Channel"
            className={controlClass}
            value={channel}
            onChange={(e) => setChannel(e.target.value as NotificationChannel)}
          >
            <option value="email">Email</option>
            <option value="slack">Slack</option>
            <option value="sms">SMS</option>
          </select>
          <select
            aria-label="Event Type"
            className={controlClass}
            value={eventType}
            onChange={(e) => setEventType(e.target.value as NotificationEventType)}
          >
            {(Object.keys(EVENT_LABELS) as NotificationEventType[]).map((k) => (
              <option key={k} value={k}>
                {EVENT_LABELS[k]}
              </option>
            ))}
          </select>
          <input
            aria-label="Recipient"
            placeholder={channel === 'email' ? 'gm@hotel.com' : channel === 'slack' ? '#ops-alerts' : '+14155550100'}
            className={controlClass}
            value={recipient}
            onChange={(e) => setRecipient(e.target.value)}
          />
          <input
            aria-label="Label"
            placeholder="Recipient name (optional)"
            className={controlClass}
            value={recipientName}
            onChange={(e) => setRecipientName(e.target.value)}
          />
          <button
            type="button"
            className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
            disabled={!recipient.trim() || addRoute.isPending}
            onClick={() => addRoute.mutate()}
          >
            Add Route
          </button>
        </div>
        {addRoute.isError && (
          <p className="mt-2 text-xs text-danger-red">{errorMessage(addRoute.error)}</p>
        )}
      </Card>

      <Card role="region" aria-label="active routes">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink">Active Routes</h2>
          {property && (
            <div className="flex items-center gap-2">
              <input
                type="date"
                aria-label="Digest Date"
                className={controlClass}
                value={digestDate}
                onChange={(e) => setDigestDateOverride(e.target.value)}
              />
              <button
                type="button"
                className="rounded-md border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-50"
                disabled={!digestDate || sendDigest.isPending}
                onClick={() => sendDigest.mutate()}
              >
                Send Daily Digest
              </button>
            </div>
          )}
        </div>
        {sendDigest.data && (
          <p className="mb-2 text-xs text-ok-green">
            Dispatched {sendDigest.data.dispatched_count} digest delivery(s).
          </p>
        )}
        {routesQuery.isError && (
          <p className="text-xs text-danger-red">{errorMessage(routesQuery.error)}</p>
        )}
        {(routesQuery.data?.length ?? 0) === 0 ? (
          <p className="text-xs text-ink-muted">No notification routes configured yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-line text-ink-muted">
                  <th className="py-1.5 pr-3">Scope</th>
                  <th className="py-1.5 pr-3">Channel</th>
                  <th className="py-1.5 pr-3">Event</th>
                  <th className="py-1.5 pr-3">Recipient</th>
                  <th className="py-1.5 text-right">Action</th>
                </tr>
              </thead>
              <tbody>
                {routesQuery.data?.map((r) => (
                  <tr key={r.route_id} className="border-b border-line/60">
                    <td className="py-1.5 pr-3 font-mono text-ink">
                      {r.property_id ?? 'Org-wide'}
                    </td>
                    <td className="py-1.5 pr-3 uppercase text-ink-muted">{r.channel}</td>
                    <td className="py-1.5 pr-3 text-ink">
                      {EVENT_LABELS[r.event_type] ?? r.event_type}
                    </td>
                    <td className="py-1.5 pr-3 text-ink">
                      {r.recipient}
                      {r.recipient_name ? ` (${r.recipient_name})` : ''}
                    </td>
                    <td className="py-1.5 text-right">
                      <button
                        type="button"
                        className="text-danger-red hover:underline"
                        onClick={() => removeRoute.mutate(r.route_id)}
                      >
                        Remove
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card role="region" aria-label="delivery audit log">
        <h2 className="mb-3 text-sm font-semibold text-ink">
          Delivery Audit Log (Append-Only)
        </h2>
        {(deliveriesQuery.data?.length ?? 0) === 0 ? (
          <p className="text-xs text-ink-muted">No notifications dispatched yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-line text-ink-muted">
                  <th className="py-1.5 pr-3">Channel</th>
                  <th className="py-1.5 pr-3">Recipient</th>
                  <th className="py-1.5 pr-3">Subject &amp; Preview</th>
                  <th className="py-1.5 pr-3">Status</th>
                  <th className="py-1.5 text-right">Disclosure</th>
                </tr>
              </thead>
              <tbody>
                {deliveriesQuery.data?.map((d) => (
                  <tr key={d.delivery_id} className="border-b border-line/60 align-top">
                    <td className="py-1.5 pr-3 uppercase text-ink-muted">{d.channel}</td>
                    <td className="py-1.5 pr-3 font-mono text-ink">{d.recipient}</td>
                    <td className="py-1.5 pr-3">
                      <div className="font-medium text-ink">{d.subject}</div>
                      <pre className="mt-0.5 whitespace-pre-wrap font-sans text-[11px] text-ink-muted">
                        {d.body_preview}
                      </pre>
                    </td>
                    <td className="py-1.5 pr-3">
                      <Badge tone={d.status === 'failed' ? 'danger' : 'ok'}>
                        {d.status} ({d.provider})
                      </Badge>
                    </td>
                    <td className="py-1.5 text-right">
                      {d.disclosure_redacted ? (
                        <Badge tone="warn">Redacted</Badge>
                      ) : (
                        <span className="text-ink-muted">Clean</span>
                      )}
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
