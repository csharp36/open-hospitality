// Bank feeds & reconciliation workspace (OH-28 / ADR-012).
// Connects read-only operating bank accounts via Plaid (or local mock),
// links each account to a property and GL account, runs audited syncs, works
// the unmatched queue (1-click candidate match, manual match, exclude, unmatch),
// and displays derived period reconciliation against the posted general ledger.

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  connectBank,
  createBankLinkToken,
  disconnectBank,
  excludeBankTransaction,
  getBankConnections,
  getBankProviders,
  getBankReconciliation,
  getBankTransactions,
  getMe,
  getProperties,
  linkBankAccount,
  matchBankTransaction,
  syncBankConnection,
  unmatchBankTransaction,
} from '../api/client'
import type {
  BankAccount,
  BankFeedProviderName,
  BankLinkToken,
  BankProviderInfo,
  BankSyncResponse,
  BankTransaction,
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
} from '../components/ui'
import { errorMessage } from '../lib/errors'
import { fmtCurrency } from '../lib/format'
import { hasRole } from '../lib/roles'
import { usePropertyFormat } from '../lib/usePropertyFormat'

type TxnFilter = 'unmatched' | 'matched' | 'excluded' | 'all'

const DEFAULT_BANK_PROVIDERS: readonly BankProviderInfo[] = [
  {
    provider: 'plaid',
    label: 'Plaid (US/CA/UK/EU)',
    regions: ['US', 'CA', 'UK', 'EU'],
    countries: ['US', 'CA', 'GB', 'IE', 'FR', 'DE', 'ES', 'NL'],
    configured: true,
  },
  {
    provider: 'enable_banking',
    label: 'Enable Banking (EU/DACH PSD2)',
    regions: ['EU', 'DACH'],
    countries: ['DE', 'AT', 'CH', 'FR', 'ES', 'IT', 'NL', 'IE'],
    configured: false,
  },
  {
    provider: 'truelayer',
    label: 'TrueLayer (UK/EU Open Banking)',
    regions: ['UK', 'EU'],
    countries: ['GB', 'IE', 'FR', 'DE', 'ES', 'IT', 'NL'],
    configured: false,
  },
]

function bankProviderBadgeLabel(provider: string): string {
  if (provider === 'plaid') return 'Plaid'
  if (provider === 'enable_banking') return 'Enable Banking'
  if (provider === 'truelayer') return 'TrueLayer'
  return provider
}

