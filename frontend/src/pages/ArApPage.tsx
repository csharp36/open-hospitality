import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  applyArReceipt,
  approveApBill,
  createApBill,
  createApVendor,
  createArAccount,
  createArInvoice,
  getApAging,
  getApBills,
  getApVendors,
  getArAccounts,
  getArAging,
  getArInvoices,
  getMe,
  recordApPayment,
  syncArFromPms,
  voidApBill,
} from '../api/client'
import type { AgingBuckets, ApBill, ArInvoice } from '../api/types'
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
import { fmtMoney } from '../lib/format'
import { useGlobalProperty } from '../lib/propertyContext'
import { hasRole } from '../lib/roles'

type TabKey = 'ar' | 'ap'

function statusTone(status: string): BadgeTone {
  if (status === 'paid') return 'ok'
  if (status === 'approved' || status === 'open') return 'info'
  if (status === 'partial' || status === 'draft') return 'warn'
  return 'neutral'
}

function todayIso(): string {
  return new Date().toISOString().slice(0, 10)
}

export default function ArApPage() {
  const { property } = useGlobalProperty()
  const me = useQuery({ queryKey: ['me'], queryFn: getMe })
  const canWrite = hasRole(me.data, 'org_admin', 'accountant', 'property_gm')

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Receivables & Payables"
        subtitle="City-ledger AR aging and receipts, plus USALI-coded AP vendor bills with approval and double-entry GL posting."
      />
      {property === undefined ? (
        <Card>
          <p className="text-sm text-ink-muted">No property selected yet.</p>
        </Card>
      ) : (
        <ArApWorkspace key={property} propertyId={property} canWrite={canWrite} />
      )}
    </div>
  )
}

function ArApWorkspace({ propertyId, canWrite }: { propertyId: string; canWrite: boolean }) {
  const [tab, setTab] = useState<TabKey>('ar')

  return (
    <div className="flex flex-col gap-5">
      <div className="flex items-center gap-2 border-b border-line pb-2" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'ar'}
          onClick={() => setTab('ar')}
          className={`rounded-control px-3.5 py-1.5 text-sm font-medium ${
            tab === 'ar'
              ? 'bg-accent text-accent-contrast'
              : 'text-ink-muted hover:bg-surface-sunken hover:text-ink'
          }`}
        >
          Receivables (City Ledger)
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'ap'}
          onClick={() => setTab('ap')}
          className={`rounded-control px-3.5 py-1.5 text-sm font-medium ${
            tab === 'ap'
              ? 'bg-accent text-accent-contrast'
              : 'text-ink-muted hover:bg-surface-sunken hover:text-ink'
          }`}
        >
          Payables (Vendors &amp; Bills)
        </button>
      </div>

      {tab === 'ar' ? (
        <ReceivablesPanel propertyId={propertyId} canWrite={canWrite} />
      ) : (
        <PayablesPanel propertyId={propertyId} canWrite={canWrite} />
      )}
    </div>
  )
}

function AgingSummaryStrip({ title, buckets }: { title: string; buckets: AgingBuckets }) {
  const items: Array<[string, string]> = [
    ['Current', buckets.current],
    ['1–30 days', buckets['1_30']],
    ['31–60 days', buckets['31_60']],
    ['61–90 days', buckets['61_90']],
    ['90+ days', buckets['90_plus']],
    ['Total open', buckets.total],
  ]
  return (
    <Card role="region" aria-label={title}>
      <h2 className={`${sectionHeadClass} mb-3`}>{title}</h2>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {items.map(([label, amount]) => (
          <div key={label} className="rounded-control border border-line bg-surface p-3">
            <div className="text-xs text-ink-muted">{label}</div>
            <div className="mt-1 font-mono text-base font-semibold text-ink">
              {fmtMoney(amount)}
            </div>
          </div>
        ))}
      </div>
    </Card>
  )
}

// =============================================================================
// RECEIVABLES (CITY LEDGER)
// =============================================================================

