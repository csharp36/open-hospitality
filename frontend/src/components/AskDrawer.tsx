import { Fragment, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Link } from '@tanstack/react-router'
import { useMutation, useQuery } from '@tanstack/react-query'

import { getAiStatus, postAiAsk } from '../api/client'
import type { AiAskResponse, AiChatMessage, AiProviderMode } from '../api/types'
import { errorMessage } from '../lib/errors'
import { useGlobalProperty } from '../lib/propertyContext'
import SlideOverShell from './SlideOverShell'
import { Badge } from './ui'
import { AlertIcon, CoverageIcon, SearchIcon, SparklesIcon } from './icons'

export type QuickJumpRoute = {
  label: string
  to: string
  section: string
}

const DEFAULT_QUICK_JUMP_ROUTES: QuickJumpRoute[] = [
  { label: 'Dashboard', to: '/dashboard', section: 'Executive' },
  { label: 'Portfolio', to: '/portfolio', section: 'Executive' },
  { label: 'Performance', to: '/performance', section: 'Executive' },
  { label: 'GOP Bridge & DSCR', to: '/bridge', section: 'Executive' },
  { label: 'SOS', to: '/sos', section: 'Financials' },
  { label: 'Budgets', to: '/budgets', section: 'Financials' },
  { label: 'Reports', to: '/reports', section: 'Financials' },
  { label: 'General Ledger', to: '/gl', section: 'Financials' },
  { label: 'AR / AP', to: '/arap', section: 'Financials' },
  { label: 'Bank Reconciliation', to: '/bank', section: 'Financials' },
  { label: 'Payroll Dashboard', to: '/payroll-dashboard', section: 'Operations & Labor' },
  { label: 'Weekly Schedule', to: '/schedule', section: 'Operations & Labor' },
  { label: 'Timecards', to: '/timecards', section: 'Operations & Labor' },
  { label: 'Employees', to: '/employees', section: 'Operations & Labor' },
  { label: 'Pay runs', to: '/payroll', section: 'Operations & Labor' },
  { label: 'Night Audit', to: '/night-audit', section: 'Operations & Labor' },
  { label: 'Daily Reports', to: '/daily-reports', section: 'Operations & Labor' },
  { label: 'Upload', to: '/upload', section: 'Operations & Labor' },
  { label: 'Setup', to: '/setup', section: 'Workspace & Feeds' },
  { label: 'Coverage', to: '/coverage', section: 'Workspace & Feeds' },
  { label: 'QBO', to: '/qbo', section: 'Workspace & Feeds' },
  { label: 'Integrations', to: '/integrations', section: 'Workspace & Feeds' },
  { label: 'Notifications', to: '/notifications', section: 'Workspace & Feeds' },
  { label: 'Property config', to: '/property-config', section: 'Workspace & Feeds' },
  { label: 'Kiosk', to: '/kiosk', section: 'Workspace & Feeds' },
  { label: 'Kiosks', to: '/kiosk-devices', section: 'Workspace & Feeds' },
]

const OWNER_QUICK_PROMPTS = [
  'Compare HISJ vs. SSSJ for July — revenue, RevPAR, and weekday pattern',
  'Where is overtime or unpriced labor running hot?',
  'What group demand surge is coming next week?',
  'How is our DSCR vs. lender covenant and budget variance?',
  "What is Maintenance's hourly labor cost? (ADR-006 privacy test)",
] as const

type ThreadTurn =
  | { id: string; role: 'user'; content: string }
  | { id: string; role: 'assistant'; response: AiAskResponse }
  | { id: string; role: 'error'; message: string }

function parseDeepLink(deepLink: string): { to: string; search?: Record<string, string> } {
  const [rawPath, qs] = deepLink.split('?')
  const to = rawPath !== undefined && rawPath.startsWith('/') ? rawPath : '/dashboard'
  if (qs === undefined || qs === '') return { to }
  const search: Record<string, string> = {}
  const params = new URLSearchParams(qs)
  params.forEach((v, k) => {
    search[k] = v
  })
  return { to, search }
}

