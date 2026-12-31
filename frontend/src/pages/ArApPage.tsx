import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  applyArReceipt,
  approveApBill,
  createApBill,
  createApVendor,
  createArAccount,
  createArInvoice,
  downloadReconciliationPackXlsx,
  exportApBatch,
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
import type {
  AgingBuckets,
  ApBatchExportRequest,
  ApBatchFormat,
  ApBatchOriginatorInput,
  ApBatchPaymentTargetInput,
  ApBill,
  ArInvoice,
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

function triggerBlobDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
  } finally {
    URL.revokeObjectURL(url)
  }
}

interface BankRailMeta {
  label: string
  currency: string
  usesRoutingField: boolean
  originatorBankLabel: string
  originatorBankPlaceholder: string
  originatorAccountLabel: string
  originatorAccountPlaceholder: string
  payeeBankLabel: string
  payeeBankPlaceholder: string
  payeeAccountLabel: string
  payeeAccountPlaceholder: string
  showBic: boolean
  showUserId: boolean
  userIdLabel?: string
  userIdPlaceholder?: string
  showFiCode: boolean
  fiCodeLabel?: string
  fiCodePlaceholder?: string
}

const BANK_RAIL_META: Record<ApBatchFormat, BankRailMeta> = {
  uk_bacs: {
    label: 'UK BACS CSV (uk_bacs)',
    currency: 'GBP',
    usesRoutingField: true,
    originatorBankLabel: 'Sort Code',
    originatorBankPlaceholder: '20-00-00',
    originatorAccountLabel: 'Account Number',
    originatorAccountPlaceholder: '12345678',
    payeeBankLabel: 'Sort Code',
    payeeBankPlaceholder: '20-00-00',
    payeeAccountLabel: 'Account Number',
    payeeAccountPlaceholder: '12345678',
    showBic: false,
    showUserId: false,
    showFiCode: false,
  },
  au_aba: {
    label: 'Australia Direct Entry ABA (au_aba)',
    currency: 'AUD',
    usesRoutingField: true,
    originatorBankLabel: 'BSB',
    originatorBankPlaceholder: '062-000',
    originatorAccountLabel: 'Account Number',
    originatorAccountPlaceholder: '123456789',
    payeeBankLabel: 'BSB',
    payeeBankPlaceholder: '062-000',
    payeeAccountLabel: 'Account Number',
    payeeAccountPlaceholder: '123456789',
    showBic: false,
    showUserId: true,
    userIdLabel: 'APCA User ID',
    userIdPlaceholder: '000001',
    showFiCode: true,
    fiCodeLabel: 'FI Code (3 chars)',
    fiCodePlaceholder: 'ANZ',
  },
  ca_cpa005: {
    label: 'Canada CPA 005 EFT (ca_cpa005)',
    currency: 'CAD',
    usesRoutingField: true,
    originatorBankLabel: 'Institution-Transit (III-TTTTT)',
    originatorBankPlaceholder: '003-12345',
    originatorAccountLabel: 'Account Number',
    originatorAccountPlaceholder: '1234567890',
    payeeBankLabel: 'Institution-Transit',
    payeeBankPlaceholder: '003-12345',
    payeeAccountLabel: 'Account Number',
    payeeAccountPlaceholder: '1234567890',
    showBic: false,
    showUserId: true,
    userIdLabel: 'Originator ID (10 digits)',
    userIdPlaceholder: '0000123456',
    showFiCode: false,
  },
  sepa_pain001: {
    label: 'EU SEPA pain.001 XML (sepa_pain001)',
    currency: 'EUR',
    usesRoutingField: false,
    originatorBankLabel: 'IBAN',
    originatorBankPlaceholder: '',
    originatorAccountLabel: 'IBAN',
    originatorAccountPlaceholder: 'DE89370400440532013000',
    payeeBankLabel: 'IBAN',
    payeeBankPlaceholder: '',
    payeeAccountLabel: 'IBAN',
    payeeAccountPlaceholder: 'DE89370400440532013000',
    showBic: true,
    showUserId: false,
    showFiCode: false,
  },
}