function ReceivablesPanel({ propertyId, canWrite }: { propertyId: string; canWrite: boolean }) {
  const qc = useQueryClient()
  const [accountName, setAccountName] = useState('')
  const [invAccountId, setInvAccountId] = useState('')
  const [invNumber, setInvNumber] = useState('')
  const [invDate, setInvDate] = useState(todayIso)
  const [invAmount, setInvAmount] = useState('')
  const [receiptTarget, setReceiptTarget] = useState<ArInvoice | null>(null)
  const [receiptAmount, setReceiptAmount] = useState('')
  const [receiptRef, setReceiptRef] = useState('')

  const accountsQuery = useQuery({
    queryKey: ['ar-accounts', propertyId],
    queryFn: () => getArAccounts(propertyId),
  })
  const invoicesQuery = useQuery({
    queryKey: ['ar-invoices', propertyId],
    queryFn: () => getArInvoices(propertyId),
  })
  const agingQuery = useQuery({
    queryKey: ['ar-aging', propertyId],
    queryFn: () => getArAging(propertyId),
  })

  const refreshAr = () => {
    void qc.invalidateQueries({ queryKey: ['ar-accounts', propertyId] })
    void qc.invalidateQueries({ queryKey: ['ar-invoices', propertyId] })
    void qc.invalidateQueries({ queryKey: ['ar-aging', propertyId] })
  }

  const syncMut = useMutation({
    mutationFn: () => syncArFromPms(propertyId),
    onSuccess: refreshAr,
  })

  const createAcctMut = useMutation({
    mutationFn: () => createArAccount({ property_id: propertyId, account_name: accountName }),
    onSuccess: () => {
      setAccountName('')
      refreshAr()
    },
  })

  const createInvMut = useMutation({
    mutationFn: () =>
      createArInvoice({
        property_id: propertyId,
        ar_account_id: Number(invAccountId),
        invoice_number: invNumber,
        invoice_date: invDate,
        amount: invAmount,
      }),
    onSuccess: () => {
      setInvNumber('')
      setInvAmount('')
      refreshAr()
    },
  })

  const receiptMut = useMutation({
    mutationFn: () =>
      applyArReceipt(receiptTarget!.ar_invoice_id, {
        receipt_date: todayIso(),
        amount: receiptAmount,
        reference: receiptRef || null,
      }),
    onSuccess: () => {
      setReceiptTarget(null)
      setReceiptAmount('')
      setReceiptRef('')
      refreshAr()
    },
  })

  const accounts = accountsQuery.data?.accounts ?? []
  const invoices = invoicesQuery.data?.invoices ?? []

  return (
    <div className="flex flex-col gap-5">
      {agingQuery.data !== undefined && (
        <AgingSummaryStrip title="AR Aging Summary" buckets={agingQuery.data.totals} />
      )}

      {canWrite && (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <Card role="region" aria-label="New AR account">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className={sectionHeadClass}>City-ledger customer accounts</h2>
              <button
                type="button"
                disabled={syncMut.isPending}
                onClick={() => syncMut.mutate()}
                className="rounded-control border border-line px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-50"
              >
                {syncMut.isPending ? 'Syncing…' : 'Sync from PMS AR'}
              </button>
            </div>
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (accountName.trim() !== '') createAcctMut.mutate()
              }}
            >
              <label className="flex flex-1 flex-col gap-1 text-xs text-ink-muted">
                <span>Customer / corporate account name</span>
                <input
                  type="text"
                  aria-label="AR account name"
                  value={accountName}
                  onChange={(e) => setAccountName(e.target.value)}
                  placeholder="e.g. Expedia Collect, Acme Corp"
                  className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
                />
              </label>
              <button
                type="submit"
                disabled={createAcctMut.isPending || accountName.trim() === ''}
                className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
              >
                Add account
              </button>
            </form>
            {(createAcctMut.isError || syncMut.isError) && (
              <p className="mt-2 text-xs text-danger-red">
                {errorMessage(createAcctMut.error ?? syncMut.error)}
              </p>
            )}
          </Card>

          <Card role="region" aria-label="New AR invoice">
            <h2 className={`${sectionHeadClass} mb-3`}>New city-ledger invoice</h2>
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (invAccountId && invNumber.trim() && invAmount.trim()) createInvMut.mutate()
              }}
            >
              <label className="flex min-w-40 flex-1 flex-col gap-1 text-xs text-ink-muted">
                <span>Account</span>
                <select
                  aria-label="Invoice account"
                  value={invAccountId}
                  onChange={(e) => setInvAccountId(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 text-sm text-ink"
                >
                  <option value="">Select account…</option>
                  {accounts.map((a) => (
                    <option key={a.ar_account_id} value={String(a.ar_account_id)}>
                      {a.account_name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex w-32 flex-col gap-1 text-xs text-ink-muted">
                <span>Invoice #</span>
                <input
                  type="text"
                  aria-label="AR invoice number"
                  value={invNumber}
                  onChange={(e) => setInvNumber(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 text-sm text-ink"
                />
              </label>
              <label className="flex w-32 flex-col gap-1 text-xs text-ink-muted">
                <span>Date</span>
                <input
                  type="date"
                  aria-label="AR invoice date"
                  value={invDate}
                  onChange={(e) => setInvDate(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 text-sm text-ink"
                />
              </label>
              <label className="flex w-28 flex-col gap-1 text-xs text-ink-muted">
                <span>Amount</span>
                <input
                  type="text"
                  aria-label="AR invoice amount"
                  value={invAmount}
                  onChange={(e) => setInvAmount(e.target.value)}
                  placeholder="0.00"
                  className="rounded-control border border-line bg-surface px-2 py-1.5 font-mono text-sm text-ink"
                />
              </label>
              <button
                type="submit"
                disabled={createInvMut.isPending || !invAccountId || !invNumber.trim() || !invAmount.trim()}
                className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
              >
                Create invoice
              </button>
            </form>
            {createInvMut.isError && (
              <p className="mt-2 text-xs text-danger-red">{errorMessage(createInvMut.error)}</p>
            )}
          </Card>
        </div>
      )}

      <Card role="region" aria-label="AR invoices">
        <h2 className={`${sectionHeadClass} mb-3`}>City-ledger invoices ({invoices.length})</h2>
        {invoices.length === 0 ? (
          <p className="text-sm text-ink-muted">No AR invoices for {propertyId} yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead>
                <tr className="border-b border-line">
                  <th className={headCellClass}>Invoice</th>
                  <th className={headCellClass}>Customer</th>
                  <th className={headCellClass}>Due</th>
                  <th className={headCellClass}>Status</th>
                  <th className={amountHeadClass}>Amount</th>
                  <th className={amountHeadClass}>Balance Due</th>
                  {canWrite && <th className={headCellClass}>Action</th>}
                </tr>
              </thead>
              <tbody>
                {invoices.map((inv) => (
                  <tr key={inv.ar_invoice_id} className="border-b border-line">
                    <td className="py-2 pr-3 font-mono text-ink">{inv.invoice_number}</td>
                    <td className="py-2 pr-3 text-ink">{inv.account_name}</td>
                    <td className="py-2 pr-3 font-mono text-xs text-ink-muted">{inv.due_date}</td>
                    <td className="py-2 pr-3">
                      <Badge tone={statusTone(inv.status)}>{inv.status}</Badge>
                    </td>
                    <td className="py-2 pr-2 text-right font-mono text-ink">
                      {fmtMoney(inv.amount)}
                    </td>
                    <td className="py-2 pr-2 text-right font-mono font-semibold text-ink">
                      {fmtMoney(inv.balance_due)}
                    </td>
                    {canWrite && (
                      <td className="py-2">
                        {(inv.status === 'open' || inv.status === 'partial') && (
                          <button
                            type="button"
                            onClick={() => {
                              setReceiptTarget(inv)
                              setReceiptAmount(inv.balance_due)
                            }}
                            className="rounded-control border border-line px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-sunken"
                          >
                            Apply receipt
                          </button>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {receiptTarget !== null && (
          <form
            aria-label="Apply AR receipt form"
            className="mt-4 flex flex-wrap items-end gap-3 rounded-control border border-accent bg-surface p-3.5"
            onSubmit={(e) => {
              e.preventDefault()
              receiptMut.mutate()
            }}
          >
            <div className="w-full text-xs font-semibold text-ink">
              Apply cash receipt to {receiptTarget.invoice_number} ({receiptTarget.account_name}) —
              posts Debit Cash / Credit AR Clearing
            </div>
            <label className="flex w-32 flex-col gap-1 text-xs text-ink-muted">
              <span>Amount</span>
              <input
                type="text"
                aria-label="Receipt amount"
                value={receiptAmount}
                onChange={(e) => setReceiptAmount(e.target.value)}
                className="rounded-control border border-line bg-surface-raised px-2 py-1.5 font-mono text-sm text-ink"
              />
            </label>
            <label className="flex flex-1 flex-col gap-1 text-xs text-ink-muted">
              <span>Reference (optional)</span>
              <input
                type="text"
                aria-label="Receipt reference"
                value={receiptRef}
                onChange={(e) => setReceiptRef(e.target.value)}
                placeholder="e.g. Wire #48291"
                className="rounded-control border border-line bg-surface-raised px-2 py-1.5 text-sm text-ink"
              />
            </label>
            <button
              type="submit"
              disabled={receiptMut.isPending || receiptAmount.trim() === ''}
              className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
            >
              {receiptMut.isPending ? 'Posting…' : 'Post receipt'}
            </button>
            <button
              type="button"
              onClick={() => setReceiptTarget(null)}
              className="text-xs text-ink-muted underline"
            >
              Cancel
            </button>
            {receiptMut.isError && (
              <p className="w-full text-xs text-danger-red">{errorMessage(receiptMut.error)}</p>
            )}
          </form>
        )}
      </Card>
    </div>
  )
}

// =============================================================================
// PAYABLES (VENDORS & USALI-CODED BILLS)
// =============================================================================

function PayablesPanel({ propertyId, canWrite }: { propertyId: string; canWrite: boolean }) {
  const qc = useQueryClient()
  const [vendorName, setVendorName] = useState('')
  const [vendorDefaultAcct, setVendorDefaultAcct] = useState('6000')
  const [billVendorId, setBillVendorId] = useState('')
  const [billNumber, setBillNumber] = useState('')
  const [billDate, setBillDate] = useState(todayIso)
  const [lineAccount, setLineAccount] = useState('6000')
  const [lineDesc, setLineDesc] = useState('')
  const [lineAmount, setLineAmount] = useState('')
  const [payTarget, setPayTarget] = useState<ApBill | null>(null)
  const [payAmount, setPayAmount] = useState('')
  const [payRef, setPayRef] = useState('')

  const vendorsQuery = useQuery({
    queryKey: ['ap-vendors', propertyId],
    queryFn: () => getApVendors(propertyId),
  })
  const billsQuery = useQuery({
    queryKey: ['ap-bills', propertyId],
    queryFn: () => getApBills(propertyId),
  })
  const agingQuery = useQuery({
    queryKey: ['ap-aging', propertyId],
    queryFn: () => getApAging(propertyId),
  })

  const refreshAp = () => {
    void qc.invalidateQueries({ queryKey: ['ap-vendors', propertyId] })
    void qc.invalidateQueries({ queryKey: ['ap-bills', propertyId] })
    void qc.invalidateQueries({ queryKey: ['ap-aging', propertyId] })
  }

  const createVendorMut = useMutation({
    mutationFn: () =>
      createApVendor({
        property_id: propertyId,
        name: vendorName,
        default_account_code: vendorDefaultAcct || null,
      }),
    onSuccess: () => {
      setVendorName('')
      refreshAp()
    },
  })

  const createBillMut = useMutation({
    mutationFn: () =>
      createApBill({
        property_id: propertyId,
        vendor_id: Number(billVendorId),
        invoice_number: billNumber,
        bill_date: billDate,
        lines: [{ account_code: lineAccount, description: lineDesc, amount: lineAmount }],
      }),
    onSuccess: () => {
      setBillNumber('')
      setLineDesc('')
      setLineAmount('')
      refreshAp()
    },
  })

  const approveMut = useMutation({
    mutationFn: (billId: number) => approveApBill(billId),
    onSuccess: refreshAp,
  })

  const voidMut = useMutation({
    mutationFn: (billId: number) => voidApBill(billId),
    onSuccess: refreshAp,
  })

  const payMut = useMutation({
    mutationFn: () =>
      recordApPayment(payTarget!.bill_id, {
        payment_date: todayIso(),
        amount: payAmount,
        reference: payRef || null,
      }),
    onSuccess: () => {
      setPayTarget(null)
      setPayAmount('')
      setPayRef('')
      refreshAp()
    },
  })

  const vendors = vendorsQuery.data?.vendors ?? []
  const bills = billsQuery.data?.bills ?? []

  return (
    <div className="flex flex-col gap-5">
      {agingQuery.data !== undefined && (
        <AgingSummaryStrip title="AP Aging Summary" buckets={agingQuery.data.totals} />
      )}

      {canWrite && (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <Card role="region" aria-label="New AP vendor">
            <h2 className={`${sectionHeadClass} mb-3`}>Vendor master (no bank details stored)</h2>
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (vendorName.trim() !== '') createVendorMut.mutate()
              }}
            >
              <label className="flex flex-1 flex-col gap-1 text-xs text-ink-muted">
                <span>Vendor name</span>
                <input
                  type="text"
                  aria-label="Vendor name"
                  value={vendorName}
                  onChange={(e) => setVendorName(e.target.value)}
                  placeholder="e.g. Sysco, Guest Supply"
                  className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
                />
              </label>
              <label className="flex w-28 flex-col gap-1 text-xs text-ink-muted">
                <span>Default GL</span>
                <input
                  type="text"
                  aria-label="Vendor default GL"
                  value={vendorDefaultAcct}
                  onChange={(e) => setVendorDefaultAcct(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 font-mono text-sm text-ink"
                />
              </label>
              <button
                type="submit"
                disabled={createVendorMut.isPending || vendorName.trim() === ''}
                className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
              >
                Add vendor
              </button>
            </form>
            {createVendorMut.isError && (
              <p className="mt-2 text-xs text-danger-red">{errorMessage(createVendorMut.error)}</p>
            )}
          </Card>

          <Card role="region" aria-label="New AP bill">
            <h2 className={`${sectionHeadClass} mb-3`}>Enter USALI-coded vendor bill</h2>
            <form
              className="flex flex-wrap items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (billVendorId && billNumber.trim() && lineDesc.trim() && lineAmount.trim()) {
                  createBillMut.mutate()
                }
              }}
            >
              <label className="flex min-w-36 flex-1 flex-col gap-1 text-xs text-ink-muted">
                <span>Vendor</span>
                <select
                  aria-label="Bill vendor"
                  value={billVendorId}
                  onChange={(e) => setBillVendorId(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 text-sm text-ink"
                >
                  <option value="">Select vendor…</option>
                  {vendors.map((v) => (
                    <option key={v.vendor_id} value={String(v.vendor_id)}>
                      {v.name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex w-28 flex-col gap-1 text-xs text-ink-muted">
                <span>Bill #</span>
                <input
                  type="text"
                  aria-label="AP bill number"
                  value={billNumber}
                  onChange={(e) => setBillNumber(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 text-sm text-ink"
                />
              </label>
              <label className="flex w-32 flex-col gap-1 text-xs text-ink-muted">
                <span>Bill date</span>
                <input
                  type="date"
                  aria-label="AP bill date"
                  value={billDate}
                  onChange={(e) => setBillDate(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 text-sm text-ink"
                />
              </label>
              <label className="flex w-20 flex-col gap-1 text-xs text-ink-muted">
                <span>GL acct</span>
                <input
                  type="text"
                  aria-label="Bill GL account"
                  value={lineAccount}
                  onChange={(e) => setLineAccount(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 font-mono text-sm text-ink"
                />
              </label>
              <label className="flex min-w-36 flex-1 flex-col gap-1 text-xs text-ink-muted">
                <span>Line description</span>
                <input
                  type="text"
                  aria-label="Bill line description"
                  value={lineDesc}
                  onChange={(e) => setLineDesc(e.target.value)}
                  className="rounded-control border border-line bg-surface px-2 py-1.5 text-sm text-ink"
                />
              </label>
              <label className="flex w-24 flex-col gap-1 text-xs text-ink-muted">
                <span>Amount</span>
                <input
                  type="text"
                  aria-label="Bill amount"
                  value={lineAmount}
                  onChange={(e) => setLineAmount(e.target.value)}
                  placeholder="0.00"
                  className="rounded-control border border-line bg-surface px-2 py-1.5 font-mono text-sm text-ink"
                />
              </label>
              <button
                type="submit"
                disabled={
                  createBillMut.isPending ||
                  !billVendorId ||
                  !billNumber.trim() ||
                  !lineDesc.trim() ||
                  !lineAmount.trim()
                }
                className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
              >
                Save draft bill
              </button>
            </form>
            {createBillMut.isError && (
              <p className="mt-2 text-xs text-danger-red">{errorMessage(createBillMut.error)}</p>
            )}
          </Card>
        </div>
      )}

      <Card role="region" aria-label="AP bills">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className={sectionHeadClass}>Vendor bills ({bills.length})</h2>
          {(approveMut.isError || voidMut.isError) && (
            <span className="text-xs text-danger-red">
              {errorMessage(approveMut.error ?? voidMut.error)}
            </span>
          )}
        </div>
        {bills.length === 0 ? (
          <p className="text-sm text-ink-muted">No vendor bills for {propertyId} yet.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className={tableClass}>
              <thead>
                <tr className="border-b border-line">
                  <th className={headCellClass}>Bill #</th>
                  <th className={headCellClass}>Vendor</th>
                  <th className={headCellClass}>Due</th>
                  <th className={headCellClass}>Status</th>
                  <th className={amountHeadClass}>Total</th>
                  <th className={amountHeadClass}>Balance Due</th>
                  {canWrite && <th className={headCellClass}>Actions</th>}
                </tr>
              </thead>
              <tbody>
                {bills.map((b) => (
                  <tr key={b.bill_id} className="border-b border-line">
                    <td className="py-2 pr-3 font-mono text-ink">{b.invoice_number}</td>
                    <td className="py-2 pr-3 text-ink">{b.vendor_name}</td>
                    <td className="py-2 pr-3 font-mono text-xs text-ink-muted">{b.due_date}</td>
                    <td className="py-2 pr-3">
                      <Badge tone={statusTone(b.status)}>{b.status}</Badge>
                    </td>
                    <td className="py-2 pr-2 text-right font-mono text-ink">
                      {fmtMoney(b.total_amount)}
                    </td>
                    <td className="py-2 pr-2 text-right font-mono font-semibold text-ink">
                      {fmtMoney(b.balance_due)}
                    </td>
                    {canWrite && (
                      <td className="py-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {b.status === 'draft' && (
                            <button
                              type="button"
                              disabled={approveMut.isPending}
                              onClick={() => approveMut.mutate(b.bill_id)}
                              className="rounded-control bg-accent px-2.5 py-1 text-xs font-medium text-accent-contrast disabled:opacity-50"
                            >
                              Approve &amp; post
                            </button>
                          )}
                          {(b.status === 'approved' || b.status === 'partial') && (
                            <button
                              type="button"
                              onClick={() => {
                                setPayTarget(b)
                                setPayAmount(b.balance_due)
                              }}
                              className="rounded-control border border-line px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-sunken"
                            >
                              Record payment
                            </button>
                          )}
                          {(b.status === 'draft' || b.status === 'approved') && (
                            <button
                              type="button"
                              disabled={voidMut.isPending}
                              onClick={() => voidMut.mutate(b.bill_id)}
                              className="rounded-control border border-line px-2 py-1 text-xs text-ink-muted hover:text-ink"
                            >
                              Void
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

        {payTarget !== null && (
          <form
            aria-label="Record AP payment form"
            className="mt-4 flex flex-wrap items-end gap-3 rounded-control border border-accent bg-surface p-3.5"
            onSubmit={(e) => {
              e.preventDefault()
              payMut.mutate()
            }}
          >
            <div className="w-full text-xs font-semibold text-ink">
              Record payment for {payTarget.invoice_number} ({payTarget.vendor_name}) — posts
              Debit Accounts Payable / Credit Cash
            </div>
            <label className="flex w-32 flex-col gap-1 text-xs text-ink-muted">
              <span>Amount</span>
              <input
                type="text"
                aria-label="Payment amount"
                value={payAmount}
                onChange={(e) => setPayAmount(e.target.value)}
                className="rounded-control border border-line bg-surface-raised px-2 py-1.5 font-mono text-sm text-ink"
              />
            </label>
            <label className="flex flex-1 flex-col gap-1 text-xs text-ink-muted">
              <span>Reference (optional)</span>
              <input
                type="text"
                aria-label="Payment reference"
                value={payRef}
                onChange={(e) => setPayRef(e.target.value)}
                placeholder="e.g. Check #1042 or Bill.com batch"
                className="rounded-control border border-line bg-surface-raised px-2 py-1.5 text-sm text-ink"
              />
            </label>
            <button
              type="submit"
              disabled={payMut.isPending || payAmount.trim() === ''}
              className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
            >
              {payMut.isPending ? 'Posting…' : 'Post payment'}
            </button>
            <button
              type="button"
              onClick={() => setPayTarget(null)}
              className="text-xs text-ink-muted underline"
            >
              Cancel
            </button>
            {payMut.isError && (
              <p className="w-full text-xs text-danger-red">{errorMessage(payMut.error)}</p>
            )}
          </form>
        )}
      </Card>
    </div>
  )
}
