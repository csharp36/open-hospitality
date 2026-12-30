// App shell: collapsible left sidebar (brand, sectioned nav, user card) plus a
// top bar holding the mobile menu button and a search stub. Everything is
// token-based (surface/ink/accent/nav-active) so dark mode needs no variants,
// and the whole chrome is print:hidden — the wall-grid print view
// (SchedulePage) shows ONLY the week grid.
//
// Nav is grouped: Dashboard on top, then Setup, then Employee Management,
// then Accounting.
// `soon: true` items are visible-but-inert placeholders for pages that land
// later. Collapsed mode keeps every control's accessible name: labels go
// sr-only (never unmounted), so tests and screen readers see the same nav.
// The Setup link is the one nav entry whose accessible name carries data —
// match it with { name: /^Setup/ } unless you are pinning the count.

import {
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  type ComponentType,
  type SVGProps,
} from 'react'
import { Link, Outlet, useRouterState } from '@tanstack/react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { currentTheme, toggleTheme, type Theme } from './lib/theme'
import { GlobalPropertyProvider } from './lib/GlobalPropertyProvider'
import { useGlobalProperty } from './lib/propertyContext'
import { AiDrawerProvider, useAiDrawer } from './lib/aiDrawerContext'
import { hasRole } from './lib/roles'
import {
  clearSupportSession,
  getSupportSession,
  subscribeSupportSession,
} from './lib/supportSession'
import { badgeLabel, useChecklist, type ChecklistBadge } from './lib/useChecklist'
import { useAuth } from './auth/authContext'
import { endSupportSession, getInboxItems, getMe } from './api/client'
import type { Me } from './api/types'
import AskDrawer, { type QuickJumpRoute } from './components/AskDrawer'
import BuildStamp from './components/BuildStamp'
import OrgPicker from './components/OrgPicker'
import { badgeToneClasses } from './lib/badgeTones'
import {
  BankIcon,
  BanknoteIcon,
  BellIcon,
  BuildingIcon,
  CalendarIcon,
  ChecklistIcon,
  ClockIcon,
  CloseIcon,
  CollapseIcon,
  CoverageIcon,
  ExpandIcon,
  FileIcon,
  GaugeIcon,
  GridIcon,
  KioskIcon,
  LayersIcon,
  LogoutIcon,
  MenuIcon,
  MoonIcon,
  PeopleIcon,
  ReportsIcon,
  SparklesIcon,
  StatementIcon,
  SyncIcon,
  TargetIcon,
  TrendUpIcon,
  UploadIcon,
  WalletIcon,
} from './components/icons'

type IconComponent = ComponentType<SVGProps<SVGSVGElement>>

const COLLAPSED_KEY = 'usali.sidebar-collapsed'

// Keycloak realm Account Console — lets operators register or manage Passkeys
// (TouchID, FaceID, security keys) directly against the configured OIDC realm.
const OIDC_AUTHORITY: string =
  import.meta.env.VITE_OIDC_AUTHORITY ?? 'http://localhost:9080/realms/usali'
const ACCOUNT_SECURITY_URL = `${OIDC_AUTHORITY.replace(/\/$/, '')}/account/#/account-security/signing-in`

// Nav entries that carry ambient badges, named once rather than spelled twice.
const SETUP_PATH = '/setup'
const INBOX_PATH = '/inbox'

function InboxIcon(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={18}
      height={18}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      <path d="M4 12h4.2a1 1 0 0 1 .9.55l1 2a1 1 0 0 0 .9.55h2a1 1 0 0 0 .9-.55l1-2a1 1 0 0 1 .9-.55H20" />
      <path d="M5.5 5h13a1.5 1.5 0 0 1 1.48 1.25L21 12.5V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5.5l1.02-6.25A1.5 1.5 0 0 1 5.5 5z" />
    </svg>
  )
}

