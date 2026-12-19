import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import {
  createDebtTranche,
  deactivateDebtTranche,
  getGopBridge,
  putBridgeConfig,
} from '../api/client'
import type { GopBridgeResponse } from '../api/types'
import { Badge, Card, PageHeader, controlClass } from '../components/ui'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'

function fmtMoney(v: string | null): string {
  if (v === null) return '—'
  const n = Number(v)
  if (Number.isNaN(n)) return '—'
  const abs = Math.abs(n).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
  return n < 0 ? `-$${abs}` : `$${abs}`
}

function fmtDscr(v: string | null): string {
  if (v === null) return '—'
  const n = Number(v)
  if (Number.isNaN(n)) return '—'
  return `${n.toFixed(2)}x`
}

function fmtCompactMoney(n: number): string {
  const sign = n < 0 ? '-' : ''
  const abs = Math.abs(n)
  if (abs >= 1_000_000) return `${sign}$${(abs / 1_000_000).toFixed(1)}M`
  if (abs >= 1_000) return `${sign}$${(abs / 1_000).toFixed(1)}k`
  return `${sign}$${Math.round(abs)}`
}

type WaterfallStep = {
  key: string
  label: string
  value: number
  start: number
  end: number
  kind: 'subtotal' | 'deduction' | 'final'
}

