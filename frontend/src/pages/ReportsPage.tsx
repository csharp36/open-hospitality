// CPA monthly pack page: property + month picker (state in the URL search
// params), then the three pack sections — Sales (TOR emphasized), Taxes
// (with the room-revenue base), and A/R balances. The A/R "opening" column is
// labeled "First reported": it is the earliest balance reported IN the month,
// not the prior month's close (see ArLine in api/types.ts). "Download JSON"
// saves the exact API payload; CSV export deliberately stays a CLI concern
// (`usali cpa-pack --format csv`) — noted in the page footer.

import { useState } from 'react'
import { skipToken, useQuery } from '@tanstack/react-query'
import { getRouteApi } from '@tanstack/react-router'

import {
  downloadReconciliationPackXlsx,
  downloadReportingPacket,
  getCpaPack,
  getReconciliationPack,
  getReportingPacketJson,
} from '../api/client'
import type {
  ArReport,
  CpaPack,
  PacketSection,
  ReconciliationPackResponse,
  ReportingPacketPayload,
  SalesReport,
  TaxReport,
} from '../api/types'
import MonthPickerBar from '../components/MonthPickerBar'
import {
  amountCellClass,
  amountHeadClass,
  Badge,
  Card,
  cellClass,
  headCellClass,
  PageHeader,
  sectionHeadClass,
  tableClass,
  type BadgeTone,
} from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'
import { fmtMoney } from '../lib/format'
import { usePropertyFormat } from '../lib/usePropertyFormat'
import type { PropertyMonthSearch } from '../router'

// getRouteApi avoids the router.tsx <-> ReportsPage.tsx circular value import.
const routeApi = getRouteApi('/reports')

export default function ReportsPage() {
  const search = routeApi.useSearch()
  const navigate = routeApi.useNavigate()

  function updateSearch(patch: Partial<PropertyMonthSearch>) {
    void navigate({ search: (prev) => ({ ...prev, ...patch }), replace: true })
  }

  // Property is GLOBAL (top-bar selector); only the month is page state.
  const { property, selected } = useGlobalProperty()

  const params =
    property !== undefined && search.month !== undefined
      ? { property, month: search.month }
      : null

  const packQuery = useQuery({
    queryKey: ['cpa-pack', property, search.month],
    // skipToken disables the query until the picker state is complete.
    queryFn: params === null ? skipToken : () => getCpaPack(params.property, params.month),
  })

  return (
    <div className="space-y-4">
      <PageHeader
        title="CPA Monthly Pack"
        actions={packQuery.data !== undefined ? <DownloadJsonButton pack={packQuery.data} /> : undefined}
      />

      <Card>
        <MonthPickerBar
          selected={selected}
          month={search.month}
          onMonthChange={(month) => updateSearch({ month: month === '' ? undefined : month })}
        />
      </Card>

      {params === null ? (
        <Card className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-sm font-medium text-ink">Pick a month to view the pack.</p>
            {selected !== undefined && (
              <p className="mt-0.5 text-xs text-ink-muted">
                {selected.first_date !== null && selected.last_date !== null
                  ? `Available for ${selected.property_id}: ${selected.first_date.slice(0, 7)} to ${selected.last_date.slice(0, 7)}.`
                  : `No night-audit data uploaded yet for ${selected.property_id}.`}
              </p>
            )}
          </div>
          {selected !== undefined && selected.last_date !== null && (
            <button
              type="button"
              onClick={() => updateSearch({ month: selected.last_date!.slice(0, 7) })}
              className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-semibold text-accent-contrast transition-opacity hover:opacity-90"
            >
              Load latest ({selected.last_date.slice(0, 7)})
            </button>
          )}
        </Card>
      ) : (
        <>
          {packQuery.isPending && <p className="text-sm text-ink-muted">Loading pack…</p>}
          {packQuery.isError && (
            <p className="text-sm text-danger-red">
              Failed to load pack: {errorMessage(packQuery.error)}
            </p>
          )}
          {packQuery.data !== undefined && <PackView pack={packQuery.data} />}
        </>
      )}

      <p className="text-xs text-ink-muted">
        Need CSV? Export from the CLI: <code>usali cpa-pack --format csv --out DIR</code>. CSV
        stays a CLI concern by design — this page serves the on-screen review and the JSON
        download.
      </p>

      {property !== undefined && (
        <AccountantReconciliationPackCard
          key={`recon:${property}:${search.month ?? ''}`}
          propertyId={property}
          defaultFrom={
            search.month !== undefined
              ? `${search.month.slice(0, 4)}-01-01`
              : (selected?.first_date ?? '')
          }
          defaultTo={
            search.month !== undefined
              ? lastDayOfMonth(search.month)
              : (selected?.last_date ?? '')
          }
        />
      )}

      {property !== undefined && (
        <ReportingPacketCard
          key={`${property}:${search.month ?? ''}`}
          propertyId={property}
          defaultFrom={
            search.month !== undefined
              ? `${search.month}-01`
              : (selected?.first_date ?? '')
          }
          defaultTo={
            search.month !== undefined
              ? lastDayOfMonth(search.month)
              : (selected?.last_date ?? '')
          }
        />
      )}
    </div>
  )
}