function BenchmarkIcon(props: SVGProps<SVGSVGElement>) {
  return (
    <svg
      viewBox="0 0 24 24"
      width={18}
      height={18}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      {...props}
    >
      <path d="M3 12h18" strokeDasharray="2.5 2.5" />
      <path d="M4 17l5-7 4 3 7-8" />
      <circle cx="9" cy="10" r="1.4" fill="currentColor" stroke="none" />
      <circle cx="13" cy="13" r="1.4" fill="currentColor" stroke="none" />
      <circle cx="20" cy="5" r="1.4" fill="currentColor" stroke="none" />
    </svg>
  )
}

// `show` gates by role exactly as the old top bar did — the link is a
// convenience; enforcement stays server-side. `soon` renders a muted,
// non-interactive placeholder, and does NOT exempt an item from `show`:
// showing someone a coming-soon entry for work their role will never do is a
// promise the product cannot keep.
type NavItem = {
  labelKey: string
  icon: IconComponent
  to?: string
  exact?: boolean
  soon?: boolean
  show?: (me: Me | undefined) => boolean
}

type NavSection = {
  labelKey: string | null
  items: NavItem[]
}

const isScheduler = (me: Me | undefined) => hasRole(me, 'org_admin', 'property_gm')
const isPayroll = (me: Me | undefined) => hasRole(me, 'payroll_admin')
// org_admin ONLY: the API is require_grants(ORG_ADMIN), stricter than
// isScheduler, and a nav entry is a promise about what this account can do.
const isOrgAdmin = (me: Me | undefined) => hasRole(me, 'org_admin')

const SECTIONS: NavSection[] = [
  {
    labelKey: 'sections.executive',
    items: [
      { to: '/dashboard', labelKey: 'items.dashboard', icon: GaugeIcon },
      { to: '/portfolio', labelKey: 'items.portfolio', icon: BuildingIcon },
      { to: '/performance', labelKey: 'items.performance', icon: TrendUpIcon },
      { to: '/benchmarks', labelKey: 'items.benchmarks', icon: BenchmarkIcon },
      { to: '/bridge', labelKey: 'items.bridge', icon: LayersIcon },
    ],
  },
  {
    labelKey: 'sections.financials',
    items: [
      { to: '/sos', labelKey: 'items.sos', icon: StatementIcon, exact: true },
      { to: '/budgets', labelKey: 'items.budgets', icon: TargetIcon },
      { to: '/reports', labelKey: 'items.reports', icon: ReportsIcon },
      { to: '/gl', labelKey: 'items.gl', icon: BankIcon },
      { to: '/arap', labelKey: 'items.arap', icon: WalletIcon },
      { to: '/bank', labelKey: 'items.bank', icon: BanknoteIcon },
    ],
  },
  {
    labelKey: 'sections.operationsLabor',
    items: [
      { to: '/payroll-dashboard', labelKey: 'items.payrollDashboard', icon: GridIcon },
      // The schedule page IS the weekly schedule — one entry, not a live route
      // beside a placeholder promising the same thing.
      { to: '/schedule', labelKey: 'items.schedule', icon: CalendarIcon, show: isScheduler },
      { to: '/timecards', labelKey: 'items.timecards', icon: ClockIcon, show: isScheduler },
      { to: '/employees', labelKey: 'items.employees', icon: PeopleIcon, show: isScheduler },
      { to: '/payroll', labelKey: 'items.payRuns', icon: BanknoteIcon, show: isPayroll },
      // Payroll-gated even though it is only a placeholder: a nav entry is a
      // promise about what this account can do, and a GM will never be the one
      // setting compensation.
      { labelKey: 'items.payrollCompensation', icon: WalletIcon, soon: true, show: isPayroll },
      { to: '/night-audit', labelKey: 'items.nightAudit', icon: MoonIcon, show: isScheduler },
      { to: '/daily-reports', labelKey: 'items.dailyReports', icon: FileIcon },
      { to: '/upload', labelKey: 'items.upload', icon: UploadIcon },
    ],
  },
  {
    labelKey: 'sections.workspaceFeeds',
    items: [
      { to: SETUP_PATH, labelKey: 'items.setup', icon: ChecklistIcon },
      { to: INBOX_PATH, labelKey: 'items.inbox', icon: InboxIcon, show: isOrgAdmin },
      { to: '/coverage', labelKey: 'items.coverage', icon: CoverageIcon },
      { to: '/qbo', labelKey: 'items.qbo', icon: SyncIcon },
      { to: '/integrations', labelKey: 'items.integrations', icon: SyncIcon, show: isOrgAdmin },
      { to: '/billing', labelKey: 'items.billing', icon: WalletIcon, show: isOrgAdmin },
      { to: '/notifications', labelKey: 'items.notifications', icon: BellIcon },
      { to: '/property-config', labelKey: 'items.propertyConfig', icon: FileIcon, show: isScheduler },
      { to: '/kiosk', labelKey: 'items.kiosk', icon: KioskIcon },
      { to: '/kiosk-devices', labelKey: 'items.kiosks', icon: KioskIcon, show: isScheduler },
      {
        to: '/support',
        labelKey: 'items.support',
        icon: CoverageIcon,
        show: (me) => hasRole(me, 'org_admin', 'platform_support'),
      },
    ],
  },
]