function GopWaterfallChart({ summary }: { summary: GopBridgeResponse['summary'] }) {
  const gop = summary.gop !== null ? Number(summary.gop) : null
  if (gop === null || !Number.isFinite(gop)) return null

  const mgmt = Math.abs(Number(summary.management_fees ?? 0))
  const fixed = Math.abs(Number(summary.fixed_charges ?? 0))
  const ebitda = summary.ebitda !== null ? Number(summary.ebitda) : gop - mgmt - fixed
  const ffe = Math.abs(Number(summary.ffe_reserve ?? 0))
  const noi = summary.noi !== null ? Number(summary.noi) : ebitda - ffe
  const interest = Math.abs(Number(summary.interest_expense ?? 0))
  const depr = Math.abs(Number(summary.depreciation ?? 0))
  const netIncome = summary.net_income !== null ? Number(summary.net_income) : noi - interest - depr

  const steps: WaterfallStep[] = [
    { key: 'gop', label: 'GOP', value: gop, start: 0, end: gop, kind: 'subtotal' },
    { key: 'mgmt', label: 'Mgmt Fees', value: -mgmt, start: gop, end: gop - mgmt, kind: 'deduction' },
    {
      key: 'fixed',
      label: 'Fixed Chg',
      value: -fixed,
      start: gop - mgmt,
      end: ebitda,
      kind: 'deduction',
    },
    { key: 'ebitda', label: 'EBITDA', value: ebitda, start: 0, end: ebitda, kind: 'subtotal' },
    { key: 'ffe', label: 'FF&E Res', value: -ffe, start: ebitda, end: noi, kind: 'deduction' },
    { key: 'noi', label: 'NOI', value: noi, start: 0, end: noi, kind: 'subtotal' },
    {
      key: 'interest',
      label: 'Interest',
      value: -interest,
      start: noi,
      end: noi - interest,
      kind: 'deduction',
    },
    {
      key: 'depr',
      label: 'Depr.',
      value: -depr,
      start: noi - interest,
      end: netIncome,
      kind: 'deduction',
    },
    { key: 'net', label: 'Net Income', value: netIncome, start: 0, end: netIncome, kind: 'final' },
  ]

  const allVals = [0, ...steps.flatMap((st) => [st.start, st.end])]
  const rawMax = Math.max(...allVals, 1)
  const rawMin = Math.min(...allVals, 0)
  const pad = Math.max((rawMax - rawMin) * 0.16, 1)
  const yMax = rawMax + pad
  const yMin = rawMin < 0 ? rawMin - pad : 0
  const span = Math.max(1, yMax - yMin)

  const W = 760
  const H = 228
  const PAD = { top: 24, right: 16, bottom: 32, left: 56 }
  const innerW = W - PAD.left - PAD.right
  const innerH = H - PAD.top - PAD.bottom
  const toY = (v: number) => PAD.top + ((yMax - v) / span) * innerH
  const zeroY = toY(0)
  const colW = innerW / steps.length
  const barW = Math.min(52, colW * 0.62)

  const gridTicks = [yMax * 0.85, yMax * 0.45, 0].filter((v, idx, arr) =>
    arr.findIndex((x) => Math.abs(x - v) < span * 0.1) === idx,
  )

  const fillFor = (st: WaterfallStep) => {
    if (st.kind === 'final') {
      return st.value >= 0 ? 'var(--color-ok-green)' : 'var(--color-danger-red)'
    }
    if (st.kind === 'subtotal') {
      return st.key === 'noi' ? 'var(--color-ok-green)' : 'var(--color-accent)'
    }
    return st.key === 'interest' || st.key === 'mgmt'
      ? 'var(--color-danger-red)'
      : 'var(--color-warn-amber)'
  }

  return (
    <div className="mb-5 rounded-xl border border-line bg-surface p-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
          Below-GOP Flow Bridge
        </span>
        <div className="flex flex-wrap items-center gap-3 text-[11px] text-ink-muted">
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block size-2.5 rounded-sm bg-accent" />
            Subtotal
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block size-2.5 rounded-sm bg-ok-green" />
            NOI / Net Income
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block size-2.5 rounded-sm bg-danger-red" />
            Fees &amp; Interest
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span className="inline-block size-2.5 rounded-sm bg-warn-amber" />
            Fixed / Reserves / Depr
          </span>
        </div>
      </div>

      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="w-full"
        role="img"
        aria-label="GOP to Net Income waterfall chart"
      >
        {gridTicks.map((tick) => (
          <g key={tick}>
            <line
              x1={PAD.left}
              x2={W - PAD.right}
              y1={toY(tick)}
              y2={toY(tick)}
              className={tick === 0 ? 'stroke-line-strong' : 'stroke-line'}
              strokeWidth={tick === 0 ? 1.2 : 1}
              strokeDasharray={tick === 0 ? undefined : '3 3'}
            />
            <text
              x={PAD.left - 8}
              y={toY(tick) + 3.5}
              textAnchor="end"
              className="fill-ink-faint text-[10px] tabular-nums"
            >
              {fmtCompactMoney(tick)}
            </text>
          </g>
        ))}

        {steps.map((st, i) => {
          const cx = PAD.left + i * colW + colW / 2
          const x = cx - barW / 2
          const topVal = Math.max(st.start, st.end)
          const botVal = Math.min(st.start, st.end)
          const yTop = toY(topVal)
          const yBot = toY(botVal)
          const h = Math.max(3, yBot - yTop)
          const next = steps[i + 1]
          const nextX = next !== undefined ? PAD.left + (i + 1) * colW + colW / 2 - barW / 2 : 0
          const connectorY = toY(st.end)
          const labelY = st.value >= 0 ? yTop - 6 : Math.min(H - PAD.bottom - 2, yBot + 12)

          return (
            <g key={st.key}>
              {next !== undefined && (
                <line
                  x1={x + barW}
                  x2={nextX}
                  y1={connectorY}
                  y2={connectorY}
                  className="stroke-line-strong"
                  strokeWidth="1"
                  strokeDasharray="3 2"
                />
              )}
              <rect
                x={x}
                y={yTop}
                width={barW}
                height={h}
                rx={4}
                fill={fillFor(st)}
                opacity={st.kind === 'deduction' ? 0.88 : 1}
              >
                <title>{`${st.label}: ${fmtMoney(String(st.value))}`}</title>
              </rect>
              <text
                x={cx}
                y={Math.max(12, labelY)}
                textAnchor="middle"
                className="fill-ink text-[10px] font-semibold tabular-nums"
              >
                {fmtCompactMoney(st.value)}
              </text>
              <text
                x={cx}
                y={H - 10}
                textAnchor="middle"
                className="fill-ink-muted text-[10px] font-medium"
              >
                {st.label}
              </text>
            </g>
          )
        })}
        <line
          x1={PAD.left}
          x2={W - PAD.right}
          y1={zeroY}
          y2={zeroY}
          className="stroke-line-strong"
          strokeWidth="1"
        />
      </svg>
    </div>
  )
}

