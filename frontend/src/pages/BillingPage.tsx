import { useMutation, useQuery } from '@tanstack/react-query'
import { getRouteApi } from '@tanstack/react-router'

import {
  createBillingCheckout,
  createBillingPortal,
  getBillingStatus,
  getMe,
} from '../api/client'
import type { BillingSubscriptionStatus } from '../api/types'
import { Badge, Card, PageHeader, sectionHeadClass, type BadgeTone } from '../components/ui'
import { errorMessage } from '../lib/errors'
import { hasRole } from '../lib/roles'
import { usePropertyFormat } from '../lib/usePropertyFormat'

// getRouteApi avoids a circular value import between router.tsx and BillingPage.tsx.
const route = getRouteApi('/billing')

const STATUS_BADGE: Record<BillingSubscriptionStatus, { label: string; tone: BadgeTone }> = {
  trialing: { label: 'Trialing', tone: 'info' },
  active: { label: 'Active', tone: 'ok' },
  past_due: { label: 'Past Due', tone: 'danger' },
  canceled: { label: 'Canceled', tone: 'warn' },
  not_started: { label: 'Not Started', tone: 'warn' },
  incomplete: { label: 'Incomplete', tone: 'warn' },
}

export default function BillingPage() {
  const { checkout } = route.useSearch()
  const { fmtDate } = usePropertyFormat()
  const formatDate = (iso: string | null): string => (iso ? fmtDate(iso) : '—')

  const meQuery = useQuery({ queryKey: ['me'], queryFn: getMe })
  const billingQuery = useQuery({
    queryKey: ['billing-status'],
    queryFn: getBillingStatus,
  })

  const checkoutMutation = useMutation({
    mutationFn: createBillingCheckout,
    onSuccess: (res) => {
      window.location.assign(res.checkout_url)
    },
  })

  const portalMutation = useMutation({
    mutationFn: createBillingPortal,
    onSuccess: (res) => {
      window.location.assign(res.portal_url)
    },
  })

  const isOrgAdmin = hasRole(meQuery.data, 'org_admin')
  const billing = billingQuery.data

  const canStartCheckout =
    billing !== undefined &&
    (!billing.has_subscription ||
      billing.status === 'incomplete' ||
      billing.status === 'canceled' ||
      billing.status === 'not_started')

  const statusMeta = billing ? STATUS_BADGE[billing.status] : null

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Billing & Subscription"
        subtitle="Manage your per-property subscription, payment method, and Stripe invoices."
      />

      {checkout === 'success' && (
        <div
          role="status"
          aria-label="Checkout completed"
          className="rounded-card border border-ok-green/40 bg-ok-green-soft px-4 py-3 text-sm font-medium text-ok-green"
        >
          Stripe Checkout completed — your payment method is on file and your subscription status
          will reflect any updates momentarily.
        </div>
      )}

      {checkout === 'canceled' && (
        <div
          role="status"
          aria-label="Checkout canceled"
          className="rounded-card border border-warn-amber/40 bg-warn-amber-soft px-4 py-3 text-sm font-medium text-warn-amber"
        >
          Stripe Checkout was canceled — no card was charged. You can add your payment method
          whenever you&apos;re ready.
        </div>
      )}

      {billingQuery.isLoading ? (
        <Card>
          <p className="text-sm text-ink-muted">Loading billing status…</p>
        </Card>
      ) : billingQuery.isError ? (
        <Card>
          <p role="alert" className="text-sm font-medium text-danger-red">
            {errorMessage(billingQuery.error)}
          </p>
        </Card>
      ) : billing !== undefined && statusMeta !== null ? (
        <>
          {(billing.status === 'past_due' || billing.status === 'canceled') && (
            <div
              role="alert"
              className={`rounded-card border px-4 py-3 text-sm font-medium ${
                billing.status === 'past_due'
                  ? 'border-danger-red/40 bg-danger-red-soft text-danger-red'
                  : 'border-warn-amber/40 bg-warn-amber-soft text-warn-amber'
              }`}
            >
              {billing.status === 'past_due'
                ? 'Payment past due — please update your payment method in the Stripe Billing Portal to keep your workspace uninterrupted.'
                : 'Subscription canceled — start a new Stripe Checkout session below to reactivate billing for your properties.'}
            </div>
          )}

          <Card role="region" aria-label="Subscription Summary">
            <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
              <div>
                <p className={sectionHeadClass}>Subscription Summary</p>
                <div className="mt-1.5 flex flex-wrap items-center gap-2.5">
                  <h2 className="text-lg font-semibold text-ink">{billing.price_display}</h2>
                  <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                  {billing.currency && billing.currency.toUpperCase() !== 'USD' && (
                    <Badge tone="neutral">{billing.currency.toUpperCase()}</Badge>
                  )}
                </div>
                {billing.cancel_at_period_end && (
                  <p className="mt-1 text-xs font-medium text-warn-amber">
                    Scheduled to cancel at the end of the current billing period.
                  </p>
                )}
              </div>
              {billing.plan_code && (
                <span className="rounded-control border border-line bg-surface-sunken px-2.5 py-1 font-mono text-xs text-ink-muted">
                  {billing.plan_code}
                </span>
              )}
            </div>

            <div className="mt-4 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="rounded-control border border-line bg-surface p-3">
                <p className="text-xs font-medium text-ink-muted">Plan rate</p>
                <p className="mt-1 text-base font-semibold text-ink">{billing.price_display}</p>
              </div>

              <div className="rounded-control border border-line bg-surface p-3">
                <p className="text-xs font-medium text-ink-muted">
                  Active properties / billed seats
                </p>
                <p className="mt-1 text-base font-semibold tabular-nums text-ink">
                  {billing.property_count} active / {billing.property_seats} billed
                </p>
              </div>

              <div className="rounded-control border border-line bg-surface p-3">
                <p className="text-xs font-medium text-ink-muted">Trial ends</p>
                <p className="mt-1 text-base font-semibold tabular-nums text-ink">
                  {formatDate(billing.trial_ends_at)}
                </p>
              </div>

              <div className="rounded-control border border-line bg-surface p-3">
                <p className="text-xs font-medium text-ink-muted">Next renewal</p>
                <p className="mt-1 text-base font-semibold tabular-nums text-ink">
                  {formatDate(billing.current_period_end)}
                </p>
              </div>
            </div>

            <div
              role="note"
              className="mt-4 rounded-control border border-line bg-surface-sunken px-3.5 py-3 text-xs leading-relaxed text-ink-muted"
            >
              Payment methods and invoices are hosted by Stripe — Open Hospitality never stores card
              numbers. Promo codes (including pilot/founder codes) can be applied directly in Stripe
              Checkout.
            </div>

            <div className="mt-5 border-t border-line pt-4">
              {!billing.configured ? (
                <p className="text-sm text-ink-muted">
                  Billing is not enabled on this deployment.
                </p>
              ) : !isOrgAdmin ? (
                <p className="text-sm text-ink-muted">
                  Read-only view — only organization administrators (
                  <code className="font-mono">org_admin</code>) can update payment methods, start
                  checkout, or manage Stripe invoices.
                </p>
              ) : (
                <div className="flex flex-wrap items-center gap-3">
                  {canStartCheckout && (
                    <button
                      type="button"
                      disabled={checkoutMutation.isPending || portalMutation.isPending}
                      onClick={() => checkoutMutation.mutate()}
                      className="rounded-control bg-accent px-4 py-2 text-sm font-semibold text-accent-contrast transition-opacity hover:opacity-95 disabled:opacity-50"
                    >
                      {checkoutMutation.isPending
                        ? 'Opening Stripe Checkout…'
                        : `Add card & start ${billing.trial_days}-day free trial`}
                    </button>
                  )}
                  {billing.has_customer && (
                    <button
                      type="button"
                      disabled={portalMutation.isPending || checkoutMutation.isPending}
                      onClick={() => portalMutation.mutate()}
                      className="rounded-control border border-line-strong bg-surface-raised px-4 py-2 text-sm font-semibold text-ink hover:bg-surface-sunken disabled:opacity-50"
                    >
                      {portalMutation.isPending
                        ? 'Opening Stripe Portal…'
                        : 'Manage card & invoices (Stripe Portal)'}
                    </button>
                  )}
                </div>
              )}

              {checkoutMutation.isError && (
                <p role="alert" className="mt-3 text-xs font-medium text-danger-red">
                  {errorMessage(checkoutMutation.error)}
                </p>
              )}
              {portalMutation.isError && (
                <p role="alert" className="mt-3 text-xs font-medium text-danger-red">
                  {errorMessage(portalMutation.error)}
                </p>
              )}
            </div>
          </Card>
        </>
      ) : null}
    </div>
  )
}