const ROLE_LABELS: [string, string][] = [
  ['org_admin', 'Org Admin'],
  ['property_gm', 'Property GM'],
  ['payroll_admin', 'Payroll Admin'],
  ['accountant', 'Accountant'],
  ['department_manager', 'Dept Manager'],
  ['platform_support', 'Platform Support'],
]

function primaryRoleLabel(me: Me | undefined): string | null {
  if (me === undefined) return null
  const found = ROLE_LABELS.find(([role]) => hasRole(me, role))
  return found === undefined ? null : found[1]
}

// The pill is a glyph: '!' is punctuation and most screen readers announce
// nothing for it at default verbosity, so on its own the one state
// `badgeLabel` exists to signal would reach a screen-reader user as a bare
// "Setup". `title` cannot stand in — on a span that already has text it is not
// the accessible name, is not reliably announced, and is unreachable on touch.
// So the sentence goes into the link's `aria-label` (see `setupLinkName`) and the
// pill is hidden from the tree as the duplicate it is.
function SetupBadge({ badge, collapsed }: { badge: ChecklistBadge; collapsed: boolean }) {
  return (
    <span
      data-testid="setup-badge"
      aria-hidden="true"
      title={badge.title}
      // Collapsed, the rail centres a single chip per row; an `ml-auto` pill
      // would eat the free space and drag the Setup icon off that centreline,
      // so it leaves the flow and sits over the chip's corner instead
      // (`itemBase` is already `relative`).
      className={`rounded-full px-1.5 py-0.5 text-[10px] font-bold ${badgeToneClasses[badge.tone]} ${
        collapsed ? 'absolute right-1 top-0.5' : 'ml-auto'
      }`}
    >
      {badge.text}
    </span>
  )
}

/**
 * The Setup link's accessible name: the visible label first, so Label-in-Name
 * (WCAG 2.5.3) still holds and "click Setup" still works by voice.
 *
 * `aria-label` rather than an sr-only sibling carrying the same sentence, for
 * two reasons.
 *
 * sr-only text is real text: three suites mount this shell, and two of them
 * query the checklist wording with `getByText`, which does not care that a
 * node is visually hidden. Putting the words in the name only — never in the
 * document — keeps the sidebar out of their results.
 *
 * And the two variants do not even agree on the name. In a browser they do:
 * Tailwind's sr-only sets position:absolute, which blockifies computed
 * display, so the accname algorithm inserts a separator. In jsdom no
 * stylesheet loads, the span stays display:inline, and the sr-only variant
 * computes "Setup3 items still to set up". `aria-label` is the only variant
 * whose name is the same in the tests and in the product — which is the
 * promise the header of this file makes.
 */