function DscrCovenantGauge({
  dscr,
  covenant,
  status,
}: {
  dscr: string | null
  covenant: string | null
  status: GopBridgeResponse['summary']['covenant_status']
}) {
  const actual = dscr !== null ? Number(dscr) : null
  const floor = covenant !== null ? Number(covenant) : null
  if (actual === null || !Number.isFinite(actual)) return null

  const scaleMax = Math.max(2.5, actual * 1.25, floor !== null && Number.isFinite(floor) ? floor * 1.6 : 0)
  const actualPct = Math.max(0, Math.min(100, (actual / scaleMax) * 100))
  const floorPct =
    floor !== null && Number.isFinite(floor) ? Math.max(0, Math.min(100, (floor / scaleMax) * 100)) : null
  const headroom = floor !== null && Number.isFinite(floor) ? actual - floor : null

  const fillClass =
    status === 'compliant'
      ? 'bg-ok-green'
      : status === 'breach'
        ? 'bg-danger-red'
        : 'bg-accent'

  return (
    <div className="mt-2.5" aria-label="DSCR covenant headroom gauge">
      <div className="relative h-2.5 w-full overflow-visible rounded-full bg-surface-sunken">
        <div
          className={`h-full rounded-full transition-all ${fillClass}`}
          style={{ width: `${actualPct}%` }}
        />
        {floorPct !== null && (
          <span
            aria-hidden="true"
            title={`Covenant floor ${fmtDscr(covenant)}`}
            style={{ left: `${floorPct}%` }}
            className="absolute -top-1 bottom-0 h-4 w-0.5 -translate-x-1/2 rounded-full bg-ink"
          />
        )}
      </div>
      <div className="mt-1.5 flex items-center justify-between gap-2 text-[11px] tabular-nums">
        {covenant !== null ? (
          <span className="text-ink-muted">Min covenant {fmtDscr(covenant)}</span>
        ) : (
          <span className="text-ink-muted">No floor set</span>
        )}
        {headroom !== null && (
          <span
            className={`font-semibold ${
              headroom >= 0 ? 'text-ok-green' : 'text-danger-red'
            }`}
          >
            {headroom >= 0 ? `+${headroom.toFixed(2)}x headroom` : `${headroom.toFixed(2)}x shortfall`}
          </span>
        )}
      </div>
    </div>
  )
}

