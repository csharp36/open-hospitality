// Code-based TanStack Router shell: five routes under a shared top-nav layout.
// `createAppRouter` takes an optional history so tests can drive a memory
// history while main.tsx uses the browser default.

import {
  createRootRoute,
  createRoute,
  createRouter,
  redirect,
  type RouterHistory,
} from '@tanstack/react-router'

import { EDITIONS } from './lib/editions'
import { lastRoute } from './lib/lastRoute'
import DashboardPage from './pages/DashboardPage'
import SosPage from './pages/SosPage'
import CoveragePage from './pages/CoveragePage'
import UploadPage from './pages/UploadPage'
import ReportsPage from './pages/ReportsPage'
import QboPage from './pages/QboPage'
import EmployeesPage from './pages/EmployeesPage'
import KioskDevicesPage from './pages/KioskDevicesPage'
import KioskPage from './pages/KioskPage'
import PropertyConfigPage from './pages/PropertyConfigPage'
import ChecklistPage from './pages/ChecklistPage'
import IntegrationsPage from './pages/IntegrationsPage'
import NightAuditPage from './pages/NightAuditPage'
import PerformancePage from './pages/PerformancePage'
import BenchmarksPage from './pages/BenchmarksPage'
import TimecardsPage from './pages/TimecardsPage'
import PayRunsPage from './pages/PayRunsPage'
import PayrollDashboardPage from './pages/PayrollDashboardPage'
import SchedulePage from './pages/SchedulePage'
import PreviewPage from './pages/PreviewPage'
import SignupPage from './pages/SignupPage'
import GlPage from './pages/GlPage'
import BankPage from './pages/BankPage'
import DailyReportsPage from './pages/DailyReportsPage'
import BudgetPage from './pages/BudgetPage'
import ArApPage from './pages/ArApPage'
import PortfolioPage from './pages/PortfolioPage'
import BridgePage from './pages/BridgePage'
import NotificationsPage from './pages/NotificationsPage'
import SupportPage from './pages/SupportPage'
import BillingPage from './pages/BillingPage'
import InboxPage from './pages/InboxPage'
import RouteErrorCard from './components/RouteErrorCard'
import { CallbackPage, RootShell } from './RootShell'

const rootRoute = createRootRoute({ component: RootShell })

const callbackRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/callback',
  component: CallbackPage,
})

/**
 * SOS picker state lives in the URL so statement views are linkable:
 * `?property=HISJ&date=2026-07-07` or `?property=HISJ&from=...&to=...`.
 */
export type SosSearch = {
  property?: string
  date?: string
  from?: string
  to?: string
}

function optionalString(value: unknown): string | undefined {
  return typeof value === 'string' && value !== '' ? value : undefined
}

const dashboardRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/dashboard',
  component: DashboardPage,
})

/**
 * '/' is not a page — it is the entry point. It hands back the page you were
 * last on (a reload of the bare origin, or the post-login bounce, which always
 * returns to '/'), and on a first visit it opens the dashboard. `replace` keeps
 * the entry route out of history so Back never bounces through it again.
 *
 * The remembered href is checked against the routes this router actually
 * serves (`isServedPath`) before it is restored: redirecting to a path with no
 * route renders Not Found, and because the entry route runs on every
 * bare-origin load and every post-login return, that Not Found would repeat
 * until the operator typed a URL by hand.
 */
const entryRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/',
  beforeLoad: () => {
    throw redirect({ href: lastRoute(isServedPath), replace: true })
  },
})

const sosRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/sos',
  component: SosPage,
  validateSearch: (search: Record<string, unknown>): SosSearch => ({
    property: optionalString(search.property),
    date: optionalString(search.date),
    from: optionalString(search.from),
    to: optionalString(search.to),
  }),
})

/**
 * Coverage edition lives in the URL so worklist views are linkable:
 * `?edition=12`. Optional — the page defaults to edition 12 — so nav links
 * don't have to pass a search object.
 */
export type CoverageSearch = {
  edition?: number
}

const coverageRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/coverage',
  component: CoveragePage,
  validateSearch: (search: Record<string, unknown>): CoverageSearch => {
    // Clamp to known editions: an unknown ?edition= falls back to the page
    // default (12) instead of rendering a blank select.
    const edition = Number(search.edition)
    return { edition: EDITIONS.includes(edition) ? edition : undefined }
  },
})

const uploadRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/upload',
  component: UploadPage,
})

/**
 * Reports and QBO picker state lives in the URL so views are linkable:
 * `?property=HISJ&month=2026-07`. A malformed `month` (not `YYYY-MM`) falls
 * back to "not picked" instead of firing a doomed request.
 */
export type PropertyMonthSearch = {
  property?: string
  month?: string
}

const MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/

function validatePropertyMonth(search: Record<string, unknown>): PropertyMonthSearch {
  const month = search.month
  return {
    property: optionalString(search.property),
    month: typeof month === 'string' && MONTH_RE.test(month) ? month : undefined,
  }
}

const reportsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/reports',
  component: ReportsPage,
  validateSearch: validatePropertyMonth,
})

const qboRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/qbo',
  component: QboPage,
  validateSearch: validatePropertyMonth,
})

const employeesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/employees',
  component: EmployeesPage,
})

/**
 * The QBO callback lands here with its result in the URL:
 * `?connected=accounting` on success, `?error=…` on a refused or expired
 * grant. `_CONNECTED_REDIRECT` and `_error_redirect` in
 * src/usali/integrations_api.py are where those two URLs are built. Both
 * params are cleared by the page once shown, so a reload does not
 * re-announce a connection that happened minutes ago.
 */
export type IntegrationsSearch = {
  connected?: string
  error?: string
}

const integrationsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/integrations',
  component: IntegrationsPage,
  validateSearch: (search: Record<string, unknown>): IntegrationsSearch => ({
    connected: optionalString(search.connected),
    error: optionalString(search.error),
  }),
})

const kioskRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/kiosk',
  component: KioskPage,
})

const timecardsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/timecards',
  component: TimecardsPage,
})

const kioskDevicesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/kiosk-devices',
  component: KioskDevicesPage,
})

const nightAuditRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/night-audit',
  component: NightAuditPage,
})

export type PropertyConfigSearch = {
  pms_connected?: string
  property?: string
  pms_error?: string
}

const propertyConfigRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/property-config',
  component: PropertyConfigPage,
  validateSearch: (search: Record<string, unknown>): PropertyConfigSearch => ({
    pms_connected: optionalString(search.pms_connected),
    property: optionalString(search.property),
    pms_error: optionalString(search.pms_error),
  }),
})

const checklistRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/setup',
  component: ChecklistPage,
})

const performanceRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/performance',
  component: PerformancePage,
})

const benchmarksRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/benchmarks',
  component: BenchmarksPage,
})

const payrollRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/payroll',
  component: PayRunsPage,
})

const payrollDashboardRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/payroll-dashboard',
  component: PayrollDashboardPage,
})

const scheduleRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/schedule',
  component: SchedulePage,
})

const tryRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/try',
  component: PreviewPage,
})

/**
 * GL period selection lives in the URL so a trial-balance view is linkable:
 * `?period=2026-P07`. A malformed value clamps to "not picked" (the
 * `validatePropertyMonth` shape) instead of firing a doomed request.
 */
export type GlSearch = {
  period?: string
}

const PERIOD_RE = /^\d{4}-P\d{2}$/

const glRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/gl',
  component: GlPage,
  validateSearch: (search: Record<string, unknown>): GlSearch => {
    const period = search.period
    return { period: typeof period === 'string' && PERIOD_RE.test(period) ? period : undefined }
  },
})

/**
 * The signup invite token lives in the URL: `/signup?token=…`. It is the whole
 * credential an invited owner arrives with (no session yet), so the page reads
 * it from search and fails closed when it is absent or invalid.
 */
export type SignupSearch = { token?: string }

const signupRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/signup',
  component: SignupPage,
  validateSearch: (search: Record<string, unknown>): SignupSearch => ({
    token: typeof search.token === 'string' ? search.token : undefined,
  }),
})

const bankRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/bank',
  component: BankPage,
})

const dailyReportsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/daily-reports',
  component: DailyReportsPage,
})

const budgetsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/budgets',
  component: BudgetPage,
})

const arapRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/arap',
  component: ArApPage,
})

const portfolioRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/portfolio',
  component: PortfolioPage,
})

const bridgeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/bridge',
  component: BridgePage,
})

const notificationsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/notifications',
  component: NotificationsPage,
})

const supportRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/support',
  component: SupportPage,
})

export type BillingSearch = {
  checkout?: 'success' | 'canceled'
}

const billingRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/billing',
  component: BillingPage,
  validateSearch: (search: Record<string, unknown>): BillingSearch => ({
    checkout:
      search.checkout === 'success' || search.checkout === 'canceled'
        ? search.checkout
        : undefined,
  }),
})

const inboxRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/inbox',
  component: InboxPage,
})

const childRoutes = [
  callbackRoute,
  entryRoute,
  dashboardRoute,
  sosRoute,
  coverageRoute,
  uploadRoute,
  reportsRoute,
  qboRoute,
  employeesRoute,
  integrationsRoute,
  kioskRoute,
  timecardsRoute,
  kioskDevicesRoute,
  propertyConfigRoute,
  checklistRoute,
  nightAuditRoute,
  dailyReportsRoute,
  budgetsRoute,
  arapRoute,
  portfolioRoute,
  bridgeRoute,
  notificationsRoute,
  supportRoute,
  billingRoute,
  inboxRoute,
  performanceRoute,
  benchmarksRoute,
  payrollRoute,
  payrollDashboardRoute,
  scheduleRoute,
  tryRoute,
  signupRoute,
  glRoute,
  bankRoute,
]

const routeTree = rootRoute.addChildren(childRoutes)

/**
 * The paths this router serves, read off the SAME array that builds the route
 * tree — so it is not a second registry to keep in sync: a route added or
 * removed above changes both at once.
 *
 * Read the DECLARED path off `options` (the '/dashboard' passed above), not
 * `route.path`: that one is the router's normalised form and stays undefined
 * until the tree has been processed by `createRouter`, which happens later.
 * The accessor is widened because `RouteOptions` is a union whose pathless
 * (id-only) member has no `path` at all — a member none of these routes use.
 *
 * Every route here is a static path — no dynamic segments — so exact set
 * membership is the whole matching rule, and the least clever thing that
 * works. If a `$param` route is ever added, this must ask the router to match
 * instead of comparing strings.
 */
function declaredPath(route: { options: unknown }): string | undefined {
  return (route.options as { path?: string }).path
}

const servedPaths = new Set<string>(
  childRoutes.map(declaredPath).filter((path) => path !== undefined),
)

/**
 * Does the SPA serve this href? Passed to `lastRoute` so a remembered route
 * that no longer resolves (or never did) falls back to the dashboard instead
 * of redirecting the entry route into Not Found.
 */
export function isServedPath(href: string): boolean {
  // href is pathname + search + hash; only the pathname decides the route,
  // and a trailing slash is the same route ('/try/' is '/try').
  const path = href.replace(/[?#].*$/, '')
  return servedPaths.has(path.length > 1 ? path.replace(/\/+$/, '') : path)
}

export function createAppRouter(history?: RouterHistory) {
  // A page whose render throws (deploy skew: lib/decimal and lib/balanceSheet
  // both throw on payloads the frontend does not know) must not take the shell
  // down with it. RouteErrorCard keeps the failure inside the errored page's
  // slot — pinned by GlPage.test.tsx "contains a render-time throw: the shell
  // survives and the message shows".
  return createRouter({ routeTree, history, defaultErrorComponent: RouteErrorCard })
}

declare module '@tanstack/react-router' {
  interface Register {
    router: ReturnType<typeof createAppRouter>
  }
}