function setupLinkName(label: string, badge: ChecklistBadge | null): string | undefined {
  // Colon, not a space: it gives a screen reader a prosodic break instead of
  // a run-on, and `label` still prefixes the name, so Label-in-Name holds.
  return badge === null ? undefined : `${label}: ${badge.title}`
}

function InboxBadge({ count, collapsed }: { count: number; collapsed: boolean }) {
  const label = `${count} ${count === 1 ? 'item' : 'items'} need attention`
  return (
    <span
      data-testid="inbox-badge"
      aria-hidden="true"
      title={label}
      className={`rounded-full px-1.5 py-0.5 text-[10px] font-bold ${badgeToneClasses.warn} ${
        collapsed ? 'absolute right-1 top-0.5' : 'ml-auto'
      }`}
    >
      {count > 99 ? '99+' : count}
    </span>
  )
}

function inboxLinkName(label: string, count: number): string | undefined {
  if (count <= 0) return undefined
  return `${label}: ${count} ${count === 1 ? 'item' : 'items'} need attention`
}

function SidebarContent({
  me,
  theme,
  onToggleTheme,
  username,
  onLogout,
  onNavigate,
  collapsed = false,
  onToggleCollapse,
}: {
  me: Me | undefined
  theme: Theme
  onToggleTheme: () => void
  username: string | undefined
  onLogout: () => void
  onNavigate?: () => void
  collapsed?: boolean
  onToggleCollapse?: () => void
}) {
  const { t } = useTranslation('nav')
  const roleLabel = primaryRoleLabel(me)
  const initials = (username ?? '?').slice(0, 2).toUpperCase()
  // The mobile drawer mounts a second copy of this component while it is open;
  // TanStack dedupes on the shared key, so that is still one fetch.
  //
  // No badge until the first successful read: it is an ambient pointer and
  // cannot honestly report a number it does not have. A *later* background
  // failure keeps the last-known count rather than flickering the pointer off
  // — TanStack retains `data`, and that is deliberate. Either way the loud
  // failure belongs on /setup, which is where the operator went to find out.
  const checklist = useChecklist()
  const badge = checklist.data === undefined ? null : badgeLabel(checklist.data)

  const canViewInbox = isOrgAdmin(me)
  const inboxSummary = useQuery({
    queryKey: ['inbox-badge'],
    queryFn: () => getInboxItems({ limit: 1 }),
    enabled: canViewInbox,
    staleTime: 60_000,
  })
  const inboxAttentionCount = inboxSummary.data?.counts.needs_attention ?? 0

  const itemBase = `group relative flex w-full items-center gap-2.5 rounded-lg py-[7px] text-sm font-medium transition-colors ${
    collapsed ? 'justify-center px-2' : 'pl-2 pr-2.5'
  }`
  const chipBase = 'grid size-7 shrink-0 place-items-center rounded-md transition-colors'
  const navLink = `${itemBase} text-ink-muted hover:bg-surface-sunken hover:text-ink`
  const navLinkActive = {
    className: `${itemBase} bg-nav-active font-semibold text-nav-active-ink before:absolute before:-left-2 before:top-1/2 before:h-[18px] before:w-[3px] before:-translate-y-1/2 before:rounded-full before:bg-accent`,
  }
  const labelClass = collapsed ? 'sr-only' : 'min-w-0 flex-1 truncate text-left'

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div
        className={
          collapsed
            ? 'flex flex-col items-center gap-1 px-2 pb-2 pt-4'
            : 'flex items-start justify-between px-4 pb-2 pt-4'
        }
      >
        <div className={collapsed ? 'text-center' : ''}>
          <span className="block text-lg font-semibold leading-tight tracking-tight">
            <span aria-hidden="true" className="text-accent">
              ◆
            </span>
            <span className={collapsed ? 'sr-only' : ''}>
              {' '}
              <span className="text-accent">Open</span> Hospitality
            </span>
          </span>
          <span
            className={
              collapsed
                ? 'sr-only'
                : 'block pl-5 text-[11px] font-semibold uppercase tracking-widest text-ink-faint'
            }
          >
            Hospitality Ops
          </span>
        </div>
        {onToggleCollapse !== undefined && (
          <button
            type="button"
            aria-label={collapsed ? t('expandSidebar') : t('collapseSidebar')}
            aria-expanded={!collapsed}
            title={collapsed ? t('expandSidebar') : t('collapseSidebar')}
            onClick={onToggleCollapse}
            className="rounded-lg p-1.5 text-ink-faint hover:bg-surface-sunken hover:text-ink"
          >
            {collapsed ? <ExpandIcon /> : <CollapseIcon />}
          </button>
        )}
      </div>

      <nav aria-label="Primary" className="min-h-0 flex-1 overflow-y-auto px-3 pb-2">
        {SECTIONS.map((section, si) => {
          const visible = section.items.filter((e) => e.show === undefined || e.show(me))
          if (visible.length === 0) return null
          const sectionLabel = section.labelKey !== null ? t(section.labelKey) : null
          return (
            <div key={section.labelKey ?? `sec-${si}`}>
              {sectionLabel !== null &&
                (collapsed ? (
                  <div aria-hidden="true" className="mx-1 my-3 border-t border-line" />
                ) : (
                  <p className="mb-1 mt-5 flex items-center gap-2 px-2 text-[10.5px] font-bold uppercase tracking-[0.14em] text-ink-faint">
                    <span
                      aria-hidden="true"
                      className="inline-block size-1.5 rounded-full bg-accent/70"
                    />
                    {sectionLabel}
                    <span aria-hidden="true" className="h-px flex-1 bg-line" />
                  </p>
                ))}
              <div className="flex flex-col gap-0.5">
                {visible.map((e) => {
                  const IconGlyph = e.icon
                  const itemLabel = t(e.labelKey)
                  if (e.soon === true || e.to === undefined) {
                    return (
                      <span
                        key={e.labelKey}
                        aria-disabled="true"
                        title={collapsed ? `${itemLabel} (soon)` : undefined}
                        className={`${itemBase} cursor-default text-ink-faint`}
                      >
                        <span className={chipBase}>
                          <IconGlyph className="shrink-0" />
                        </span>
                        <span className={labelClass}>{itemLabel}</span>
                        {!collapsed && (
                          <span className="rounded-full bg-surface-sunken px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide">
                            {t('soon')}
                          </span>
                        )}
                      </span>
                    )
                  }
                  const isSetup = e.to === SETUP_PATH
                  const isInbox = e.to === INBOX_PATH
                  const ariaLabel = isSetup
                    ? setupLinkName(itemLabel, badge)
                    : isInbox
                      ? inboxLinkName(itemLabel, inboxAttentionCount)
                      : undefined
                  return (
                    <Link
                      key={e.to}
                      to={e.to}
                      className={navLink}
                      activeProps={navLinkActive}
                      activeOptions={e.exact === true ? { exact: true } : undefined}
                      onClick={onNavigate}
                      title={collapsed ? itemLabel : undefined}
                      aria-label={ariaLabel}
                    >
                      <span className={`${chipBase} group-hover:text-accent`}>
                        <IconGlyph className="shrink-0" />
                      </span>
                      <span className={labelClass}>{itemLabel}</span>
                      {/* Deliberately NOT inside `labelClass`: collapsed, the
                          count is the only thing still pointing at setup. */}
                      {isSetup && badge !== null && (
                        <SetupBadge badge={badge} collapsed={collapsed} />
                      )}
                      {isInbox && inboxAttentionCount > 0 && (
                        <InboxBadge count={inboxAttentionCount} collapsed={collapsed} />
                      )}
                    </Link>
                  )
                })}
              </div>
            </div>
          )
        })}
      </nav>

      <div className="border-t border-line p-3">
        <div
          className={`flex items-center gap-3 rounded-lg border border-line bg-surface p-2.5 ${
            collapsed ? 'flex-col gap-2 p-2' : ''
          }`}
        >
          <span
            aria-hidden="true"
            title={collapsed ? username : undefined}
            className="grid size-9 shrink-0 place-items-center rounded-full bg-accent-soft text-sm font-bold text-accent-ink"
          >
            {initials}
          </span>
          <span className={collapsed ? 'sr-only' : 'min-w-0 flex-1'}>
            <span className="block truncate text-sm font-semibold text-ink">{username ?? '—'}</span>
            <span className="block truncate text-xs text-ink-muted">{roleLabel ?? 'Operator'}</span>
          </span>
          <button
            type="button"
            aria-label={t('toggleDarkMode')}
            aria-pressed={theme === 'dark'}
            title={t('toggleDarkMode')}
            onClick={onToggleTheme}
            className="rounded-full px-1.5 py-0.5 text-base leading-none text-ink-muted hover:bg-surface-sunken hover:text-ink"
          >
            {theme === 'dark' ? '☀' : '☾'}
          </button>
        </div>
        <a
          href={ACCOUNT_SECURITY_URL}
          target="_blank"
          rel="noopener noreferrer"
          title={collapsed ? t('passkeysSecurity') : undefined}
          className={`${navLink} mt-1 justify-center`}
        >
          <CoverageIcon className="shrink-0" />
          <span className={collapsed ? 'sr-only' : ''}>{t('passkeysSecurity')}</span>
        </a>
        <button
          type="button"
          onClick={onLogout}
          aria-label={t('signOut')}
          title={t('signOut')}
          className={`${navLink} mt-1 justify-center`}
        >
          <LogoutIcon className="shrink-0" />
          <span className={collapsed ? 'sr-only' : ''}>{t('signOut')}</span>
        </button>
        <BuildStamp collapsed={collapsed} />
      </div>
    </div>
  )
}