function lastDayOfMonth(ym: string): string {
  const [yStr, mStr] = ym.split('-')
  const y = Number(yStr)
  const m = Number(mStr)
  if (!Number.isFinite(y) || !Number.isFinite(m)) return ''
  const last = new Date(Date.UTC(y, m, 0))
  return last.toISOString().slice(0, 10)
}

type ReconTabKey = 'ar_rollforward' | 'collections_by_tender' | 'bank_ledger' | 'uncleared_deposits'

const RECON_TABS: Array<{ key: ReconTabKey; label: string }> = [
  { key: 'ar_rollforward', label: 'AR Roll-Forward' },
  { key: 'collections_by_tender', label: 'Collections by Tender' },
  { key: 'bank_ledger', label: 'Bank Ledger' },
  { key: 'uncleared_deposits', label: 'Uncleared Deposits' },
]

function bankStatusTone(status: string): BadgeTone {
  if (status === 'matched') return 'ok'
  if (status === 'unmatched') return 'warn'
  return 'neutral'
}

function formatUnclearedSide(side: string): string {
  if (side === 'book_deposit_in_transit') return 'Book (Deposit in Transit)'
  if (side === 'bank_unmatched_deposit') return 'Bank (Unmatched Deposit)'
  return side
}

function formatUnclearedClassification(classification: string): string {
  if (classification === 'cash_pending_deposit') return 'Cash Pending Deposit'
  if (classification === 'card_ota_settlement_timing') return 'Card / OTA Timing'
  if (classification === 'unclassified_bank_deposit') return 'Unclassified Bank'
  return classification
}