export default function BridgePage() {
  const { property, selected } = useGlobalProperty()
  const qc = useQueryClient()

  const defaultTo = selected?.last_date ?? ''
  const defaultFrom = defaultTo ? `${defaultTo.slice(0, 7)}-01` : ''
  const [fromOverride, setFromOverride] = useState<string | null>(null)
  const [toOverride, setToOverride] = useState<string | null>(null)
  const from = fromOverride ?? defaultFrom
  const to = toOverride ?? defaultTo

  const bridgeQuery = useQuery({
    queryKey: ['gop-bridge', property, from, to],
    queryFn: () => getGopBridge({ property_id: property!, from_date: from, to_date: to }),
    enabled: property !== undefined && from !== '' && to !== '',
  })

  const [showDebtForm, setShowDebtForm] = useState(false)
  const [lenderName, setLenderName] = useState('')
  const [trancheName, setTrancheName] = useState('')
  const [origPrincipal, setOrigPrincipal] = useState('')
  const [curBalance, setCurBalance] = useState('')
  const [rate, setRate] = useState('0.06500')
  const [mPrincipal, setMPrincipal] = useState('')
  const [mInterest, setMInterest] = useState('')
  const [startDate, setStartDate] = useState('2025-01-01')
  const [maturityDate, setMaturityDate] = useState('2035-01-01')

  const [cfgEdit, setCfgEdit] = useState<{
    base_mgmt_fee_pct: string
    incentive_mgmt_fee_pct: string
    ffe_reserve_pct: string
    monthly_property_tax: string
    monthly_insurance: string
    monthly_rent_fixed: string
    monthly_depreciation: string
    min_dscr_covenant: string
  } | null>(null)

  const saveCfg = useMutation({
    mutationFn: () =>
      putBridgeConfig({
        property_id: property!,
        base_mgmt_fee_pct: cfgEdit!.base_mgmt_fee_pct,
        incentive_mgmt_fee_pct: cfgEdit!.incentive_mgmt_fee_pct,
        ffe_reserve_pct: cfgEdit!.ffe_reserve_pct,
        monthly_property_tax: cfgEdit!.monthly_property_tax,
        monthly_insurance: cfgEdit!.monthly_insurance,
        monthly_rent_fixed: cfgEdit!.monthly_rent_fixed,
        monthly_depreciation: cfgEdit!.monthly_depreciation,
        min_dscr_covenant: cfgEdit!.min_dscr_covenant.trim() || null,
      }),
    onSuccess: () => {
      setCfgEdit(null)
      void qc.invalidateQueries({ queryKey: ['gop-bridge', property] })
    },
  })

  const addTranche = useMutation({
    mutationFn: () =>
      createDebtTranche({
        property_id: property!,
        lender_name: lenderName,
        tranche_name: trancheName,
        original_principal: origPrincipal,
        current_balance: curBalance,
        annual_interest_rate: rate,
        monthly_principal: mPrincipal,
        monthly_interest: mInterest,
        start_date: startDate,
        maturity_date: maturityDate,
      }),
    onSuccess: () => {
      setShowDebtForm(false)
      setLenderName('')
      setTrancheName('')
      void qc.invalidateQueries({ queryKey: ['gop-bridge', property] })
    },
  })

  const removeTranche = useMutation({
    mutationFn: (id: number) => deactivateDebtTranche(id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['gop-bridge', property] }),
  })

  const data = bridgeQuery.data

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="GOP-to-Net-Income Bridge & DSCR"
        subtitle="USALI 12th ed. below-GOP waterfall — management fees, fixed charges, FF&E reserve, EBITDA, NOI, pre-tax net income, and lender DSCR."
      />

      <Card role="region" aria-label="bridge window">
        <div className="flex flex-wrap items-end gap-4">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs font-medium text-ink-muted">From</span>
            <input
              type="date"
              aria-label="From"
              className={controlClass}
              value={from}
              onChange={(e) => setFromOverride(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs font-medium text-ink-muted">To</span>
            <input
              type="date"
              aria-label="To"
              className={controlClass}
              value={to}
              onChange={(e) => setToOverride(e.target.value)}
            />
          </label>
        </div>
      </Card>

      {bridgeQuery.isError && (
        <Card>
          <p className="text-sm text-danger-red">Failed to load: {errorMessage(bridgeQuery.error)}</p>
        </Card>
      )}

      {bridgeQuery.isPending && property !== undefined && (
        <Card>
          <p className="text-sm text-ink-muted">Loading GOP bridge…</p>
        </Card>
      )}

      {data && (
        <BridgeBody
          data={data}
          cfgEdit={cfgEdit}
          onStartEditCfg={() =>
            setCfgEdit({
              base_mgmt_fee_pct: data.config.base_mgmt_fee_pct,
              incentive_mgmt_fee_pct: data.config.incentive_mgmt_fee_pct,
              ffe_reserve_pct: data.config.ffe_reserve_pct,
              monthly_property_tax: data.config.monthly_property_tax,
              monthly_insurance: data.config.monthly_insurance,
              monthly_rent_fixed: data.config.monthly_rent_fixed,
              monthly_depreciation: data.config.monthly_depreciation,
              min_dscr_covenant: data.config.min_dscr_covenant ?? '',
            })
          }
          onCancelEditCfg={() => setCfgEdit(null)}
          onChangeCfg={setCfgEdit}
          onSaveCfg={() => saveCfg.mutate()}
          savingCfg={saveCfg.isPending}
          showDebtForm={showDebtForm}
          onToggleDebtForm={() => setShowDebtForm((v) => !v)}
          debtForm={{
            lenderName,
            setLenderName,
            trancheName,
            setTrancheName,
            origPrincipal,
            setOrigPrincipal,
            curBalance,
            setCurBalance,
            rate,
            setRate,
            mPrincipal,
            setMPrincipal,
            mInterest,
            setMInterest,
            startDate,
            setStartDate,
            maturityDate,
            setMaturityDate,
          }}
          onAddTranche={() => addTranche.mutate()}
          addingTranche={addTranche.isPending}
          onDeactivateTranche={(id) => removeTranche.mutate(id)}
        />
      )}
    </div>
  )
}