// Org-wide pages span every property in the active organization, so the
// single-property top-bar dropdown is replaced with an honest org-scope pill
// rather than showing a clickable switcher that does nothing on that route.
// `/inbox` portals its own `All properties` + per-property filter right into
// `#topbar-slot`, so the default dropdown yields the top-bar slot to it.
const ORG_WIDE_ROUTES = new Set([
  '/portfolio',
  '/billing',
  '/support',
  '/setup',
  '/integrations',
])

function GlobalPropertySelect() {
  const pathname = useRouterState({ select: (s) => s.location.pathname })
  const { property, setProperty, properties } = useGlobalProperty()
  if (pathname === '/inbox') return null
  if (ORG_WIDE_ROUTES.has(pathname)) {
    return (
      <span
        title="This view spans all properties in your organization"
        className="rounded-full border border-line bg-surface-sunken px-3 py-1.5 text-xs font-medium text-ink-muted"
      >
        All properties · Org
      </span>
    )
  }
  if (properties === undefined || properties.length === 0) return null
  return (
    <select
      aria-label="Active property"
      title="Property (applies across the app)"
      className="rounded-full border border-line bg-surface px-3 py-1.5 text-sm font-medium text-ink"
      value={property ?? ''}
      onChange={(e) => setProperty(e.target.value)}
    >
      {properties.map((p) => (
        <option key={`${p.property_id}|${p.pms_source}`} value={p.property_id}>
          {p.property_id} — {p.pms_source}
        </option>
      ))}
    </select>
  )
}