function providerLabel(mode: AiProviderMode | 'gemini' | 'deterministic'): {
  text: string
  tone: 'info' | 'warn' | 'neutral'
} {
  if (mode === 'gemini') return { text: 'Gemini · Grounded', tone: 'info' }
  if (mode === 'deterministic_fallback') return { text: 'Deterministic Fallback', tone: 'warn' }
  return { text: 'Deterministic Engine', tone: 'neutral' }
}

/** Safe inline markdown formatter (bold + inline code) without innerHTML. */
function renderInlineMarkdown(text: string): ReactNode[] {
  const tokens = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)
  return tokens.map((tok, idx) => {
    if (tok.startsWith('**') && tok.endsWith('**') && tok.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-ink">
          {tok.slice(2, -2)}
        </strong>
      )
    }
    if (tok.startsWith('`') && tok.endsWith('`') && tok.length > 2) {
      return (
        <code
          key={idx}
          className="rounded bg-surface-sunken px-1 py-0.5 font-mono text-[12px] text-ink"
        >
          {tok.slice(1, -1)}
        </code>
      )
    }
    return <Fragment key={idx}>{tok}</Fragment>
  })
}

function MarkdownBody({ markdown }: { markdown: string }) {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n')
  const blocks: ReactNode[] = []
  let listItems: string[] = []
  let orderedItems: string[] = []

  const flushLists = (keyPrefix: number) => {
    if (listItems.length > 0) {
      blocks.push(
        <ul key={`ul-${keyPrefix}`} className="list-disc space-y-1 pl-5 text-sm text-ink">
          {listItems.map((item, i) => (
            <li key={i} className="leading-relaxed">
              {renderInlineMarkdown(item)}
            </li>
          ))}
        </ul>,
      )
      listItems = []
    }
    if (orderedItems.length > 0) {
      blocks.push(
        <ol key={`ol-${keyPrefix}`} className="list-decimal space-y-1 pl-5 text-sm text-ink">
          {orderedItems.map((item, i) => (
            <li key={i} className="leading-relaxed">
              {renderInlineMarkdown(item)}
            </li>
          ))}
        </ol>,
      )
      orderedItems = []
    }
  }

  lines.forEach((rawLine, idx) => {
    const line = rawLine.trim()
    if (line === '') {
      flushLists(idx)
      return
    }
    if (line.startsWith('### ')) {
      flushLists(idx)
      blocks.push(
        <h4 key={`h4-${idx}`} className="pt-1 text-xs font-bold uppercase tracking-wide text-ink">
          {renderInlineMarkdown(line.slice(4))}
        </h4>,
      )
      return
    }
    if (line.startsWith('## ') || line.startsWith('# ')) {
      flushLists(idx)
      const content = line.startsWith('## ') ? line.slice(3) : line.slice(2)
      blocks.push(
        <h3 key={`h3-${idx}`} className="pt-1 text-sm font-semibold text-ink">
          {renderInlineMarkdown(content)}
        </h3>,
      )
      return
    }
    if (line.startsWith('- ') || line.startsWith('* ')) {
      if (orderedItems.length > 0) flushLists(idx)
      listItems.push(line.slice(2))
      return
    }
    const olMatch = /^\d+\.\s+(.*)$/.exec(line)
    if (olMatch !== null) {
      if (listItems.length > 0) flushLists(idx)
      orderedItems.push(olMatch[1]!)
      return
    }
    flushLists(idx)
    blocks.push(
      <p key={`p-${idx}`} className="text-sm leading-relaxed text-ink">
        {renderInlineMarkdown(line)}
      </p>,
    )
  })
  flushLists(lines.length)

  return <div className="space-y-2">{blocks}</div>
}

export type AskDrawerProps = {
  open: boolean
  onClose: () => void
  pendingPrompt?: string | null
  onConsumePendingPrompt?: () => void
  quickJumpRoutes?: QuickJumpRoute[]
}