function BridgeBody({
  data,
  cfgEdit,
  onStartEditCfg,
  onCancelEditCfg,
  onChangeCfg,
  onSaveCfg,
  savingCfg,
  showDebtForm,
  onToggleDebtForm,
  debtForm,
  onAddTranche,
  addingTranche,
  onDeactivateTranche,
}: {
  data: GopBridgeResponse
  cfgEdit: {
    base_mgmt_fee_pct: string
    incentive_mgmt_fee_pct: string
    ffe_reserve_pct: string
    monthly_property_tax: string
    monthly_insurance: string
    monthly_rent_fixed: string
    monthly_depreciation: string
    min_dscr_covenant: string
  } | null
  onStartEditCfg: () => void
  onCancelEditCfg: () => void
  onChangeCfg: (v: NonNullable<typeof cfgEdit>) => void
  onSaveCfg: () => void
  savingCfg: boolean
  showDebtForm: boolean
  onToggleDebtForm: () => void
  debtForm: {
    lenderName: string
    setLenderName: (v: string) => void
    trancheName: string
    setTrancheName: (v: string) => void
    origPrincipal: string
    setOrigPrincipal: (v: string) => void
    curBalance: string
    setCurBalance: (v: string) => void
    rate: string
    setRate: (v: string) => void
    mPrincipal: string
    setMPrincipal: (v: string) => void
    mInterest: string
    setMInterest: (v: string) => void
    startDate: string
    setStartDate: (v: string) => void
    maturityDate: string
    setMaturityDate: (v: string) => void
  }
  onAddTranche: () => void
  addingTranche: boolean
  onDeactivateTranche: (id: number) => void
}) {
  const s = data.summary
  const covTone =
    s.covenant_status === 'compliant'
      ? 'ok'
      : s.covenant_status === 'breach'
        ? 'danger'
        : 'neutral'

  return (
    <>
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-5">
        <SummaryTile label="GOP" value={fmtMoney(s.gop)} />
        <SummaryTile label="EBITDA" value={fmtMoney(s.ebitda)} />
        <SummaryTile label="NOI" value={fmtMoney(s.noi)} />
        <SummaryTile label="Net Income" value={fmtMoney(s.net_income)} />
        <Card>
          <div className="flex items-center justify-between gap-2">
            <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">DSCR</p>
            <Badge tone={covTone}>
              {s.covenant_status === 'compliant'
                ? 'Covenant OK'
                : s.covenant_status === 'breach'
                  ? 'Covenant Breach'
                  : 'No Covenant'}
            </Badge>
          </div>
          <p className="mt-1 text-xl font-bold tabular-nums text-ink">{fmtDscr(s.dscr)}</p>
          <DscrCovenantGauge
            dscr={s.dscr}
            covenant={s.min_dscr_covenant}
            status={s.covenant_status}
          />
        </Card>
      </div>

      {!data.available && data.unavailable_reason && (
        <Card>
          <p className="text-sm text-ink-muted">{data.unavailable_reason}</p>
        </Card>
      )}

      {data.available && (
        <Card role="region" aria-label="gop bridge waterfall">
          <h2 className="mb-3 text-sm font-semibold text-ink">GOP-to-Net-Income Waterfall</h2>
          <GopWaterfallChart summary={s} />
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-sm">
              <thead>
                <tr className="border-b border-line text-[11px] uppercase tracking-wider text-ink-muted">
                  <th className="py-2 pr-3 font-semibold">USALI Line</th>
                  <th className="py-2 pr-3 font-semibold">Source</th>
                  <th className="py-2 pr-3 text-right font-semibold">Amount</th>
                  <th className="py-2 text-right font-semibold">% of Rev</th>
                </tr>
              </thead>
              <tbody>
                {data.lines.map((ln) => (
                  <tr
                    key={ln.key}
                    className={`border-b border-line/70 transition-colors hover:bg-surface-sunken/40 ${
                      ln.is_subtotal ? 'bg-surface-sunken/60 font-semibold' : ''
                    }`}
                  >
                    <td className="py-2 pr-3 text-ink">
                      <div>{ln.label}</div>
                      {ln.definition && (
                        <div className="text-[11px] font-normal text-ink-muted">{ln.definition}</div>
                      )}
                    </td>
                    <td className="py-2 pr-3 text-xs text-ink-muted">{ln.source}</td>
                    <td className="py-2 pr-3 text-right font-mono text-xs tabular-nums text-ink">
                      {fmtMoney(ln.amount)}
                    </td>
                    <td className="py-2 text-right font-mono text-xs tabular-nums text-ink-muted">
                      {ln.pct_of_revenue ? `${ln.pct_of_revenue}%` : '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      <Card role="region" aria-label="debt schedule">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-ink">Debt Schedule</h2>
            <p className="text-xs tabular-nums text-ink-muted">
              Total active balance: {fmtMoney(s.total_debt_balance)} · Window debt service:{' '}
              {fmtMoney(s.total_debt_service)}
            </p>
          </div>
          <button
            type="button"
            className="rounded-md border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken"
            onClick={onToggleDebtForm}
          >
            {showDebtForm ? 'Cancel' : 'Add Debt Tranche'}
          </button>
        </div>

        {showDebtForm && (
          <div className="mb-4 grid grid-cols-1 gap-3 rounded-lg border border-line p-3 sm:grid-cols-3">
            <input
              placeholder="Lender name"
              className={controlClass}
              value={debtForm.lenderName}
              onChange={(e) => debtForm.setLenderName(e.target.value)}
            />
            <input
              placeholder="Tranche name"
              className={controlClass}
              value={debtForm.trancheName}
              onChange={(e) => debtForm.setTrancheName(e.target.value)}
            />
            <input
              placeholder="Original principal"
              className={controlClass}
              value={debtForm.origPrincipal}
              onChange={(e) => debtForm.setOrigPrincipal(e.target.value)}
            />
            <input
              placeholder="Current balance"
              className={controlClass}
              value={debtForm.curBalance}
              onChange={(e) => debtForm.setCurBalance(e.target.value)}
            />
            <input
              placeholder="Monthly principal"
              className={controlClass}
              value={debtForm.mPrincipal}
              onChange={(e) => debtForm.setMPrincipal(e.target.value)}
            />
            <input
              placeholder="Monthly interest"
              className={controlClass}
              value={debtForm.mInterest}
              onChange={(e) => debtForm.setMInterest(e.target.value)}
            />
            <input
              placeholder="Annual rate (e.g. 0.065)"
              className={controlClass}
              value={debtForm.rate}
              onChange={(e) => debtForm.setRate(e.target.value)}
            />
            <input
              type="date"
              className={controlClass}
              value={debtForm.startDate}
              onChange={(e) => debtForm.setStartDate(e.target.value)}
            />
            <input
              type="date"
              className={controlClass}
              value={debtForm.maturityDate}
              onChange={(e) => debtForm.setMaturityDate(e.target.value)}
            />
            <div className="sm:col-span-3">
              <button
                type="button"
                className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-50"
                onClick={onAddTranche}
                disabled={addingTranche}
              >
                Save Tranche
              </button>
            </div>
          </div>
        )}

        {data.debt_tranches.length === 0 ? (
          <p className="text-xs text-ink-muted">No debt tranches configured for this property.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="border-b border-line text-[11px] uppercase tracking-wider text-ink-muted">
                  <th className="py-2 pr-3 font-semibold">Lender / Tranche</th>
                  <th className="py-2 pr-3 text-right font-semibold">Balance</th>
                  <th className="py-2 pr-3 text-right font-semibold">Monthly P&amp;I</th>
                  <th className="py-2 pr-3 font-semibold">Maturity</th>
                  <th className="py-2 text-right font-semibold">Action</th>
                </tr>
              </thead>
              <tbody>
                {data.debt_tranches.map((t) => (
                  <tr key={t.tranche_id} className="border-b border-line/70 transition-colors hover:bg-surface-sunken/40">
                    <td className="py-2 pr-3 font-medium text-ink">
                      {t.lender_name} — {t.tranche_name} {!t.is_active && '(inactive)'}
                    </td>
                    <td className="py-2 pr-3 text-right font-mono tabular-nums">{fmtMoney(t.current_balance)}</td>
                    <td className="py-2 pr-3 text-right font-mono tabular-nums">
                      {fmtMoney(t.monthly_debt_service)}
                    </td>
                    <td className="py-2 pr-3 font-mono tabular-nums text-ink-muted">{t.maturity_date}</td>
                    <td className="py-2 text-right">
                      {t.is_active && (
                        <button
                          type="button"
                          className="text-danger-red hover:underline"
                          onClick={() => onDeactivateTranche(t.tranche_id)}
                        >
                          Deactivate
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card role="region" aria-label="below-gop policy">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink">Below-GOP Policy &amp; Covenant</h2>
          {cfgEdit === null ? (
            <button
              type="button"
              className="rounded-md border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken"
              onClick={onStartEditCfg}
            >
              Edit Policy
            </button>
          ) : (
            <div className="flex gap-2">
              <button
                type="button"
                className="rounded-md border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-sunken"
                onClick={onCancelEditCfg}
              >
                Cancel
              </button>
              <button
                type="button"
                className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-contrast disabled:opacity-50"
                onClick={onSaveCfg}
                disabled={savingCfg}
              >
                Save Policy
              </button>
            </div>
          )}
        </div>
        {cfgEdit !== null ? (
          <div className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
            <label className="flex flex-col gap-1">
              <span>Base Mgmt Fee (fraction)</span>
              <input
                className={controlClass}
                value={cfgEdit.base_mgmt_fee_pct}
                onChange={(e) => onChangeCfg({ ...cfgEdit, base_mgmt_fee_pct: e.target.value })}
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>FF&amp;E Reserve (fraction)</span>
              <input
                className={controlClass}
                value={cfgEdit.ffe_reserve_pct}
                onChange={(e) => onChangeCfg({ ...cfgEdit, ffe_reserve_pct: e.target.value })}
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Monthly Property Tax</span>
              <input
                className={controlClass}
                value={cfgEdit.monthly_property_tax}
                onChange={(e) => onChangeCfg({ ...cfgEdit, monthly_property_tax: e.target.value })}
              />
            </label>
            <label className="flex flex-col gap-1">
              <span>Min DSCR Covenant</span>
              <input
                className={controlClass}
                value={cfgEdit.min_dscr_covenant}
                onChange={(e) => onChangeCfg({ ...cfgEdit, min_dscr_covenant: e.target.value })}
              />
            </label>
          </div>
        ) : (
          <dl className="grid grid-cols-2 gap-3 text-xs sm:grid-cols-4">
            <div>
              <dt className="text-ink-muted">Base Mgmt Fee</dt>
              <dd className="font-mono text-ink">
                {(Number(data.config.base_mgmt_fee_pct) * 100).toFixed(2)}%
              </dd>
            </div>
            <div>
              <dt className="text-ink-muted">FF&amp;E Reserve</dt>
              <dd className="font-mono text-ink">
                {(Number(data.config.ffe_reserve_pct) * 100).toFixed(2)}%
              </dd>
            </div>
            <div>
              <dt className="text-ink-muted">Monthly Fixed Charges</dt>
              <dd className="font-mono text-ink">
                {fmtMoney(
                  String(
                    Number(data.config.monthly_property_tax) +
                      Number(data.config.monthly_insurance) +
                      Number(data.config.monthly_rent_fixed),
                  ),
                )}
              </dd>
            </div>
            <div>
              <dt className="text-ink-muted">Min DSCR Covenant</dt>
              <dd className="font-mono text-ink">{fmtDscr(data.config.min_dscr_covenant)}</dd>
            </div>
          </dl>
        )}
      </Card>
    </>
  )
}

function SummaryTile({ label, value }: { label: string; value: string }) {
  return (
    <Card>
      <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">{label}</p>
      <p className="mt-1 text-xl font-bold tabular-nums text-ink">{value}</p>
    </Card>
  )
}