export default function BankPage() {
  const { currency: propertyCurrency, locale } = usePropertyFormat()
  const qc = useQueryClient()
  const [selectedAccountId, setSelectedAccountId] = useState<number | null>(null)
  const [txnFilter, setTxnFilter] = useState<TxnFilter>('unmatched')
  const [periodKey, setPeriodKey] = useState('')
  const [selectedProvider, setSelectedProvider] = useState<BankFeedProviderName>('plaid')
  const [linkSession, setLinkSession] = useState<BankLinkToken | null>(null)
  const [publicToken, setPublicToken] = useState('')
  const [institutionName, setInstitutionName] = useState('')
  const [confirmDisconnectId, setConfirmDisconnectId] = useState<number | null>(null)
  const [syncNotice, setSyncNotice] = useState<BankSyncResponse | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)

  const meQuery = useQuery({ queryKey: ['me'], queryFn: getMe })
  const isAdmin = hasRole(meQuery.data, 'org_admin')
  const canReconcile = hasRole(meQuery.data, 'org_admin', 'accountant')

  const providersQuery = useQuery({
    queryKey: ['bank-providers'],
    queryFn: getBankProviders,
  })
  const connectionsQuery = useQuery({
    queryKey: ['bank-connections'],
    queryFn: getBankConnections,
  })
  const propertiesQuery = useQuery({
    queryKey: ['properties'],
    queryFn: getProperties,
  })

  const availableProviders =
    providersQuery.data?.providers && providersQuery.data.providers.length > 0
      ? providersQuery.data.providers
      : DEFAULT_BANK_PROVIDERS

  const allAccounts: BankAccount[] = (connectionsQuery.data?.connections ?? []).flatMap(
    (c) => c.accounts,
  )
  const activeAccount =
    allAccounts.find((a) => a.bank_account_id === selectedAccountId) ?? allAccounts[0] ?? null

  const txnsQuery = useQuery({
    queryKey: ['bank-transactions', activeAccount?.bank_account_id ?? null, txnFilter],
    queryFn: () =>
      getBankTransactions({
        bank_account_id: activeAccount?.bank_account_id,
        status: txnFilter,
      }),
    enabled: activeAccount !== null,
  })

  const trimmedPeriod = periodKey.trim()
  const reconciliationQuery = useQuery({
    queryKey: ['bank-reconciliation', activeAccount?.bank_account_id ?? null, trimmedPeriod],
    queryFn: () => getBankReconciliation(activeAccount!.bank_account_id, trimmedPeriod),
    enabled:
      activeAccount !== null &&
      activeAccount.property_id !== null &&
      activeAccount.gl_account_code !== null &&
      trimmedPeriod.length > 0,
  })

  function invalidateAll() {
    void qc.invalidateQueries({ queryKey: ['bank-connections'] })
    void qc.invalidateQueries({ queryKey: ['bank-transactions'] })
    void qc.invalidateQueries({ queryKey: ['bank-reconciliation'] })
  }

  const linkTokenMutation = useMutation({
    mutationFn: (provider: BankFeedProviderName) => createBankLinkToken(provider),
    onSuccess: (res) => {
      setLinkSession(res)
      setActionError(null)
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const connectMutation = useMutation({
    mutationFn: () =>
      connectBank({
        public_token: publicToken.trim(),
        institution_name: institutionName.trim() || null,
        ...(selectedProvider !== 'plaid' ? { provider: selectedProvider } : {}),
      }),
    onSuccess: () => {
      setPublicToken('')
      setInstitutionName('')
      setLinkSession(null)
      setActionError(null)
      invalidateAll()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const disconnectMutation = useMutation({
    mutationFn: (connectionId: number) => disconnectBank(connectionId),
    onSuccess: () => {
      setConfirmDisconnectId(null)
      setActionError(null)
      invalidateAll()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const syncMutation = useMutation({
    mutationFn: (connectionId: number) => syncBankConnection(connectionId),
    onSuccess: (res) => {
      setSyncNotice(res)
      setActionError(null)
      invalidateAll()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const linkMutation = useMutation({
    mutationFn: (args: {
      bankAccountId: number
      propertyId: string | null
      glAccountCode: string | null
    }) =>
      linkBankAccount(args.bankAccountId, {
        property_id: args.propertyId,
        gl_account_code: args.glAccountCode,
      }),
    onSuccess: () => {
      setActionError(null)
      invalidateAll()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const matchMutation = useMutation({
    mutationFn: (args: {
      bankTxnId: number
      matchKind: string
      targetRef: string
      notes?: string | null
    }) =>
      matchBankTransaction(args.bankTxnId, {
        match_kind: args.matchKind,
        target_ref: args.targetRef,
        notes: args.notes,
      }),
    onSuccess: () => {
      setActionError(null)
      invalidateAll()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const unmatchMutation = useMutation({
    mutationFn: (bankTxnId: number) => unmatchBankTransaction(bankTxnId),
    onSuccess: () => {
      setActionError(null)
      invalidateAll()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const excludeMutation = useMutation({
    mutationFn: (args: { bankTxnId: number; reason: string }) =>
      excludeBankTransaction(args.bankTxnId, args.reason),
    onSuccess: () => {
      setActionError(null)
      invalidateAll()
    },
    onError: (err) => setActionError(errorMessage(err)),
  })

  const connections = connectionsQuery.data?.connections ?? []

  return (
    <div className="space-y-5">
      <PageHeader
        title="Bank Reconciliation"
        subtitle="Read-only operating bank feeds via revocable aggregator tokens — never stored credentials or account numbers."
      />

      {actionError !== null && (
        <Card>
          <p className="text-sm text-danger-red" role="alert">
            {actionError}
          </p>
        </Card>
      )}

      {syncNotice !== null && (
        <Card>
          <p className="text-sm text-ink" role="status">
            Synced bank connection #{syncNotice.connection_id}: {syncNotice.added} added,{' '}
            {syncNotice.modified} updated, {syncNotice.auto_matched} auto-matched.
          </p>
        </Card>
      )}

      {/* Connections & Accounts */}
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className={sectionHeadClass}>Connected bank accounts</h2>
        </div>

        {connectionsQuery.isPending && (
          <p className="mt-3 text-sm text-ink-muted">Loading bank connections…</p>
        )}

        {!connectionsQuery.isPending && connections.length === 0 && (
          <p className="mt-3 text-sm text-ink-muted">
            No bank accounts connected yet. Connect an operating bank account below to begin
            daily reconciliation.
          </p>
        )}

        {connections.length > 0 && (
          <div className="mt-3 space-y-4">
            {connections.map((conn) => (
              <div
                key={conn.connection_id}
                className="rounded-control border border-line bg-surface-sunken p-3 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <div className="font-medium text-ink">
                      {conn.institution_name}{' '}
                      <Badge tone="neutral">{bankProviderBadgeLabel(conn.provider)}</Badge>
                    </div>
                    <div className="text-xs text-ink-muted">
                      {conn.last_synced_at
                        ? `Last synced ${conn.last_synced_at}`
                        : 'Never synced yet'}
                    </div>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    {canReconcile && (
                      <button
                        type="button"
                        disabled={syncMutation.isPending}
                        onClick={() => syncMutation.mutate(conn.connection_id)}
                        className="rounded-control bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-50"
                      >
                        Sync now
                      </button>
                    )}
                    {isAdmin &&
                      (confirmDisconnectId === conn.connection_id ? (
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            disabled={disconnectMutation.isPending}
                            onClick={() => disconnectMutation.mutate(conn.connection_id)}
                            className="rounded-control bg-danger-red px-2.5 py-1.5 text-xs font-medium text-white disabled:opacity-50"
                          >
                            Confirm revoke &amp; disconnect
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmDisconnectId(null)}
                            className={`${controlClass} text-xs`}
                          >
                            Cancel
                          </button>
                        </div>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setConfirmDisconnectId(conn.connection_id)}
                          className={`${controlClass} text-xs text-danger-red`}
                        >
                          Disconnect
                        </button>
                      ))}
                  </div>
                </div>

                <div className="space-y-2">
                  {conn.accounts.map((acct) => (
                    <AccountRow
                      key={acct.bank_account_id}
                      account={acct}
                      selected={activeAccount?.bank_account_id === acct.bank_account_id}
                      isAdmin={isAdmin}
                      properties={(propertiesQuery.data ?? []).map((p) => p.property_id)}
                      onSelect={() => setSelectedAccountId(acct.bank_account_id)}
                      onLink={(propertyId, glAccountCode) =>
                        linkMutation.mutate({
                          bankAccountId: acct.bank_account_id,
                          propertyId,
                          glAccountCode,
                        })
                      }
                    />
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}

        {isAdmin && (
          <div className="mt-4 space-y-3 border-t border-line pt-4">
            <div className="flex flex-wrap items-end gap-3">
              <label className="flex flex-col gap-1 text-sm" htmlFor="bank-feed-provider">
                <span className="text-xs font-medium text-ink-muted">Bank feed provider</span>
                <select
                  id="bank-feed-provider"
                  className={`${controlClass} w-64`}
                  value={selectedProvider}
                  onChange={(e) => {
                    setSelectedProvider(e.target.value as BankFeedProviderName)
                    setLinkSession(null)
                    setActionError(null)
                  }}
                >
                  {availableProviders.map((p) => (
                    <option key={p.provider} value={p.provider}>
                      {p.label}
                    </option>
                  ))}
                </select>
              </label>

              {selectedProvider !== 'plaid' && (
                <button
                  type="button"
                  disabled={linkTokenMutation.isPending}
                  onClick={() => linkTokenMutation.mutate(selectedProvider)}
                  className="rounded-control border border-line bg-surface px-3 py-2 text-sm font-medium text-ink hover:bg-surface-sunken disabled:opacity-50"
                >
                  {linkTokenMutation.isPending
                    ? 'Starting session…'
                    : 'Start Open Banking Session'}
                </button>
              )}
            </div>

            {linkSession !== null && (
              <div
                role="status"
                className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-control border border-line bg-surface-sunken px-3 py-2 text-xs text-ink"
              >
                <span>
                  Open Banking session ready ({bankProviderBadgeLabel(linkSession.provider)}):{' '}
                  <code className="font-mono">{linkSession.link_token}</code>
                </span>
                {linkSession.auth_url && (
                  <a
                    href={linkSession.auth_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="font-medium text-accent underline underline-offset-2"
                  >
                    Open bank consent portal
                  </a>
                )}
              </div>
            )}

            <form
              className="flex flex-wrap items-end gap-3"
              onSubmit={(e) => {
                e.preventDefault()
                connectMutation.mutate()
              }}
            >
              <label className="flex flex-col gap-1 text-sm" htmlFor="bank-public-token">
                <span className="text-xs font-medium text-ink-muted">
                  {selectedProvider === 'plaid'
                    ? 'Plaid public token'
                    : 'Authorization code / session token'}
                </span>
                <input
                  id="bank-public-token"
                  type="text"
                  required
                  placeholder={
                    selectedProvider === 'plaid'
                      ? 'public-sandbox-...'
                      : selectedProvider === 'enable_banking'
                        ? 'eb-auth-code-...'
                        : 'tl-auth-code-...'
                  }
                  className={`${controlClass} w-60`}
                  value={publicToken}
                  onChange={(e) => setPublicToken(e.target.value)}
                />
              </label>
              <label className="flex flex-col gap-1 text-sm" htmlFor="bank-institution">
                <span className="text-xs font-medium text-ink-muted">
                  Institution label (optional)
                </span>
                <input
                  id="bank-institution"
                  type="text"
                  placeholder={
                    selectedProvider === 'plaid'
                      ? 'e.g. First Regional Bank'
                      : 'e.g. Deutsche Bank'
                  }
                  className={`${controlClass} w-56`}
                  value={institutionName}
                  onChange={(e) => setInstitutionName(e.target.value)}
                />
              </label>
              <button
                type="submit"
                disabled={connectMutation.isPending}
                className="rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
              >
                Connect bank
              </button>
            </form>
          </div>
        )}
      </Card>

      {/* Period reconciliation summary */}
      {activeAccount !== null && (
        <Card>
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 className={sectionHeadClass}>
                Period reconciliation — {activeAccount.name}
                {activeAccount.mask ? ` ••••${activeAccount.mask}` : ''}
              </h2>
              <p className="mt-1 text-xs text-ink-muted">
                {activeAccount.property_id && activeAccount.gl_account_code
                  ? `Linked to ${activeAccount.property_id} · GL ${activeAccount.gl_account_code}`
                  : 'Link this account to a property and GL account above to compare against the ledger.'}
              </p>
            </div>
            <label className="flex flex-col gap-1 text-sm" htmlFor="bank-period-key">
              <span className="text-xs font-medium text-ink-muted">Fiscal period</span>
              <input
                id="bank-period-key"
                type="text"
                placeholder="2026-P07"
                className={`${controlClass} w-36`}
                value={periodKey}
                onChange={(e) => setPeriodKey(e.target.value)}
              />
            </label>
          </div>

          {reconciliationQuery.isError && (
            <p className="mt-3 text-sm text-danger-red">
              {errorMessage(reconciliationQuery.error)}
            </p>
          )}

          {reconciliationQuery.data && (
            <div className="mt-4 space-y-3" aria-label="Reconciliation summary">
              <div className="flex items-center gap-2">
                <Badge tone={reconciliationQuery.data.reconciled ? 'ok' : 'warn'}>
                  {reconciliationQuery.data.reconciled ? 'Reconciled' : 'Unreconciled'}
                </Badge>
                <span className="text-xs text-ink-muted">
                  {reconciliationQuery.data.period_start} – {reconciliationQuery.data.period_end}
                </span>
              </div>
              <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-5">
                <div>
                  <dt className="text-xs text-ink-muted">Bank balance</dt>
                  <dd className="font-medium tabular-nums">
                    {fmtCurrency(
                      reconciliationQuery.data.bank_balance,
                      activeAccount.currency ?? propertyCurrency,
                      locale,
                    )}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-ink-muted">GL book balance</dt>
                  <dd className="font-medium tabular-nums">
                    {fmtCurrency(
                      reconciliationQuery.data.gl_book_balance,
                      activeAccount.currency ?? propertyCurrency,
                      locale,
                    )}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-ink-muted">Variance</dt>
                  <dd className="font-medium tabular-nums">
                    {fmtCurrency(
                      reconciliationQuery.data.variance,
                      activeAccount.currency ?? propertyCurrency,
                      locale,
                    )}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-ink-muted">Matched</dt>
                  <dd className="font-medium tabular-nums">
                    {reconciliationQuery.data.matched_count}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs text-ink-muted">Unmatched</dt>
                  <dd className="font-medium tabular-nums">
                    {reconciliationQuery.data.unmatched_count}
                  </dd>
                </div>
              </dl>
            </div>
          )}
        </Card>
      )}

      {/* Transactions & Unmatched Queue */}
      {activeAccount !== null && (
        <Card>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className={sectionHeadClass}>Transactions</h2>
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter transactions">
              {(['unmatched', 'matched', 'excluded', 'all'] as const).map((status) => (
                <button
                  key={status}
                  type="button"
                  onClick={() => setTxnFilter(status)}
                  aria-pressed={txnFilter === status}
                  className={
                    txnFilter === status
                      ? 'rounded-control bg-accent px-2.5 py-1 text-xs font-medium text-accent-contrast capitalize'
                      : 'rounded-control border border-line bg-surface px-2.5 py-1 text-xs text-ink-muted hover:text-ink capitalize'
                  }
                >
                  {status}
                </button>
              ))}
            </div>
          </div>

          {txnsQuery.isPending && (
            <p className="mt-3 text-sm text-ink-muted">Loading transactions…</p>
          )}

          {txnsQuery.data && txnsQuery.data.transactions.length === 0 && (
            <p className="mt-3 text-sm text-ink-muted">No transactions in this view.</p>
          )}

          {txnsQuery.data && txnsQuery.data.transactions.length > 0 && (
            <div className="mt-3 overflow-x-auto">
              <table className={tableClass} aria-label="Bank transactions">
                <thead>
                  <tr className="border-b border-line">
                    <th className={headCellClass}>Date</th>
                    <th className={headCellClass}>Description</th>
                    <th className={headCellClass}>Amount</th>
                    <th className={headCellClass}>Status</th>
                    <th className={headCellClass}>Match / Queue</th>
                  </tr>
                </thead>
                <tbody>
                  {txnsQuery.data.transactions.map((txn) => (
                    <TransactionRow
                      key={txn.bank_txn_id}
                      txn={txn}
                      canReconcile={canReconcile}
                      onMatch={(matchKind, targetRef, notes) =>
                        matchMutation.mutate({
                          bankTxnId: txn.bank_txn_id,
                          matchKind,
                          targetRef,
                          notes,
                        })
                      }
                      onUnmatch={() => unmatchMutation.mutate(txn.bank_txn_id)}
                      onExclude={(reason) =>
                        excludeMutation.mutate({ bankTxnId: txn.bank_txn_id, reason })
                      }
                    />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}
    </div>
  )
}

function AccountRow({
  account,
  selected,
  isAdmin,
  properties,
  onSelect,
  onLink,
}: {
  account: BankAccount
  selected: boolean
  isAdmin: boolean
  properties: string[]
  onSelect: () => void
  onLink: (propertyId: string | null, glAccountCode: string | null) => void
}) {
  const { currency: propertyCurrency, locale } = usePropertyFormat()
  const [propDraft, setPropDraft] = useState(account.property_id ?? '')
  const [glDraft, setGlDraft] = useState(account.gl_account_code ?? '')

  return (
    <div
      className={
        selected
          ? 'rounded-control border border-accent bg-surface p-3'
          : 'rounded-control border border-line bg-surface p-3'
      }
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button type="button" onClick={onSelect} className="text-left">
          <div className="font-medium text-ink">
            {account.name}
            {account.mask ? ` ••••${account.mask}` : ''}
          </div>
          <div className="text-xs text-ink-muted">
            Balance:{' '}
            <span className="tabular-nums">
              {account.current_balance != null
                ? fmtCurrency(
                    account.current_balance,
                    account.currency ?? propertyCurrency,
                    locale,
                  )
                : '—'}
            </span>
            {account.property_id ? ` · ${account.property_id}` : ' · Unlinked'}
            {account.gl_account_code ? ` · GL ${account.gl_account_code}` : ''}
          </div>
        </button>

        {isAdmin && (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              onLink(propDraft.trim() || null, glDraft.trim() || null)
            }}
          >
            <select
              aria-label={`Property for ${account.name}`}
              className={`${controlClass} text-xs`}
              value={propDraft}
              onChange={(e) => setPropDraft(e.target.value)}
            >
              <option value="">No property</option>
              {properties.map((pid) => (
                <option key={pid} value={pid}>
                  {pid}
                </option>
              ))}
            </select>
            <input
              aria-label={`GL account for ${account.name}`}
              type="text"
              placeholder="GL e.g. 1100"
              className={`${controlClass} w-28 text-xs`}
              value={glDraft}
              onChange={(e) => setGlDraft(e.target.value)}
            />
            <button
              type="submit"
              className="rounded-control border border-line bg-surface-sunken px-2 py-1 text-xs text-ink"
            >
              Save link
            </button>
          </form>
        )}
      </div>
    </div>
  )
}

function TransactionRow({
  txn,
  canReconcile,
  onMatch,
  onUnmatch,
  onExclude,
}: {
  txn: BankTransaction
  canReconcile: boolean
  onMatch: (matchKind: string, targetRef: string, notes?: string | null) => void
  onUnmatch: () => void
  onExclude: (reason: string) => void
}) {
  const { currency: propertyCurrency, locale } = usePropertyFormat()
  const [excludeOpen, setExcludeOpen] = useState(false)
  const [reason, setReason] = useState('')

  return (
    <tr className="border-b border-line align-top">
      <td className={`${cellClass} whitespace-nowrap tabular-nums text-xs`}>{txn.posted_date}</td>
      <td className={cellClass}>
        <div className="font-medium text-ink">{txn.name}</div>
        {txn.merchant_name && <div className="text-xs text-ink-muted">{txn.merchant_name}</div>}
      </td>
      <td className={`${cellClass} whitespace-nowrap tabular-nums font-medium`}>
        {fmtCurrency(txn.amount, txn.currency ?? propertyCurrency, locale)}
      </td>
      <td className={cellClass}>
        <Badge
          tone={
            txn.status === 'matched'
              ? 'ok'
              : txn.status === 'excluded'
                ? 'neutral'
                : 'warn'
          }
        >
          {txn.status}
        </Badge>
      </td>
      <td className={cellClass}>
        {txn.status === 'matched' && txn.match && (
          <div className="space-y-1 text-xs">
            <div className="text-ink">
              {txn.match.match_kind} · <span className="font-mono">{txn.match.target_ref}</span>
            </div>
            {canReconcile && (
              <button
                type="button"
                onClick={onUnmatch}
                className="rounded-control border border-line px-2 py-0.5 text-xs text-ink-muted hover:text-ink"
              >
                Unmatch
              </button>
            )}
          </div>
        )}

        {txn.status === 'excluded' && (
          <div className="space-y-1 text-xs">
            <div className="text-ink-muted">{txn.excluded_reason}</div>
            {canReconcile && (
              <button
                type="button"
                onClick={onUnmatch}
                className="rounded-control border border-line px-2 py-0.5 text-xs text-ink-muted hover:text-ink"
              >
                Restore
              </button>
            )}
          </div>
        )}

        {txn.status === 'unmatched' && canReconcile && (
          <div className="space-y-2">
            {txn.candidates.map((cand) => (
              <div key={cand.target_ref} className="flex flex-wrap items-center gap-2 text-xs">
                <span className="text-ink-muted">{cand.label}</span>
                <button
                  type="button"
                  onClick={() => onMatch(cand.match_kind, cand.target_ref, cand.label)}
                  className="rounded-control bg-accent px-2 py-0.5 text-xs font-medium text-accent-contrast"
                >
                  Match
                </button>
              </div>
            ))}
            {excludeOpen ? (
              <form
                className="flex flex-wrap items-center gap-1.5"
                onSubmit={(e) => {
                  e.preventDefault()
                  if (reason.trim()) {
                    onExclude(reason.trim())
                    setExcludeOpen(false)
                    setReason('')
                  }
                }}
              >
                <input
                  aria-label={`Exclude reason for ${txn.name}`}
                  type="text"
                  required
                  placeholder="Reason…"
                  className={`${controlClass} w-44 text-xs`}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                />
                <button
                  type="submit"
                  className="rounded-control border border-line px-2 py-0.5 text-xs text-ink"
                >
                  Confirm exclude
                </button>
              </form>
            ) : (
              <button
                type="button"
                onClick={() => setExcludeOpen(true)}
                className="rounded-control border border-line px-2 py-0.5 text-xs text-ink-muted hover:text-ink"
              >
                Exclude
              </button>
            )}
          </div>
        )}
      </td>
    </tr>
  )
}