function AskTopBarButton() {
  const { isOpen, openAskDrawer, closeAskDrawer } = useAiDrawer()

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        if (isOpen) closeAskDrawer()
        else openAskDrawer()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [isOpen, openAskDrawer, closeAskDrawer])

  return (
    <button
      type="button"
      onClick={() => openAskDrawer()}
      aria-label="Ask Open Hospitality or jump to a page"
      className="group flex max-w-md flex-1 items-center gap-2.5 rounded-full border border-line bg-surface px-3.5 py-1.5 text-left text-sm text-ink-muted transition-colors hover:border-accent/60 hover:bg-surface-raised hover:text-ink"
    >
      <SparklesIcon width={16} height={16} className="shrink-0 text-accent" />
      <span className="min-w-0 flex-1 truncate">
        Ask Open Hospitality or jump to a page…
      </span>
      <kbd className="hidden shrink-0 rounded-md border border-line bg-surface-raised px-1.5 py-0.5 font-mono text-[10.5px] font-semibold text-ink-faint group-hover:border-accent/40 group-hover:text-accent sm:inline-block">
        ⌘K
      </kbd>
    </button>
  )
}

function formatSupportExpiry(iso: string): string {
  const ms = Date.parse(iso)
  if (Number.isNaN(ms)) return iso
  return new Date(ms).toLocaleTimeString(undefined, {
    hour: 'numeric',
    minute: '2-digit',
  })
}