function AccountantReconciliationPackCard({
  propertyId,
  defaultFrom,
  defaultTo,
}: {
  propertyId: string
  defaultFrom: string
  defaultTo: string
}) {
  const { fmtMoney: fmtPropMoney, fmtDate: fmtPropDate } = usePropertyFormat()
  const [fromDate, setFromDate] = useState(defaultFrom)
  const [toDate, setToDate] = useState(defaultTo)
  const [busyAction, setBusyAction] = useState<'preview' | 'xlsx' | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [preview, setPreview] = useState<ReconciliationPackResponse | null>(null)
  const [activeTab, setActiveTab] = useState<ReconTabKey>('ar_rollforward')

  const canRun = fromDate !== '' && toDate !== '' && fromDate <= toDate

  async function handlePreview() {
    if (!canRun) return
    setActionError(null)
    setBusyAction('preview')
    try {
      const data = await getReconciliationPack({
        property_id: propertyId,
        from_date: fromDate,
        to_date: toDate,
      })
      setPreview(data)
    } catch (err) {
      setActionError(errorMessage(err))
    } finally {
      setBusyAction(null)
    }
  }

  async function handleDownloadXlsx() {
    if (!canRun) return
    setActionError(null)
    setBusyAction('xlsx')
    try {
      const { blob, filename } = await downloadReconciliationPackXlsx({
        property_id: propertyId,
        from_date: fromDate,
        to_date: toDate,
      })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 0)
    } catch (err) {
      setActionError(errorMessage(err))
    } finally {
      setBusyAction(null)
    }
  }

  const arVarianceNum =
    preview !== null && preview.ar_rollforward.ar_control_variance !== null
      ? Number(preview.ar_rollforward.ar_control_variance)
      : null
  const arIsTied = arVarianceNum !== null && Math.abs(arVarianceNum) <= 0.005

  return (
    <Card role="region" aria-label="Accountant reconciliation pack">
      <div className="mb-3">
        <h2 className={sectionHeadClass}>Accountant Reconciliation Pack (1-Click CPA Export)</h2>
        <p className="mt-1 text-xs text-ink-muted">
          Customer-wise AR roll-forward tied to GL Control, collections by tender, detailed bank
          ledger, and uncleared / stale deposits for {propertyId}.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>From date</span>
          <input
            type="date"
            aria-label="Reconciliation from"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>To date</span>
          <input
            type="date"
            aria-label="Reconciliation to"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={!canRun || busyAction !== null}
            onClick={() => void handlePreview()}
            className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-40"
          >
            {busyAction === 'preview' ? 'Loading preview…' : 'Preview Reconciliation'}
          </button>
          <button
            type="button"
            disabled={!canRun || busyAction !== null}
            onClick={() => void handleDownloadXlsx()}
            className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
          >
            {busyAction === 'xlsx'
              ? 'Downloading Excel…'
              : 'Download Reconciliation Excel (.xlsx)'}
          </button>
        </div>
      </div>

      {actionError !== null && (
        <p role="alert" className="mt-2 text-xs text-danger-red">
          {actionError}
        </p>
      )}

      {preview !== null && (
        <div className="mt-5 space-y-4">
          {/* 4-KPI Tie-Out Strip */}
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-control border border-line bg-surface p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-ink-muted">
                  AR Sub-Ledger vs. GL Control
                </span>
                {preview.ar_rollforward.ar_control_variance === null ? (
                  <Badge tone="neutral">No GL</Badge>
                ) : arIsTied ? (
                  <Badge tone="ok">Tied</Badge>
                ) : (
                  <Badge tone={Math.abs(arVarianceNum!) >= 1000 ? 'danger' : 'warn'}>
                    Variance {fmtPropMoney(preview.ar_rollforward.ar_control_variance)}
                  </Badge>
                )}
              </div>
              <div className="mt-1.5 font-mono text-base font-semibold tabular-nums text-ink">
                {fmtPropMoney(preview.ar_rollforward.totals.closing_balance)}
              </div>
              <div className="mt-1 text-xs text-ink-muted">
                GL {preview.ar_rollforward.gl_ar_account_code ?? '1200'}:{' '}
                <span className="tabular-nums text-ink">
                  {preview.ar_rollforward.gl_ar_closing_balance !== null
                    ? fmtPropMoney(preview.ar_rollforward.gl_ar_closing_balance)
                    : '—'}
                </span>
              </div>
            </div>

            <div className="rounded-control border border-line bg-surface p-3">
              <div className="text-xs font-medium text-ink-muted">Collections by Tender</div>
              <div className="mt-1.5 font-mono text-base font-semibold tabular-nums text-ink">
                {fmtPropMoney(preview.collections_by_tender.total_collections)}
              </div>
              <div className="mt-1 text-xs text-ink-muted">
                Cash/Card:{' '}
                <span className="tabular-nums text-ink">
                  {fmtPropMoney(preview.collections_by_tender.cash_and_card_total)}
                </span>{' '}
                · Direct Bill:{' '}
                <span className="tabular-nums text-ink">
                  {fmtPropMoney(preview.collections_by_tender.direct_bill_total)}
                </span>
              </div>
            </div>

            <div className="rounded-control border border-line bg-surface p-3">
              <div className="text-xs font-medium text-ink-muted">Bank Ledger Net</div>
              <div className="mt-1.5 font-mono text-base font-semibold tabular-nums text-ink">
                {fmtPropMoney(preview.bank_ledger.net_change)}
              </div>
              <div className="mt-1 text-xs text-ink-muted">
                Deposits:{' '}
                <span className="tabular-nums text-ink">
                  {fmtPropMoney(preview.bank_ledger.total_deposits)}
                </span>{' '}
                · Withdrawals:{' '}
                <span className="tabular-nums text-ink">
                  {fmtPropMoney(preview.bank_ledger.total_withdrawals)}
                </span>
              </div>
            </div>

            <div className="rounded-control border border-line bg-surface p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-ink-muted">
                  Uncleared &amp; Stale Deposits
                </span>
                {preview.uncleared_deposits.stale_count > 0 ? (
                  <Badge tone="danger">
                    {preview.uncleared_deposits.stale_count} stale &gt;
                    {preview.stale_days_threshold}d
                  </Badge>
                ) : (
                  <Badge tone="ok">0 stale</Badge>
                )}
              </div>
              <div className="mt-1.5 font-mono text-base font-semibold tabular-nums text-ink">
                {fmtPropMoney(
                  preview.uncleared_deposits.stale_count > 0
                    ? preview.uncleared_deposits.stale_total
                    : preview.uncleared_deposits.total_uncleared_book,
                )}
              </div>
              <div className="mt-1 text-xs text-ink-muted">
                Cash pending:{' '}
                <span className="tabular-nums text-ink">
                  {fmtPropMoney(preview.uncleared_deposits.cash_pending_total)}
                </span>{' '}
                · Card/OTA timing:{' '}
                <span className="tabular-nums text-ink">
                  {fmtPropMoney(preview.uncleared_deposits.card_ota_timing_total)}
                </span>
              </div>
            </div>
          </div>

          {/* 4 Schedule Tabs */}
          <div
            className="flex flex-wrap items-center gap-1.5 border-b border-line pb-2"
            role="tablist"
            aria-label="Reconciliation schedules"
          >
            {RECON_TABS.map((t) => (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={activeTab === t.key}
                onClick={() => setActiveTab(t.key)}
                className={`rounded-control px-3 py-1.5 text-xs font-medium ${
                  activeTab === t.key
                    ? 'bg-accent text-accent-contrast'
                    : 'text-ink-muted hover:bg-surface-sunken hover:text-ink'
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          {/* Tab 1: AR Roll-Forward */}
          {activeTab === 'ar_rollforward' && (
            <div className="space-y-3">
              {preview.ar_rollforward.customers.length === 0 ? (
                <p className="text-sm text-ink-muted">
                  No city-ledger AR customers found for this period.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className={tableClass}>
                    <thead>
                      <tr className="border-b border-line">
                        <th className={headCellClass}>Customer</th>
                        <th className={headCellClass}>Code</th>
                        <th className={amountHeadClass}>Opening</th>
                        <th className={amountHeadClass}>Charges</th>
                        <th className={amountHeadClass}>Collections</th>
                        <th className={amountHeadClass}>Adjustments</th>
                        <th className={amountHeadClass}>Closing</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.ar_rollforward.customers.map((c) => (
                        <tr key={c.ar_account_id} className="border-b border-line">
                          <td className={cellClass}>{c.account_name}</td>
                          <td className={`${cellClass} font-mono text-xs text-ink-muted`}>
                            {c.account_code ?? '—'}
                          </td>
                          <td className={amountCellClass}>{fmtPropMoney(c.opening_balance)}</td>
                          <td className={amountCellClass}>{fmtPropMoney(c.charges)}</td>
                          <td className={amountCellClass}>{fmtPropMoney(c.collections)}</td>
                          <td className={amountCellClass}>{fmtPropMoney(c.adjustments)}</td>
                          <td className={`${amountCellClass} font-semibold`}>
                            {fmtPropMoney(c.closing_balance)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr className="border-t border-line-strong font-semibold">
                        <td colSpan={2} className={cellClass}>
                          Sub-Ledger Total
                        </td>
                        <td className={amountCellClass}>
                          {fmtPropMoney(preview.ar_rollforward.totals.opening_balance)}
                        </td>
                        <td className={amountCellClass}>
                          {fmtPropMoney(preview.ar_rollforward.totals.charges)}
                        </td>
                        <td className={amountCellClass}>
                          {fmtPropMoney(preview.ar_rollforward.totals.collections)}
                        </td>
                        <td className={amountCellClass}>
                          {fmtPropMoney(preview.ar_rollforward.totals.adjustments)}
                        </td>
                        <td className={amountCellClass}>
                          {fmtPropMoney(preview.ar_rollforward.totals.closing_balance)}
                        </td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-4 rounded-control border border-line bg-surface px-3 py-2 text-xs text-ink-muted">
                <span>
                  GL Control ({preview.ar_rollforward.gl_ar_account_code ?? '1200'}):{' '}
                  <strong className="tabular-nums text-ink">
                    {preview.ar_rollforward.gl_ar_closing_balance !== null
                      ? fmtPropMoney(preview.ar_rollforward.gl_ar_closing_balance)
                      : 'N/A'}
                  </strong>
                </span>
                <span>
                  Control Variance:{' '}
                  <strong className="tabular-nums text-ink">
                    {preview.ar_rollforward.ar_control_variance !== null
                      ? fmtPropMoney(preview.ar_rollforward.ar_control_variance)
                      : 'N/A'}
                  </strong>
                </span>
                {preview.ar_rollforward.pms_ar_ledger_balance !== null && (
                  <span>
                    PMS AR Ledger Balance:{' '}
                    <strong className="tabular-nums text-ink">
                      {fmtPropMoney(preview.ar_rollforward.pms_ar_ledger_balance)}
                    </strong>
                  </span>
                )}
              </div>
            </div>
          )}

          {/* Tab 2: Collections by Tender */}
          {activeTab === 'collections_by_tender' && (
            <div className="space-y-3">
              {preview.collections_by_tender.rows.length === 0 ? (
                <p className="text-sm text-ink-muted">
                  No settlement collections recorded in this date range.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className={tableClass}>
                    <thead>
                      <tr className="border-b border-line">
                        <th className={headCellClass}>Tender</th>
                        <th className={headCellClass}>Category</th>
                        <th className={headCellClass}>GL Account</th>
                        {preview.months.map((m) => (
                          <th key={m} className={amountHeadClass}>
                            {m}
                          </th>
                        ))}
                        <th className={amountHeadClass}>Period Total</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.collections_by_tender.rows.map((r) => (
                        <tr
                          key={`${r.tender}|${r.sub_category}|${r.gl_account_code ?? ''}`}
                          className="border-b border-line"
                        >
                          <td className={cellClass}>{r.tender}</td>
                          <td className={`${cellClass} text-ink-muted`}>{r.sub_category}</td>
                          <td className={`${cellClass} font-mono text-xs text-ink-muted`}>
                            {r.gl_account_code ?? '—'}
                          </td>
                          {preview.months.map((m) => (
                            <td key={m} className={amountCellClass}>
                              {fmtPropMoney(r.monthly[m] ?? '0.00')}
                            </td>
                          ))}
                          <td className={`${amountCellClass} font-semibold`}>
                            {fmtPropMoney(r.total)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                    <tfoot>
                      <tr className="border-t border-line-strong font-semibold">
                        <td colSpan={3 + preview.months.length} className={cellClass}>
                          Total Collections
                        </td>
                        <td className={amountCellClass}>
                          {fmtPropMoney(preview.collections_by_tender.total_collections)}
                        </td>
                      </tr>
                    </tfoot>
                  </table>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-4 rounded-control border border-line bg-surface px-3 py-2 text-xs text-ink-muted">
                <span>
                  Cash &amp; Card:{' '}
                  <strong className="tabular-nums text-ink">
                    {fmtPropMoney(preview.collections_by_tender.cash_and_card_total)}
                  </strong>
                </span>
                <span>
                  Direct Bill:{' '}
                  <strong className="tabular-nums text-ink">
                    {fmtPropMoney(preview.collections_by_tender.direct_bill_total)}
                  </strong>
                </span>
                <span>
                  Matched Bank Inflows:{' '}
                  <strong className="tabular-nums text-ink">
                    {fmtPropMoney(preview.collections_by_tender.matched_bank_inflows)}
                  </strong>
                </span>
              </div>
            </div>
          )}

          {/* Tab 3: Bank Ledger */}
          {activeTab === 'bank_ledger' && (
            <div className="space-y-4">
              {preview.bank_ledger.accounts.length === 0 ? (
                <p className="text-sm text-ink-muted">
                  No bank accounts linked to {propertyId}.
                </p>
              ) : (
                preview.bank_ledger.accounts.map((acct) => (
                  <div
                    key={acct.bank_account_id}
                    className="rounded-control border border-line bg-surface p-3"
                  >
                    <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <span className="text-sm font-semibold text-ink">
                          {acct.name}
                          {acct.mask ? ` (••••${acct.mask})` : ''}
                        </span>
                        <span className="ml-2 font-mono text-xs text-ink-muted">
                          GL {acct.gl_account_code ?? '—'} · {acct.currency}
                        </span>
                      </div>
                      <div className="flex flex-wrap items-center gap-3 text-xs text-ink-muted">
                        <span>
                          Opening:{' '}
                          <strong className="tabular-nums text-ink">
                            {fmtPropMoney(acct.opening_balance)}
                          </strong>
                        </span>
                        <span>
                          Closing:{' '}
                          <strong className="tabular-nums text-ink">
                            {fmtPropMoney(acct.closing_balance)}
                          </strong>
                        </span>
                        <span>
                          Matched: {acct.matched_count} · Unmatched: {acct.unmatched_count}
                        </span>
                      </div>
                    </div>

                    {acct.transactions.length === 0 ? (
                      <p className="text-xs text-ink-muted">
                        No bank transactions in this date range.
                      </p>
                    ) : (
                      <div className="overflow-x-auto">
                        <table className={tableClass}>
                          <thead>
                            <tr className="border-b border-line">
                              <th className={headCellClass}>Date</th>
                              <th className={headCellClass}>Description</th>
                              <th className={amountHeadClass}>Deposit</th>
                              <th className={amountHeadClass}>Withdrawal</th>
                              <th className={amountHeadClass}>Running Bal</th>
                              <th className={headCellClass}>Status</th>
                              <th className={headCellClass}>Match Ref</th>
                            </tr>
                          </thead>
                          <tbody>
                            {acct.transactions.map((txn) => (
                              <tr key={txn.bank_txn_id} className="border-b border-line last:border-0">
                                <td className={`${cellClass} whitespace-nowrap text-xs text-ink-muted`}>
                                  {fmtPropDate(txn.posted_date)}
                                </td>
                                <td className={cellClass}>
                                  <div className="text-ink">{txn.name}</div>
                                  {txn.merchant_name && txn.merchant_name !== txn.name && (
                                    <div className="text-xs text-ink-muted">
                                      {txn.merchant_name}
                                    </div>
                                  )}
                                </td>
                                <td className={amountCellClass}>{fmtPropMoney(txn.deposit)}</td>
                                <td className={amountCellClass}>{fmtPropMoney(txn.withdrawal)}</td>
                                <td className={`${amountCellClass} font-medium`}>
                                  {fmtPropMoney(txn.running_balance)}
                                </td>
                                <td className={cellClass}>
                                  <div className="flex items-center gap-1">
                                    <Badge tone={bankStatusTone(txn.status)}>{txn.status}</Badge>
                                    {txn.pending && <Badge tone="neutral">pending</Badge>}
                                  </div>
                                </td>
                                <td className={`${cellClass} font-mono text-xs text-ink-muted`}>
                                  {txn.target_ref ?? '—'}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                ))
              )}
            </div>
          )}

          {/* Tab 4: Uncleared Deposits */}
          {activeTab === 'uncleared_deposits' && (
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                {(
                  [
                    ['0–5 days', preview.uncleared_deposits.aging_buckets['0_5_days']],
                    ['6–15 days', preview.uncleared_deposits.aging_buckets['6_15_days']],
                    ['16–30 days', preview.uncleared_deposits.aging_buckets['16_30_days']],
                    ['31+ days', preview.uncleared_deposits.aging_buckets['31_plus_days']],
                  ] as const
                ).map(([label, val]) => (
                  <div
                    key={label}
                    className="rounded-control border border-line bg-surface px-3 py-2"
                  >
                    <div className="text-xs text-ink-muted">{label}</div>
                    <div className="mt-0.5 font-mono text-sm font-semibold tabular-nums text-ink">
                      {fmtPropMoney(val)}
                    </div>
                  </div>
                ))}
              </div>

              {preview.uncleared_deposits.items.length === 0 ? (
                <p className="text-sm text-ink-muted">
                  All book deposits and bank inflows are cleared as of{' '}
                  {fmtPropDate(preview.to_date)}.
                </p>
              ) : (
                <div className="overflow-x-auto">
                  <table className={tableClass}>
                    <thead>
                      <tr className="border-b border-line">
                        <th className={headCellClass}>Side</th>
                        <th className={headCellClass}>Date</th>
                        <th className={amountHeadClass}>Days Open</th>
                        <th className={headCellClass}>Classification</th>
                        <th className={headCellClass}>Account / Ref</th>
                        <th className={headCellClass}>Memo</th>
                        <th className={amountHeadClass}>Amount</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.uncleared_deposits.items.map((item, idx) => (
                        <tr
                          key={`${item.side}|${item.date}|${item.reference ?? idx}`}
                          className="border-b border-line last:border-0"
                        >
                          <td className={cellClass}>
                            <div className="flex flex-wrap items-center gap-1">
                              <span>{formatUnclearedSide(item.side)}</span>
                              {item.is_stale && <Badge tone="danger">Stale</Badge>}
                              {item.pending && <Badge tone="neutral">Pending</Badge>}
                            </div>
                          </td>
                          <td className={`${cellClass} whitespace-nowrap text-xs text-ink-muted`}>
                            {fmtPropDate(item.date)}
                          </td>
                          <td className={amountCellClass}>{item.days_outstanding}</td>
                          <td className={cellClass}>
                            {formatUnclearedClassification(item.classification)}
                          </td>
                          <td className={`${cellClass} font-mono text-xs text-ink-muted`}>
                            {item.account_code ?? item.reference ?? '—'}
                          </td>
                          <td className={`${cellClass} text-xs text-ink-muted`}>
                            {item.memo ?? item.reference ?? '—'}
                          </td>
                          <td className={`${amountCellClass} font-semibold`}>
                            {fmtPropMoney(item.amount)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-4 rounded-control border border-line bg-surface px-3 py-2 text-xs text-ink-muted">
                <span>
                  Uncleared Book (DIT):{' '}
                  <strong className="tabular-nums text-ink">
                    {fmtPropMoney(preview.uncleared_deposits.total_uncleared_book)}
                  </strong>
                </span>
                <span>
                  Uncleared Bank:{' '}
                  <strong className="tabular-nums text-ink">
                    {fmtPropMoney(preview.uncleared_deposits.total_uncleared_bank)}
                  </strong>
                </span>
                <span>
                  Unclassified Bank:{' '}
                  <strong className="tabular-nums text-ink">
                    {fmtPropMoney(preview.uncleared_deposits.unclassified_bank_total)}
                  </strong>
                </span>
              </div>
            </div>
          )}
        </div>
      )}
    </Card>
  )
}

const ALL_PACKET_SECTIONS: Array<{ key: PacketSection; label: string }> = [
  { key: 'executive_summary', label: 'Executive Summary' },
  { key: 'operating_statement', label: 'Operating Statement' },
  { key: 'statistics', label: 'Operating Statistics' },
  { key: 'variance', label: 'Budget Variance' },
  { key: 'ar_ap', label: 'AR & AP Aging' },
  { key: 'open_items', label: 'Open Items' },
]

function ReportingPacketCard({
  propertyId,
  defaultFrom,
  defaultTo,
}: {
  propertyId: string
  defaultFrom: string
  defaultTo: string
}) {
  const [fromDate, setFromDate] = useState(defaultFrom)
  const [toDate, setToDate] = useState(defaultTo)
  const [selectedSections, setSelectedSections] = useState<PacketSection[]>(
    ALL_PACKET_SECTIONS.map((s) => s.key),
  )
  const [busyFormat, setBusyFormat] = useState<string | null>(null)
  const [exportError, setExportError] = useState<string | null>(null)
  const [preview, setPreview] = useState<ReportingPacketPayload | null>(null)

  const canExport =
    fromDate !== '' && toDate !== '' && fromDate <= toDate && selectedSections.length > 0

  function toggleSection(sec: PacketSection) {
    setSelectedSections((prev) =>
      prev.includes(sec) ? prev.filter((x) => x !== sec) : [...prev, sec],
    )
  }

  async function handleExport(fmt: 'xlsx' | 'pdf' | 'docx') {
    if (!canExport) return
    setExportError(null)
    setBusyFormat(fmt)
    try {
      const blob = await downloadReportingPacket({
        property_id: propertyId,
        from_date: fromDate,
        to_date: toDate,
        format: fmt,
        sections: selectedSections,
      })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `reporting-packet-${propertyId}-${fromDate}-${toDate}.${fmt}`
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 0)
    } catch (err) {
      setExportError(errorMessage(err))
    } finally {
      setBusyFormat(null)
    }
  }

  async function handlePreview() {
    if (!canExport) return
    setExportError(null)
    setBusyFormat('json')
    try {
      const data = await getReportingPacketJson({
        property_id: propertyId,
        from_date: fromDate,
        to_date: toDate,
        sections: selectedSections,
      })
      setPreview(data)
    } catch (err) {
      setExportError(errorMessage(err))
    } finally {
      setBusyFormat(null)
    }
  }

  return (
    <Card role="region" aria-label="Reporting packet export">
      <div className="mb-3">
        <h2 className={sectionHeadClass}>Reporting packet export (Word, PDF, Excel)</h2>
        <p className="mt-1 text-xs text-ink-muted">
          Export a lender- and CPA-ready packet for {propertyId}. Figures come directly from the
          platform&apos;s live engines and match on-screen reports verbatim.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>From date</span>
          <input
            type="date"
            aria-label="Packet from date"
            value={fromDate}
            onChange={(e) => setFromDate(e.target.value)}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>
        <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
          <span>To date</span>
          <input
            type="date"
            aria-label="Packet to date"
            value={toDate}
            onChange={(e) => setToDate(e.target.value)}
            className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
          />
        </label>
      </div>

      <fieldset className="mt-3">
        <legend className="mb-1.5 text-xs font-medium text-ink-muted">Included sections</legend>
        <div className="flex flex-wrap gap-3">
          {ALL_PACKET_SECTIONS.map((s) => (
            <label key={s.key} className="flex items-center gap-1.5 text-xs text-ink">
              <input
                type="checkbox"
                checked={selectedSections.includes(s.key)}
                onChange={() => toggleSection(s.key)}
              />
              {s.label}
            </label>
          ))}
        </div>
      </fieldset>

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handleExport('xlsx')}
          className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {busyFormat === 'xlsx' ? 'Exporting Excel…' : 'Export Excel (.xlsx)'}
        </button>
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handleExport('pdf')}
          className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {busyFormat === 'pdf' ? 'Exporting PDF…' : 'Export PDF (.pdf)'}
        </button>
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handleExport('docx')}
          className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
        >
          {busyFormat === 'docx' ? 'Exporting Word…' : 'Export Word (.docx)'}
        </button>
        <button
          type="button"
          disabled={!canExport || busyFormat !== null}
          onClick={() => void handlePreview()}
          className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-40"
        >
          {busyFormat === 'json' ? 'Loading…' : 'Preview summary'}
        </button>
      </div>

      {exportError !== null && (
        <p className="mt-2 text-xs text-danger-red">{exportError}</p>
      )}

      {preview !== null && preview.executive_summary !== undefined && (
        <div className="mt-4 rounded-control border border-line bg-surface p-3 text-xs text-ink">
          <div className="mb-1.5 font-semibold uppercase tracking-wide text-ink-muted">
            Executive summary preview ({preview.from_date} → {preview.to_date})
          </div>
          <ul className="list-disc space-y-1 pl-4">
            {preview.executive_summary.map((line, idx) => (
              <li key={idx}>{line}</li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  )
}

function DownloadJsonButton({ pack }: { pack: CpaPack }) {
  function download() {
    const blob = new Blob([JSON.stringify(pack, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `cpa-pack-${pack.property_id}-${pack.month}.json`
    // In the DOM for the click (some browsers ignore detached-anchor clicks);
    // revocation deferred so the download can start before the URL dies.
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }

  return (
    // Primary action. text-accent-contrast, NOT text-white: the dark-mode
    // accent is indigo-400, where white text fails AA — the contrast token is
    // white in light mode and flips to near-black in dark mode.
    <button
      type="button"
      onClick={download}
      className="rounded-control bg-accent px-3 py-1.5 text-sm font-medium text-accent-contrast hover:opacity-90"
    >
      Download JSON
    </button>
  )
}

// --- Presentational sections ---------------------------------------------------

function PackView({ pack }: { pack: CpaPack }) {
  return (
    <div className="max-w-4xl space-y-4">
      <p className="text-sm text-ink-muted">
        Property: {pack.property_id} · PMS source: {pack.pms_source} · Month: {pack.month}
      </p>
      <SalesSection sales={pack.sales} />
      <TaxSection taxes={pack.taxes} />
      <ArSection ar={pack.ar} />
    </div>
  )
}

function SalesSection({ sales }: { sales: SalesReport }) {
  // Card spreads rest props onto its div, so role="region" + aria-label keep
  // the landmark the tests locate via getByRole('region', { name: 'Sales' }).
  return (
    <Card role="region" aria-label="Sales">
      <h2 className={sectionHeadClass}>SALES</h2>
      {sales.lines.length === 0 ? (
        <p className="mt-2 text-sm text-ink-muted">No sales lines this month.</p>
      ) : (
        <table className={`mt-2 ${tableClass}`}>
          <thead>
            <tr className="border-b border-line">
              <th className={headCellClass}>Sub-category</th>
              <th className={headCellClass}>Line item</th>
              <th className={amountHeadClass}>MTD amount</th>
              <th className={amountHeadClass}>Days</th>
            </tr>
          </thead>
          <tbody>
            {sales.lines.map((line) => (
              <tr
                key={`${line.major}|${line.sub_category}|${line.line_item}`}
                className="border-b border-line last:border-0"
              >
                <td className={cellClass}>{line.sub_category}</td>
                <td className={cellClass}>{line.line_item}</td>
                <td className={amountCellClass}>{fmtMoney(line.mtd_amount)}</td>
                <td className={amountCellClass}>{line.day_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {/* Same emphasized TOR bar as Statement — bg-ink/text-surface-raised
          inverts naturally in dark mode via the token remap. */}
      <div className="mt-3 flex items-center justify-between rounded-control bg-ink px-3 py-2 text-base font-bold text-surface-raised">
        <span>TOTAL OPERATING REVENUE</span>
        <span className="tabular-nums">{fmtMoney(sales.total_operating_revenue)}</span>
      </div>
    </Card>
  )
}

function TaxSection({ taxes }: { taxes: TaxReport }) {
  return (
    <Card role="region" aria-label="Taxes">
      <h2 className={sectionHeadClass}>TAXES COLLECTED (PASS-THROUGH)</h2>
      {taxes.lines.length === 0 ? (
        <p className="mt-2 text-sm text-ink-muted">No tax lines this month.</p>
      ) : (
        <table className={`mt-2 ${tableClass}`}>
          <thead>
            <tr className="border-b border-line">
              <th className={headCellClass}>Line item</th>
              <th className={headCellClass}>GL account</th>
              <th className={amountHeadClass}>MTD amount</th>
            </tr>
          </thead>
          <tbody>
            {taxes.lines.map((line) => (
              <tr key={line.line_item} className="border-b border-line last:border-0">
                <td className={cellClass}>{line.line_item}</td>
                <td className={`${cellClass} tabular-nums`}>{line.gl_account_code ?? '—'}</td>
                <td className={amountCellClass}>{fmtMoney(line.mtd_amount)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="border-t border-line-strong font-semibold">
              <td colSpan={2} className={cellClass}>
                Total taxes collected
              </td>
              <td className={amountCellClass}>{fmtMoney(taxes.taxes_total)}</td>
            </tr>
          </tfoot>
        </table>
      )}
      <p className="mt-2 text-sm text-ink-muted">
        Room revenue base:{' '}
        <span className="tabular-nums text-ink">{fmtMoney(taxes.room_revenue_base)}</span>
      </p>
    </Card>
  )
}

function ArSection({ ar }: { ar: ArReport }) {
  return (
    <Card role="region" aria-label="Accounts receivable">
      <h2 className={sectionHeadClass}>A/R LEDGER BALANCES</h2>
      {ar.balances.length === 0 ? (
        <p className="mt-2 text-sm text-ink-muted">No A/R balances this month.</p>
      ) : (
        <table className={`mt-2 ${tableClass}`}>
          <thead>
            <tr className="border-b border-line">
              <th className={headCellClass}>Ledger</th>
              <th className={headCellClass}>Name</th>
              <th className={amountHeadClass}>First reported balance *</th>
              <th className={amountHeadClass}>Closing balance</th>
              <th className={amountHeadClass}>Movement</th>
            </tr>
          </thead>
          <tbody>
            {ar.balances.map((line) => (
              <tr key={line.ledger_code} className="border-b border-line last:border-0">
                <td className={`${cellClass} tabular-nums`}>{line.ledger_code}</td>
                <td className={cellClass}>{line.ledger_name}</td>
                <td className={amountCellClass}>{fmtMoney(line.opening_balance)}</td>
                <td className={amountCellClass}>{fmtMoney(line.closing_balance)}</td>
                <td className={amountCellClass}>{fmtMoney(line.movement)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <p className="mt-2 text-xs text-ink-muted">
        * “First reported” is the earliest balance reported within the month — after an ingestion
        gap it is NOT the prior month's close.
      </p>
    </Card>
  )
}