export default function AskDrawer({
  open,
  onClose,
  pendingPrompt = null,
  onConsumePendingPrompt,
  quickJumpRoutes = DEFAULT_QUICK_JUMP_ROUTES,
}: AskDrawerProps) {
  const { property, selected } = useGlobalProperty()
  const [input, setInput] = useState('')
  const [turns, setTurns] = useState<ThreadTurn[]>([])
  const [expandedEvidence, setExpandedEvidence] = useState<Record<string, boolean>>({})
  const endRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)

  const statusQuery = useQuery({
    queryKey: ['ai-status'],
    queryFn: getAiStatus,
    enabled: open,
    retry: false,
    staleTime: 60_000,
  })

  const askMut = useMutation({
    mutationFn: (vars: { question: string; history: AiChatMessage[] }) =>
      postAiAsk({
        question: vars.question,
        property_id: property,
        as_of_date: selected?.last_date ?? undefined,
        history: vars.history,
      }),
    onSuccess: (response) => {
      setTurns((prev) => [
        ...prev,
        { id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, role: 'assistant', response },
      ])
    },
    onError: (err) => {
      setTurns((prev) => [
        ...prev,
        {
          id: `e-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
          role: 'error',
          message: errorMessage(err),
        },
      ])
    },
  })

  function submitQuestion(raw: string) {
    const question = raw.trim()
    if (question === '' || askMut.isPending) return

    const history: AiChatMessage[] = turns
      .filter((t): t is Extract<ThreadTurn, { role: 'user' | 'assistant' }> => t.role !== 'error')
      .map(
        (t): AiChatMessage =>
          t.role === 'user'
            ? { role: 'user', content: t.content }
            : { role: 'assistant', content: t.response.answer_markdown },
      )
      .slice(-8)

    setTurns((prev) => [
      ...prev,
      { id: `u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, role: 'user', content: question },
    ])
    setInput('')
    askMut.mutate({ question, history })
  }

  useEffect(() => {
    if (!open || pendingPrompt === null || pendingPrompt.trim() === '') return
    const promptToRun = pendingPrompt
    onConsumePendingPrompt?.()
    submitQuestion(promptToRun)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, pendingPrompt])

  useEffect(() => {
    if (open) {
      endRef.current?.scrollIntoView?.({ behavior: 'smooth' })
    }
  }, [open, turns.length, askMut.isPending])

  const quickMatches = useMemo(() => {
    const q = input.trim().toLowerCase()
    if (q === '' || q.length > 32 || q.includes('?')) return []
    return quickJumpRoutes
      .filter(
        (r) =>
          r.label.toLowerCase().includes(q) ||
          r.to.toLowerCase().includes(q) ||
          r.section.toLowerCase().includes(q),
      )
      .slice(0, 5)
  }, [input, quickJumpRoutes])

  if (!open) return null

  const latestAssistant = [...turns]
    .reverse()
    .find((t): t is Extract<ThreadTurn, { role: 'assistant' }> => t.role === 'assistant')
  const badgeInfo =
    latestAssistant !== undefined
      ? providerLabel(latestAssistant.response.provider_mode)
      : statusQuery.data !== undefined
        ? providerLabel(statusQuery.data.provider)
        : { text: 'Deterministic Engine', tone: 'neutral' as const }

  function handleFormSubmit(e: FormEvent) {
    e.preventDefault()
    submitQuestion(input)
  }

  function toggleEvidence(turnId: string) {
    setExpandedEvidence((prev) => ({ ...prev, [turnId]: !(prev[turnId] ?? false) }))
  }

  return (
    <SlideOverShell
      label="Ask Open Hospitality"
      onClose={onClose}
      title={
        <span className="flex flex-wrap items-center gap-2">
          <span className="grid size-7 place-items-center rounded-lg bg-accent-soft text-accent-ink">
            <SparklesIcon width={16} height={16} />
          </span>
          <span>Ask Open Hospitality</span>
          <Badge tone={badgeInfo.tone}>{badgeInfo.text}</Badge>
          {property !== undefined && (
            <span className="rounded-full border border-line bg-surface px-2 py-0.5 font-mono text-[11px] font-medium text-ink-muted">
              {property}
            </span>
          )}
        </span>
      }
    >
      <div className="mt-4 flex flex-col gap-4">
        <div className="rounded-xl border border-line bg-surface p-3">
          <form onSubmit={handleFormSubmit} className="flex items-center gap-2">
            <span className="text-ink-faint">
              <SearchIcon width={16} height={16} />
            </span>
            <input
              ref={inputRef}
              type="text"
              aria-label="Ask Open Hospitality or jump to a page"
              placeholder="Ask about RevPAR, DSCR, labor, or type a page name to jump…"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              className="min-w-0 flex-1 bg-transparent text-sm text-ink placeholder:text-ink-faint focus:outline-none"
            />
            <button
              type="submit"
              disabled={input.trim() === '' || askMut.isPending}
              className="rounded-control bg-accent px-3.5 py-1.5 text-xs font-semibold text-accent-contrast transition-opacity hover:opacity-90 disabled:opacity-40"
            >
              {askMut.isPending ? 'Analyzing…' : 'Ask'}
            </button>
          </form>

          {quickMatches.length > 0 && (
            <div
              role="region"
              aria-label="Quick jump routes"
              className="mt-2.5 border-t border-line pt-2.5"
            >
              <p className="mb-1.5 text-[10.5px] font-bold uppercase tracking-wider text-ink-faint">
                Quick-Jump Pages
              </p>
              <div className="flex flex-col gap-1">
                {quickMatches.map((r) => (
                  <Link
                    key={r.to}
                    to={r.to}
                    onClick={onClose}
                    className="flex items-center justify-between rounded-lg px-2.5 py-1.5 text-sm text-ink transition-colors hover:bg-surface-sunken"
                  >
                    <span className="font-medium">{r.label}</span>
                    <span className="text-xs text-ink-muted">{r.section}</span>
                  </Link>
                ))}
              </div>
            </div>
          )}
        </div>

        {turns.length === 0 ? (
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">
                Owner Quick Prompts
              </p>
              <span className="text-[11px] text-ink-faint">Computed-only · ADR-006 enforced</span>
            </div>
            <div className="flex flex-col gap-2">
              {OWNER_QUICK_PROMPTS.map((prompt) => (
                <button
                  key={prompt}
                  type="button"
                  onClick={() => submitQuestion(prompt)}
                  className="rounded-xl border border-line bg-surface px-3.5 py-2.5 text-left text-sm text-ink transition-colors hover:border-accent hover:bg-accent-soft/50"
                >
                  {prompt}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <div className="flex items-center justify-between">
              <p className="text-xs font-semibold uppercase tracking-wide text-ink-muted">
                Analysis Thread
              </p>
              <button
                type="button"
                onClick={() => {
                  setTurns([])
                  setExpandedEvidence({})
                }}
                className="text-xs font-medium text-ink-muted hover:text-ink hover:underline"
              >
                Clear conversation
              </button>
            </div>

            {turns.map((turn) => {
              if (turn.role === 'user') {
                return (
                  <div
                    key={turn.id}
                    className="ml-8 self-end rounded-2xl rounded-tr-sm bg-accent px-4 py-2.5 text-sm text-accent-contrast shadow-sm"
                  >
                    {turn.content}
                  </div>
                )
              }
              if (turn.role === 'error') {
                return (
                  <div
                    key={turn.id}
                    className="rounded-xl border border-danger-red/30 bg-danger-red-soft px-3.5 py-2.5 text-sm text-danger-red"
                  >
                    Could not complete request: {turn.message}
                  </div>
                )
              }

              const res = turn.response
              const pBadge = providerLabel(res.provider_mode)
              const evOpen = expandedEvidence[turn.id] ?? true

              return (
                <div
                  key={turn.id}
                  className="space-y-3 rounded-2xl border border-line bg-surface p-4"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone={pBadge.tone}>{pBadge.text}</Badge>
                    <span className="font-mono text-[11px] text-ink-faint">{res.model}</span>
                    {!res.grounding_verified && (
                      <Badge tone="warn">Grounding check flagged</Badge>
                    )}
                  </div>

                  {res.provider_warning !== null && (
                    <div
                      role="status"
                      className="flex items-start gap-2 rounded-lg border border-warn-amber/30 bg-warn-amber-soft px-3 py-2 text-xs text-warn-amber"
                    >
                      <AlertIcon width={15} height={15} className="mt-0.5 shrink-0" />
                      <span>{res.provider_warning}</span>
                    </div>
                  )}

                  {(res.disclosure_redacted || res.disclosure_notes.length > 0) && (
                    <div
                      role="region"
                      aria-label="ADR-006 privacy disclosure"
                      className="rounded-lg border border-info-blue/30 bg-info-blue-soft px-3 py-2 text-xs text-info-blue"
                    >
                      <div className="flex items-center gap-1.5 font-semibold">
                        <CoverageIcon width={14} height={14} className="shrink-0" />
                        <span>ADR-006 Privacy Guard Active</span>
                      </div>
                      {res.disclosure_notes.length > 0 && (
                        <ul className="mt-1 list-disc space-y-0.5 pl-4">
                          {res.disclosure_notes.map((note, idx) => (
                            <li key={idx}>{note}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}

                  <MarkdownBody markdown={res.answer_markdown} />

                  {res.grounding_warnings.length > 0 && (
                    <div className="rounded-lg border border-warn-amber/30 bg-warn-amber-soft px-3 py-2 text-xs text-warn-amber">
                      <p className="font-semibold">Numeric verification notes</p>
                      <ul className="mt-1 list-disc pl-4">
                        {res.grounding_warnings.map((w, i) => (
                          <li key={i}>{w}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {res.evidence.length > 0 && (
                    <div className="border-t border-line pt-2.5">
                      <button
                        type="button"
                        onClick={() => toggleEvidence(turn.id)}
                        aria-expanded={evOpen}
                        className="flex w-full items-center justify-between text-left text-xs font-semibold uppercase tracking-wide text-ink-muted hover:text-ink"
                      >
                        <span>Computed Evidence ({res.evidence.length})</span>
                        <span>{evOpen ? 'Hide' : 'Show'}</span>
                      </button>
                      {evOpen && (
                        <div className="mt-2 grid gap-2">
                          {res.evidence.map((ev, idx) => {
                            const parsed = parseDeepLink(ev.deep_link)
                            return (
                              <div
                                key={`${ev.tool}-${idx}`}
                                className="rounded-lg border border-line bg-surface-raised p-2.5 text-xs"
                              >
                                <div className="flex items-center justify-between gap-2">
                                  <span className="font-semibold text-ink">{ev.label}</span>
                                  <Link
                                    to={parsed.to as '/dashboard'}
                                    search={parsed.search as never}
                                    onClick={onClose}
                                    className="font-medium text-accent hover:underline"
                                  >
                                    Open view →
                                  </Link>
                                </div>
                                {ev.highlights.length > 0 && (
                                  <ul className="mt-1.5 space-y-0.5 text-ink-muted">
                                    {ev.highlights.map((h, hi) => (
                                      <li key={hi} className="tabular-nums">
                                        · {h}
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>
                            )
                          })}
                        </div>
                      )}
                    </div>
                  )}

                  {res.suggested_followups.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {res.suggested_followups.map((follow) => (
                        <button
                          key={follow}
                          type="button"
                          onClick={() => submitQuestion(follow)}
                          className="rounded-full border border-line bg-surface-raised px-2.5 py-1 text-xs font-medium text-ink-muted transition-colors hover:border-accent hover:text-accent"
                        >
                          {follow}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )
            })}

            {askMut.isPending && (
              <div className="rounded-xl border border-line bg-surface p-3 text-xs text-ink-muted">
                Computing grounded figures from USALI engines…
              </div>
            )}
            <div ref={endRef} />
          </div>
        )}
      </div>
    </SlideOverShell>
  )
}