function SupportSessionBanner() {
  const session = useSyncExternalStore(subscribeSupportSession, getSupportSession)
  const queryClient = useQueryClient()
  const [ending, setEnding] = useState(false)

  useEffect(() => {
    if (session === null) return
    const remainingMs = Date.parse(session.expires_at) - Date.now()
    if (Number.isNaN(remainingMs) || remainingMs <= 0) {
      clearSupportSession()
      return
    }
    const clampedMs = Math.min(remainingMs, 2_147_483_647)
    const timer = window.setTimeout(() => {
      clearSupportSession()
      void queryClient.invalidateQueries()
    }, clampedMs)
    return () => window.clearTimeout(timer)
  }, [session, queryClient])

  if (session === null) return null

  const scopeLabel = session.scope === 'read_only' ? 'Read-Only' : 'Read+Write'

  async function handleEndSession() {
    setEnding(true)
    try {
      await endSupportSession()
    } catch {
      // Clear tab session even if the grant was already revoked or expired.
    } finally {
      clearSupportSession()
      void queryClient.invalidateQueries()
      setEnding(false)
    }
  }

  return (
    <div
      role="status"
      aria-label="Active support session"
      className="flex flex-wrap items-center justify-between gap-3 border-b border-warn-amber/40 bg-warn-amber-soft px-4 py-2 text-xs font-semibold text-warn-amber md:px-6 print:hidden"
    >
      <span className="min-w-0">
        SUPPORT SESSION · {session.org_name} ({session.org_alias}) · {scopeLabel} · Expires{' '}
        {formatSupportExpiry(session.expires_at)}
      </span>
      <button
        type="button"
        disabled={ending}
        onClick={() => void handleEndSession()}
        className="shrink-0 rounded-control border border-warn-amber/50 bg-surface-raised px-2.5 py-1 text-xs font-semibold text-ink hover:bg-surface-sunken disabled:opacity-50"
      >
        {ending ? 'Ending…' : 'End session'}
      </button>
    </div>
  )
}

function AskDrawerHost({ quickJumpRoutes }: { quickJumpRoutes: QuickJumpRoute[] }) {
  const { isOpen, pendingPrompt, closeAskDrawer, consumePendingPrompt } = useAiDrawer()
  return (
    <AskDrawer
      open={isOpen}
      onClose={closeAskDrawer}
      pendingPrompt={pendingPrompt}
      onConsumePendingPrompt={consumePendingPrompt}
      quickJumpRoutes={quickJumpRoutes}
    />
  )
}