const BANK_RAIL_ORDER: ApBatchFormat[] = ['uk_bacs', 'au_aba', 'ca_cpa005', 'sepa_pain001']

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

  const reconDownloadMut = useMutation({
    mutationFn: () => {
      const toDate = todayIso()
      const fromDate = `${toDate.slice(0, 4)}-01-01`
      return downloadReconciliationPackXlsx({
        property_id: propertyId,
        from_date: fromDate,
        to_date: toDate,
      })
    },
    onSuccess: ({ blob, filename }) => {
      triggerBlobDownload(blob, filename)
    },
  })

  const accounts = accountsQuery.data?.accounts ?? []
  const invoices = invoicesQuery.data?.invoices ?? []

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className={sectionHeadClass}>City-ledger receivables &amp; CPA tie-out</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Download the YTD 5-tab CPA Reconciliation Pack (AR Roll-Forward, Collections by Tender,
            Bank Ledger &amp; Uncleared Deposits).
          </p>
        </div>
        <button
          type="button"
          disabled={reconDownloadMut.isPending}
          onClick={() => reconDownloadMut.mutate()}
          className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-50"
        >
          {reconDownloadMut.isPending
            ? 'Downloading CPA Reconciliation…'
            : 'Download CPA Reconciliation (.xlsx)'}
        </button>
      </div>
      {reconDownloadMut.isError && (
        <p role="alert" className="text-xs text-danger-red">
          Failed to download CPA reconciliation: {errorMessage(reconDownloadMut.error)}
        </p>
      )}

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
  const [batchModalOpen, setBatchModalOpen] = useState(false)
  const [batchSuccessMessage, setBatchSuccessMessage] = useState<string | null>(null)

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
  const eligibleBatchBills = bills.filter(
    (b) => (b.status === 'approved' || b.status === 'partial') && Number(b.balance_due) > 0,
  )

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
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className={sectionHeadClass}>Vendor bills ({bills.length})</h2>
          <div className="flex flex-wrap items-center gap-2">
            {batchSuccessMessage !== null && (
              <span className="text-xs font-medium text-ok-green">{batchSuccessMessage}</span>
            )}
            {(approveMut.isError || voidMut.isError) && (
              <span className="text-xs text-danger-red">
                {errorMessage(approveMut.error ?? voidMut.error)}
              </span>
            )}
            {canWrite && (
              <button
                type="button"
                disabled={eligibleBatchBills.length === 0}
                title={
                  eligibleBatchBills.length === 0
                    ? 'Approve at least one vendor bill with a positive balance due to export a bank batch'
                    : 'Generate an international bank payment batch file'
                }
                onClick={() => {
                  setBatchSuccessMessage(null)
                  setBatchModalOpen(true)
                }}
                className="rounded-control border border-line px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface-sunken disabled:opacity-40"
              >
                Export Bank Batch
              </button>
            )}
          </div>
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

      {batchModalOpen && (
        <BankBatchExportModal
          propertyId={propertyId}
          eligibleBills={eligibleBatchBills}
          onClose={() => setBatchModalOpen(false)}
          onExported={(filename) => {
            setBatchModalOpen(false)
            setBatchSuccessMessage(`Downloaded ${filename}`)
          }}
        />
      )}
    </div>
  )
}

interface PayeeInputRow {
  selected: boolean
  bankId: string
  accountNumber: string
  bic: string
  reference: string
}