export default function Layout() {
  const { t } = useTranslation('nav')
  const [theme, setTheme] = useState<Theme>(currentTheme)
  const [menuOpen, setMenuOpen] = useState(false)
  const [collapsed, setCollapsed] = useState<boolean>(
    () => localStorage.getItem(COLLAPSED_KEY) === '1',
  )
  const { user, logout } = useAuth()
  const me = useQuery({ queryKey: ['me'], queryFn: getMe })
  const username = user?.profile.preferred_username

  const quickJumpRoutes: QuickJumpRoute[] = useMemo(() => {
    const out: QuickJumpRoute[] = []
    for (const sec of SECTIONS) {
      const sectionName = sec.labelKey !== null ? t(sec.labelKey) : 'Navigation'
      for (const item of sec.items) {
        if (item.soon === true || item.to === undefined) continue
        if (item.show !== undefined && !item.show(me.data)) continue
        out.push({ label: t(item.labelKey), to: item.to, section: sectionName })
      }
    }
    return out
  }, [me.data, t])

  function handleToggleCollapse() {
    setCollapsed((prev) => {
      const next = !prev
      localStorage.setItem(COLLAPSED_KEY, next ? '1' : '0')
      return next
    })
  }

  const sidebarProps = {
    me: me.data,
    theme,
    onToggleTheme: () => setTheme(toggleTheme()),
    username,
    onLogout: () => logout(),
  }

  return (
    <GlobalPropertyProvider>
      <AiDrawerProvider>
        <div
          className={`min-h-screen transition-[grid-template-columns] duration-200 md:grid ${
            collapsed ? 'md:grid-cols-[4.75rem_minmax(0,1fr)]' : 'md:grid-cols-[16.5rem_minmax(0,1fr)]'
          }`}
        >
          <aside className="sticky top-0 hidden h-screen border-r border-line bg-surface-raised md:block print:hidden">
            <SidebarContent
              {...sidebarProps}
              collapsed={collapsed}
              onToggleCollapse={handleToggleCollapse}
            />
          </aside>

          {menuOpen && (
            <div className="fixed inset-0 z-40 md:hidden print:hidden">
              <button
                type="button"
                aria-label="Close menu"
                className="absolute inset-0 bg-scrim"
                onClick={() => setMenuOpen(false)}
              />
              <div className="absolute inset-y-0 left-0 flex w-72 max-w-[85vw] flex-col bg-surface-raised shadow-overlay">
                <div className="flex justify-end p-2">
                  <button
                    type="button"
                    aria-label="Close menu"
                    onClick={() => setMenuOpen(false)}
                    className="rounded-lg p-2 text-ink-muted hover:bg-surface-sunken hover:text-ink"
                  >
                    <CloseIcon />
                  </button>
                </div>
                <div className="min-h-0 flex-1">
                  <SidebarContent {...sidebarProps} onNavigate={() => setMenuOpen(false)} />
                </div>
              </div>
            </div>
          )}

          <div className="min-w-0">
            <SupportSessionBanner />
            <header className="flex items-center gap-3 border-b border-line bg-surface-raised px-4 py-2.5 md:px-6 print:hidden">
              <button
                type="button"
                aria-label="Open menu"
                onClick={() => setMenuOpen(true)}
                className="rounded-lg p-2 text-ink-muted hover:bg-surface-sunken hover:text-ink md:hidden"
              >
                <MenuIcon />
              </button>
              <AskTopBarButton />
              {/* Active org then property — the two selectors that scope every
                  page, outermost first: an org switch invalidates the property. */}
              <div className="ml-auto flex items-center gap-3">
                <OrgPicker />
                <GlobalPropertySelect />
                {/* Pages portal their contextual filters here. */}
                <div id="topbar-slot" className="flex items-center gap-3" />
              </div>
            </header>
            <main className="mx-auto w-full max-w-[96rem] px-6 py-6">
              <Outlet />
            </main>
          </div>
        </div>
        <AskDrawerHost quickJumpRoutes={quickJumpRoutes} />
      </AiDrawerProvider>
    </GlobalPropertyProvider>
  )
}