function BankBatchExportModal({
  propertyId,
  eligibleBills,
  onClose,
  onExported,
}: {
  propertyId: string
  eligibleBills: ApBill[]
  onClose: () => void
  onExported: (filename: string) => void
}) {
  const [format, setFormat] = useState<ApBatchFormat>('uk_bacs')
  const [executionDate, setExecutionDate] = useState(todayIso)
  const [originatorName, setOriginatorName] = useState('')
  const [originatorBankId, setOriginatorBankId] = useState('')
  const [originatorAccountNumber, setOriginatorAccountNumber] = useState('')
  const [originatorBic, setOriginatorBic] = useState('')
  const [originatorUserId, setOriginatorUserId] = useState('')
  const [originatorFiCode, setOriginatorFiCode] = useState('')

  const [rows, setRows] = useState<Record<number, PayeeInputRow>>(() => {
    const init: Record<number, PayeeInputRow> = {}
    for (const bill of eligibleBills) {
      init[bill.bill_id] = {
        selected: true,
        bankId: '',
        accountNumber: '',
        bic: '',
        reference: bill.invoice_number,
      }
    }
    return init
  })

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  const rail = BANK_RAIL_META[format]

  const updateRow = (billId: number, patch: Partial<PayeeInputRow>) => {
    setRows((prev) => {
      const current = prev[billId] ?? {
        selected: true,
        bankId: '',
        accountNumber: '',
        bic: '',
        reference: '',
      }
      return { ...prev, [billId]: { ...current, ...patch } }
    })
  }

  const selectedBills = eligibleBills.filter((b) => rows[b.bill_id]?.selected ?? false)

  const canSubmit =
    executionDate.trim() !== '' &&
    originatorName.trim() !== '' &&
    originatorAccountNumber.trim() !== '' &&
    (!rail.usesRoutingField || originatorBankId.trim() !== '') &&
    selectedBills.length > 0 &&
    selectedBills.every((b) => {
      const r = rows[b.bill_id]
      if (!r) return false
      if (r.accountNumber.trim() === '') return false
      if (rail.usesRoutingField && r.bankId.trim() === '') return false
      return true
    })

  const exportMut = useMutation({
    mutationFn: () => {
      const originator: ApBatchOriginatorInput = {
        name: originatorName.trim(),
        bank_id: rail.usesRoutingField ? originatorBankId.trim() : '',
        account_number: originatorAccountNumber.trim(),
      }
      if (rail.showBic) {
        originator.bic = originatorBic.trim() || null
      }
      if (rail.showUserId) {
        originator.user_id = originatorUserId.trim() || null
      }
      if (rail.showFiCode) {
        originator.fi_code = originatorFiCode.trim() || null
      }

      const payments: ApBatchPaymentTargetInput[] = selectedBills.map((b) => {
        const r = rows[b.bill_id]!
        const item: ApBatchPaymentTargetInput = {
          bill_id: b.bill_id,
          bank_id: rail.usesRoutingField ? r.bankId.trim() : '',
          account_number: r.accountNumber.trim(),
          reference: r.reference.trim() || b.invoice_number,
        }
        if (rail.showBic) {
          item.bic = r.bic.trim() || null
        }
        return item
      })

      const payload: ApBatchExportRequest = {
        property_id: propertyId,
        format,
        execution_date: executionDate,
        originator,
        payments,
      }
      return exportApBatch(payload)
    },
    onSuccess: ({ blob, filename }) => {
      triggerBlobDownload(blob, filename)
      onExported(filename)
    },
  })

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-scrim p-4"
      role="dialog"
      aria-modal="true"
      aria-label="Export Bank Batch"
    >
      <div className="max-h-[90vh] w-full max-w-3xl overflow-y-auto rounded-card border border-line bg-surface-raised p-5 shadow-overlay">
        <div className="mb-3 flex items-start justify-between gap-2">
          <div>
            <h2 className="text-base font-semibold text-ink">Export Bank Payment Batch</h2>
            <p className="mt-0.5 text-xs text-ink-muted">
              Generate a bank-uploadable AP disbursement file ({rail.currency}) for {propertyId}.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-control border border-line px-2 py-1 text-xs text-ink-muted hover:bg-surface-sunken hover:text-ink"
          >
            Close
          </button>
        </div>

        <p className="mb-4 rounded-control border border-line bg-surface p-2.5 text-xs text-ink-muted">
          Transient bank details: routing numbers, account numbers, and IBANs entered below are used
          only to generate this file download and are never stored on the server.
        </p>

        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            if (canSubmit) exportMut.mutate()
          }}
        >
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1 text-xs text-ink-muted">
              <span>Bank Batch Format</span>
              <select
                aria-label="Bank batch format"
                value={format}
                onChange={(e) => setFormat(e.target.value as ApBatchFormat)}
                className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
              >
                {BANK_RAIL_ORDER.map((key) => (
                  <option key={key} value={key}>
                    {BANK_RAIL_META[key].label}
                  </option>
                ))}
              </select>
            </label>

            <label className="flex flex-col gap-1 text-xs text-ink-muted">
              <span>Execution Date</span>
              <input
                type="date"
                aria-label="Execution date"
                value={executionDate}
                onChange={(e) => setExecutionDate(e.target.value)}
                className="rounded-control border border-line bg-surface px-2.5 py-1.5 text-sm text-ink"
              />
            </label>
          </div>

          <fieldset className="space-y-3 rounded-control border border-line bg-surface p-3.5">
            <legend className="px-1 text-xs font-semibold uppercase tracking-wide text-ink-muted">
              Originator Bank Details
            </legend>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <label className="flex flex-col gap-1 text-xs text-ink-muted">
                <span>Originator Name</span>
                <input
                  type="text"
                  aria-label="Originator name"
                  value={originatorName}
                  onChange={(e) => setOriginatorName(e.target.value)}
                  placeholder="e.g. Grand Hotel Operating Co"
                  className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 text-sm text-ink"
                />
              </label>

              {rail.usesRoutingField && (
                <label className="flex flex-col gap-1 text-xs text-ink-muted">
                  <span>{rail.originatorBankLabel}</span>
                  <input
                    type="text"
                    aria-label={`Originator ${rail.originatorBankLabel}`}
                    value={originatorBankId}
                    onChange={(e) => setOriginatorBankId(e.target.value)}
                    placeholder={rail.originatorBankPlaceholder}
                    className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 font-mono text-sm text-ink"
                  />
                </label>
              )}

              <label className="flex flex-col gap-1 text-xs text-ink-muted">
                <span>{rail.originatorAccountLabel}</span>
                <input
                  type="text"
                  aria-label={`Originator ${rail.originatorAccountLabel}`}
                  value={originatorAccountNumber}
                  onChange={(e) => setOriginatorAccountNumber(e.target.value)}
                  placeholder={rail.originatorAccountPlaceholder}
                  className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 font-mono text-sm text-ink"
                />
              </label>

              {rail.showBic && (
                <label className="flex flex-col gap-1 text-xs text-ink-muted">
                  <span>BIC (optional)</span>
                  <input
                    type="text"
                    aria-label="Originator BIC"
                    value={originatorBic}
                    onChange={(e) => setOriginatorBic(e.target.value)}
                    placeholder="COBADEFFXXX"
                    className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 font-mono text-sm text-ink"
                  />
                </label>
              )}

              {rail.showUserId && (
                <label className="flex flex-col gap-1 text-xs text-ink-muted">
                  <span>{rail.userIdLabel}</span>
                  <input
                    type="text"
                    aria-label={`Originator ${rail.userIdLabel}`}
                    value={originatorUserId}
                    onChange={(e) => setOriginatorUserId(e.target.value)}
                    placeholder={rail.userIdPlaceholder}
                    className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 font-mono text-sm text-ink"
                  />
                </label>
              )}

              {rail.showFiCode && (
                <label className="flex flex-col gap-1 text-xs text-ink-muted">
                  <span>{rail.fiCodeLabel}</span>
                  <input
                    type="text"
                    aria-label={`Originator ${rail.fiCodeLabel}`}
                    value={originatorFiCode}
                    onChange={(e) => setOriginatorFiCode(e.target.value)}
                    placeholder={rail.fiCodePlaceholder}
                    maxLength={3}
                    className="rounded-control border border-line bg-surface-raised px-2.5 py-1.5 font-mono text-sm uppercase text-ink"
                  />
                </label>
              )}
            </div>
          </fieldset>

          <fieldset className="space-y-2.5">
            <legend className="text-xs font-semibold uppercase tracking-wide text-ink-muted">
              Eligible Approved / Partial Bills ({selectedBills.length} of {eligibleBills.length}{' '}
              selected)
            </legend>
            <div className="space-y-2">
              {eligibleBills.map((b) => {
                const r = rows[b.bill_id] ?? {
                  selected: false,
                  bankId: '',
                  accountNumber: '',
                  bic: '',
                  reference: b.invoice_number,
                }
                return (
                  <div
                    key={b.bill_id}
                    className="rounded-control border border-line bg-surface p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <label className="flex items-center gap-2 text-sm font-medium text-ink">
                        <input
                          type="checkbox"
                          aria-label={`Select bill ${b.invoice_number}`}
                          checked={r.selected}
                          onChange={(e) => updateRow(b.bill_id, { selected: e.target.checked })}
                        />
                        <span className="font-mono">{b.invoice_number}</span>
                        <span>— {b.vendor_name}</span>
                        <Badge tone={statusTone(b.status)}>{b.status}</Badge>
                      </label>
                      <span className="font-mono text-sm font-semibold text-ink">
                        {fmtMoney(b.balance_due)}
                      </span>
                    </div>

                    {r.selected && (
                      <div className="mt-2.5 grid grid-cols-1 gap-2 sm:grid-cols-3">
                        {rail.usesRoutingField && (
                          <label className="flex flex-col gap-1 text-xs text-ink-muted">
                            <span>Payee {rail.payeeBankLabel}</span>
                            <input
                              type="text"
                              aria-label={`${b.invoice_number} ${rail.payeeBankLabel}`}
                              value={r.bankId}
                              onChange={(e) => updateRow(b.bill_id, { bankId: e.target.value })}
                              placeholder={rail.payeeBankPlaceholder}
                              className="rounded-control border border-line bg-surface-raised px-2 py-1 font-mono text-xs text-ink"
                            />
                          </label>
                        )}
                        <label className="flex flex-col gap-1 text-xs text-ink-muted">
                          <span>Payee {rail.payeeAccountLabel}</span>
                          <input
                            type="text"
                            aria-label={`${b.invoice_number} ${rail.payeeAccountLabel}`}
                            value={r.accountNumber}
                            onChange={(e) =>
                              updateRow(b.bill_id, { accountNumber: e.target.value })
                            }
                            placeholder={rail.payeeAccountPlaceholder}
                            className="rounded-control border border-line bg-surface-raised px-2 py-1 font-mono text-xs text-ink"
                          />
                        </label>
                        {rail.showBic && (
                          <label className="flex flex-col gap-1 text-xs text-ink-muted">
                            <span>Payee BIC (optional)</span>
                            <input
                              type="text"
                              aria-label={`${b.invoice_number} BIC`}
                              value={r.bic}
                              onChange={(e) => updateRow(b.bill_id, { bic: e.target.value })}
                              placeholder="COBADEFFXXX"
                              className="rounded-control border border-line bg-surface-raised px-2 py-1 font-mono text-xs text-ink"
                            />
                          </label>
                        )}
                        <label className="flex flex-col gap-1 text-xs text-ink-muted">
                          <span>Reference</span>
                          <input
                            type="text"
                            aria-label={`${b.invoice_number} Reference`}
                            value={r.reference}
                            onChange={(e) => updateRow(b.bill_id, { reference: e.target.value })}
                            placeholder={b.invoice_number}
                            className="rounded-control border border-line bg-surface-raised px-2 py-1 text-xs text-ink"
                          />
                        </label>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </fieldset>

          {exportMut.isError && (
            <p role="alert" className="text-xs text-danger-red">
              {errorMessage(exportMut.error)}
            </p>
          )}

          <div className="flex items-center justify-end gap-2 border-t border-line pt-3">
            <button
              type="button"
              onClick={onClose}
              className="rounded-control border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={!canSubmit || exportMut.isPending}
              className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-40"
            >
              {exportMut.isPending ? 'Generating batch…' : 'Download Bank Batch'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
