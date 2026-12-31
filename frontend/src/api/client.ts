// Typed fetch wrappers over the portal API (src/usali/portal_api.py) and the
// pre-existing POST /ingest. Non-2xx responses throw `ApiError` carrying the
// HTTP status and the FastAPI `detail` message.

import type {
  AdrRoomBasis,
  AiAskRequest,
  AiAskResponse,
  AiBriefing,
  AiStatus,
  AnomalyResolutionStatus,
  ApAgingResponse,
  ApBatchExportRequest,
  ApBatchFormat,
  ApBill,
  ApVendor,
  ArAccount,
  ArAgingResponse,
  ArInvoice,
  AuthorizeUrl,
  BankAccount,
  BankConnection,
  BankFeedProviderName,
  BankLinkToken,
  BankMatch,
  BankProvidersResponse,
  BankReconciliation,
  BankSyncResponse,
  BankTransaction,
  BillingCheckoutResponse,
  BillingPlanCode,
  BillingPortalResponse,
  BillingStatus,
  BudgetVarianceResponse,
  BudgetVersionDetail,
  BudgetVersionsResponse,
  DailyReportDaysResponse,
  DailyReportDetail,
  DailyReportsListResponse,
  SignOffDayResponse,
  NightAuditState,
  NightAuditUploadResult,
  Department,
  AvailabilityNote,
  CoverageReport,
  CpaPack,
  CreatePropertyRequest,
  CreatePropertyResponse,
  UpdatePropertyRequest,
  UpdatePropertyResponse,
  DemandSurface,
  Employee,
  EmployeeUpdate,
  EmployeeWork,
  FaceTemplateEnrolled,
  FaceTemplateStatus,
  FetchResultsResponse,
  IntakeAddress,
  IntakeEvent,
  FiscalConfig,
  FiscalPeriod,
  ForecastDay,
  ForecastSaved,
  ForecastUpsertBody,
  IngestResult,
  IntegrationsResponse,
  InventoryRow,
  JePlan,
  EnrolledKiosk,
  KioskConfig,
  KioskDeviceInfo,
  KioskEmployee,
  KioskIdentifyResult,
  LaborAnalytics,
  KioskMyWeek,
  KioskPunchState,
  KioskRosterEmployee,
  DeleteOverrideResponse,
  DepositAccountsBody,
  DepositAccountsStatus,
  EffectiveMapping,
  LaborStandard,
  MappingEditorResponse,
  Me,
  Onboarded,
  OnboardEmployeeRequest,
  OooRow,
  OverridePutBody,
  PayrollProfileStatus,
  PayrollPublicKey,
  PayRunCreateBody,
  PayRunDetail,
  PayRunLines,
  PayRunSummary,
  PayRate,
  PerformanceResponse,
  PropertyConfig,
  PropertyInfo,
  Punched,
  PunchType,
  PushLedgerRow,
  PushResult,
  ReapplyResponse,
  ScheduleAdherence,
  ScheduleProjection,
  ScheduleShift,
  ScheduleTargets,
  ScheduleWeek,
  ScheduleWeekCreateBody,
  SealedProfileBody,
  SetPayRateBody,
  ShiftCreateBody,
  ShiftTemplate,
  SosReport,
  StagedTxn,
  StandardUpsertBody,
  TemplateCreateBody,
  Timecard,
  TimecardSummary,
  PreviewResponse,
  BridgeConfig,
  DebtTranche,
  GopBridgeResponse,
  NotificationChannel,
  NotificationDelivery,
  NotificationEventType,
  NotificationRoute,
  PacketFormat,
  PacketSection,
  PortfolioRollupResponse,
  ReconciliationPackResponse,
  ReportingPacketPayload,
  CreateSupportGrantBody,
  CreatedSupportGrant,
  EndSupportSessionResponse,
  RedeemSupportCodeResponse,
  RevokedSupportGrant,
  SupportGrantsResponse,
  InboxChannel,
  InboxDetailResponse,
  InboxFormat,
  InboxListResponse,
  InboxPreviewResponse,
  InboxReprocessBody,
  InboxReprocessResponse,
  InboxStatusFilter,
  StrBenchmarksResponse,
  StrUploadResponse,
  PmsConnectionsResponse,
  PropertyPmsConnectionResponse,
  SavePmsConnectionRequest,
  PmsSyncResult,
} from './types'
import { getAccessToken, login } from '../auth/oidc'
import { orgAliasesFromToken, resolveActiveOrg } from '../auth/activeOrg'
import { getSupportSession } from '../lib/supportSession'

// THE single header seam (Pillar L decision 6): every operator request goes
// through here, so both the bearer token AND the active-org header are set in
// exactly one place. X-Active-Org names the alias the server validates against
// the token's memberships (L3). A single-org user's one org resolves
// automatically; a multi-org user carries their picked alias; an unresolved
// multi-org request carries no header (the server 400s ambiguity, never
// guesses). The kiosk device calls deliberately bypass authHeaders() and so
// carry neither header — kiosk multi-org is deferred.
export async function authHeaders(base?: HeadersInit): Promise<Headers> {
  const headers = new Headers(base)
  const token = await getAccessToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const supportSession = getSupportSession()
  if (supportSession) {
    headers.set('X-Support-Grant', supportSession.token)
    headers.set('X-Active-Org', supportSession.org_alias)
  } else {
    const active = resolveActiveOrg(orgAliasesFromToken(token))
    if (active) headers.set('X-Active-Org', active)
  }
  return headers
}

// A1 has no token refresh, so an expired session surfaces as 401s across every
// in-flight query. Guard against hammering signinRedirect() (redundant PKCE/
// state writes): trigger login at most once — the redirect reloads the page,
// so no reset is needed.
let redirecting = false

export function redirectToLogin(): void {
  if (!redirecting) {
    redirecting = true
    void login()
  }
}

export class ApiError extends Error {
  readonly status: number
  readonly detail: string
  /**
   * The raw FastAPI `detail` before stringification. Usually the same string
   * as `detail`, but structured 422 bodies — the QBO unmapped-GL worklist
   * `{"unmapped": [...]}` — arrive here as the parsed object.
   */
  readonly detailBody: unknown

  constructor(status: number, detail: string, detailBody?: unknown) {
    super(`HTTP ${status}: ${detail}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.detailBody = detailBody ?? detail
  }
}

export async function raiseApiError(res: Response): Promise<never> {
  let detail = res.statusText
  let detailBody: unknown = res.statusText
  try {
    const body: unknown = await res.json()
    if (body && typeof body === 'object' && 'detail' in body) {
      const d = (body as { detail: unknown }).detail
      detail = typeof d === 'string' ? d : JSON.stringify(d)
      detailBody = d
    }
  } catch {
    // Non-JSON error body: keep the status text.
  }
  throw new ApiError(res.status, detail, detailBody)
}

async function getJson<T>(
  path: string,
  params?: Record<string, string | undefined>,
): Promise<T> {
  const entries = params
    ? Object.entries(params).filter((e): e is [string, string] => e[1] !== undefined)
    : []
  const qs = entries.length > 0 ? `?${new URLSearchParams(entries)}` : ''
  const res = await fetch(`${path}${qs}`, { headers: await authHeaders() })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<T>
}

/**
 * SOS date modes mirror the API contract: single `date` XOR `from`+`to`.
 * The `never` guards make passing both modes (or a lone `from`/`to`) a
 * compile-time error, matching the endpoint's 422 validation.
 */
export type SosParams = { property: string } & (
  | { date: string; from?: never; to?: never }
  | { date?: never; from: string; to: string }
)

// Type alias (not interface) so it satisfies the Record-typed getJson params —
// interfaces lack the implicit index signature that object literal types get.
export type LineTransactionsParams = {
  property: string
  major: string
  sub: string
  line_item: string
  from: string
  to: string
}

export function getProperties(): Promise<PropertyInfo[]> {
  return getJson('/api/properties')
}

export async function createProperty(body: CreatePropertyRequest): Promise<CreatePropertyResponse> {
  const res = await fetch('/api/properties', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<CreatePropertyResponse>
}

export async function updateProperty(
  propertyId: string,
  body: UpdatePropertyRequest,
): Promise<UpdatePropertyResponse> {
  const res = await fetch(`/api/properties/${encodeURIComponent(propertyId)}`, {
    method: 'PATCH',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<UpdatePropertyResponse>
}

export function getSos(params: SosParams): Promise<SosReport> {
  return getJson('/api/sos', params)
}

export function getLineTransactions(params: LineTransactionsParams): Promise<StagedTxn[]> {
  return getJson('/api/sos/line/transactions', params)
}

export function getCoverage(edition: number = 12): Promise<CoverageReport> {
  return getJson('/api/coverage', { edition: String(edition) })
}

// --- P8: CPA pack + QBO push ------------------------------------------------
// Request params/bodies use the API's `property`/`date`/`month` aliases;
// responses come back with `property_id`/`business_date`. That asymmetry is
// the backend contract (Field aliases in portal_api.py), mirrored on purpose.

export function getCpaPack(property: string, month: string): Promise<CpaPack> {
  return getJson('/api/cpa-pack', { property, month })
}

// Type alias (not interface) for the same getJson-params reason as above.
export type QboStatusParams = {
  property?: string
  month?: string
}

export function getQboStatus(params: QboStatusParams = {}): Promise<PushLedgerRow[]> {
  return getJson('/api/qbo/status', params)
}

/**
 * The balanced JE plan for one property + business date; posts nothing.
 * Incomplete GL curation rejects with a 422 ApiError whose `detailBody` is
 * the structured `{"unmapped": [...]}` worklist.
 */
export function getQboPreview(property: string, date: string): Promise<JePlan> {
  return getJson('/api/qbo/preview', { property, date })
}

/**
 * Push one property+date JE to QBO — the portal's only write besides /ingest.
 * NOTE: `stale` and `failed` outcomes resolve (HTTP 200) — callers must
 * branch on `PushResult.status`; only transport/validation failures reject
 * (422 unmapped worklist, 502 QBO unreachable).
 */
export async function postQboPush(property: string, date: string): Promise<PushResult> {
  const res = await fetch('/api/qbo/push', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ property, date }),
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<PushResult>
}

// --- Employees / onboarding (A2.3) ------------------------------------------

export function getEmployees(includeInactive = false): Promise<Employee[]> {
  return getJson(`/api/employees${includeInactive ? '?include_inactive=true' : ''}`)
}

/** Labor cost and hours over a window, per day and per department. One call
 *  powers the whole payroll dashboard — the day series is computed server-side
 *  so the suppression rule stays in one place. */
export function getLaborAnalytics(params: {
  property: string
  from: string
  to: string
}): Promise<LaborAnalytics> {
  return getJson('/api/labor/analytics', params)
}

/** Hours + estimated cost per employee over a window. Scope-filtered server
 *  side: an employee outside the caller's scope is absent, not zeroed. */
export function getEmployeeWork(params: {
  from: string
  to: string
  property?: string
}): Promise<EmployeeWork[]> {
  const q = new URLSearchParams({ from: params.from, to: params.to })
  if (params.property !== undefined) q.set('property', params.property)
  return getJson(`/api/employees/work?${q.toString()}`)
}

export async function updateEmployee(
  employeeId: number,
  body: EmployeeUpdate,
): Promise<Employee> {
  const res = await fetch(`/api/employees/${employeeId}`, {
    method: 'PATCH',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<Employee>
}

/** The hourly rate on the employee's PRIMARY placement. payroll_admin only,
 *  and the server writes a read_pay_rate audit row on every call — invoke only
 *  from an explicit user action (opening the edit modal). */
export function getPayRate(employeeId: number): Promise<PayRate> {
  return getJson(`/api/employees/${employeeId}/pay-rate`)
}

export async function setPayRate(employeeId: number, body: SetPayRateBody): Promise<PayRate> {
  const res = await fetch(`/api/employees/${employeeId}/pay-rate`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<PayRate>
}

/** Suspend / reinstate. Suspension keeps the placement but puts it in force on
 *  no date, so scheduling, timecards and pay runs all drop the employee. */
export async function setEmployeeSuspended(
  employeeId: number,
  suspended: boolean,
): Promise<{ employee_id: number; status: string }> {
  const res = await fetch(
    `/api/employees/${employeeId}/${suspended ? 'suspend' : 'reinstate'}`,
    { method: 'POST', headers: await authHeaders() },
  )
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ employee_id: number; status: string }>
}

export function getMe(): Promise<Me> {
  return getJson('/api/me')
}

export async function onboardEmployee(body: OnboardEmployeeRequest): Promise<Onboarded> {
  const res = await fetch('/api/employees', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<Onboarded>
}

export async function terminateEmployee(employeeId: number): Promise<{ employee_id: number }> {
  const res = await fetch(`/api/employees/${employeeId}/terminate`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ employee_id: number }>
}

// --- Payroll PII vault (Pillar C1) ------------------------------------------
// Client-side-sealed PII: the browser fetches the pinned recipient public key,
// seals each field with @hpke/core (lib/piiSeal.ts), and PUTs opaque envelopes.
// The vault has no read path — getPayrollProfile returns on-file flags only.

export function getPayrollPublicKey(): Promise<PayrollPublicKey> {
  return getJson('/api/payroll/pii-public-key')
}

export function getPayrollProfile(employeeId: number): Promise<PayrollProfileStatus> {
  return getJson(`/api/payroll/employees/${employeeId}/profile`)
}

export async function putPayrollProfile(
  employeeId: number,
  body: SealedProfileBody,
): Promise<PayrollProfileStatus> {
  const res = await fetch(`/api/payroll/employees/${employeeId}/profile`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<PayrollProfileStatus>
}

// E5: the deposit destination is a CHAIN. PUT replaces the whole chain — the
// client seals every account fresh (full re-entry + re-seal, the C1 contract).

export function getDepositAccounts(employeeId: number): Promise<DepositAccountsStatus> {
  return getJson(`/api/payroll/employees/${employeeId}/deposit-accounts`)
}

export async function putDepositAccounts(
  employeeId: number,
  body: DepositAccountsBody,
): Promise<DepositAccountsStatus> {
  const res = await fetch(`/api/payroll/employees/${employeeId}/deposit-accounts`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<DepositAccountsStatus>
}

// --- Pay runs (Pillar C2) ------------------------------------------------------
// Payroll-Admin-gated (require_payroll_admin composes on the vault's pattern).
// A 422 from createPayRun carries the preflight blocker list as its `detail`
// string — PayRunsPage renders it verbatim (named blockers are the feature).

export function getPayRuns(property: string): Promise<PayRunSummary[]> {
  return getJson('/api/payroll/runs', { property })
}

export function getPayRun(id: number): Promise<PayRunDetail> {
  return getJson(`/api/payroll/runs/${id}`)
}

export function getPayRunLines(id: number): Promise<PayRunLines> {
  // The server writes a read_pay_run_lines audit row on EVERY call (C3's
  // compensation gate) — invoke only from an explicit user action.
  return getJson(`/api/payroll/runs/${id}/lines`)
}

export async function createPayRun(body: PayRunCreateBody): Promise<PayRunSummary> {
  const res = await fetch('/api/payroll/runs', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<PayRunSummary>
}

export async function fetchPayRunResults(id: number): Promise<FetchResultsResponse> {
  const res = await fetch(`/api/payroll/runs/${id}/fetch-results`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<FetchResultsResponse>
}

// --- Timecards (B2) ----------------------------------------------------------
// Operator calls (approver-only on the server), so unlike the kiosk they carry
// the session token via authHeaders().

export function getTimecards(): Promise<TimecardSummary[]> {
  return getJson('/api/timecards')
}

export function getTimecard(id: number): Promise<Timecard> {
  return getJson(`/api/timecards/${id}`)
}

/**
 * The punch's evidence photo as a Blob. Every successful call is AUDITED
 * server-side as "this manager saw this face" — so callers must fetch on an
 * explicit user action (a Photo button), never eagerly for a whole list.
 */
export async function getPunchPhoto(punchId: number): Promise<Blob> {
  const res = await fetch(`/api/punches/${punchId}/photo`, {
    headers: await authHeaders(),
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.blob()
}

export async function approveTimecard(
  id: number,
  // F6: the unverified punch ids the approver is explicitly vouching for —
  // the server refuses the approval (409) if any red punch is missing here,
  // and audits each acknowledgment by punch.
  acknowledgedPunchIds: number[] = [],
): Promise<Timecard> {
  const res = await fetch(`/api/timecards/${id}/approve`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ acknowledged_punch_ids: acknowledgedPunchIds }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<Timecard>
}

/**
 * H3: reopen an approved card for a fresh review. Approver-only and audited
 * server-side; relinks any punches that landed after approval, so re-approval
 * reviews them (red badges must be re-acknowledged — nothing carries over).
 */
export async function reopenTimecard(id: number): Promise<Timecard> {
  const res = await fetch(`/api/timecards/${id}/reopen`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<Timecard>
}

// --- Scheduling (Pillar D1) --------------------------------------------------
// GM/org-admin only on the server (require_scheduler + assignment_scope
// confinement). Request bodies use the `property` alias; responses come back
// with `property_id` — the established backend asymmetry, mirrored on purpose.
// Times travel as "HH:MM" strings both ways. The server is authoritative on
// the payroll Monday grid: createScheduleWeek 422s an off-grid week_start and
// the page renders that detail verbatim rather than duplicating the anchor.

export function getDepartments(property: string): Promise<Department[]> {
  return getJson('/api/departments', { property })
}

export async function createDepartment(body: {
  property_id: string
  name: string
}): Promise<Department> {
  const res = await fetch('/api/departments', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res) // 409 on duplicate name
  return res.json() as Promise<Department>
}

export function getTemplates(property: string): Promise<ShiftTemplate[]> {
  return getJson('/api/schedule/templates', { property })
}

export async function createTemplate(body: TemplateCreateBody): Promise<ShiftTemplate> {
  const res = await fetch('/api/schedule/templates', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ShiftTemplate>
}

export async function deleteTemplate(templateId: number): Promise<void> {
  const res = await fetch(`/api/schedule/templates/${templateId}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res) // 409 when shifts reference it
}

/** 404s (ApiError.status === 404) when the week has not been created yet —
 * the page turns that into the "Create week" button, not an error banner. */
export function getScheduleWeek(property: string, weekStart: string): Promise<ScheduleWeek> {
  return getJson('/api/schedule/weeks', { property, week_start: weekStart })
}

export async function createScheduleWeek(body: ScheduleWeekCreateBody): Promise<ScheduleWeek> {
  const res = await fetch('/api/schedule/weeks', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ScheduleWeek>
}

export async function createShift(
  scheduleId: number,
  body: ShiftCreateBody,
): Promise<ScheduleShift> {
  const res = await fetch(`/api/schedule/weeks/${scheduleId}/shifts`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ScheduleShift>
}

export async function updateShift(
  shiftId: number,
  body: ShiftCreateBody,
): Promise<ScheduleShift> {
  const res = await fetch(`/api/schedule/shifts/${shiftId}`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ScheduleShift>
}

export async function deleteShift(shiftId: number): Promise<void> {
  const res = await fetch(`/api/schedule/shifts/${shiftId}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

/** Live projection for the week — per-employee HOURS only, department-
 * aggregate cost with suppression (see types.ts). Consumed by Task 6's panel. */
export function getProjection(scheduleId: number): Promise<ScheduleProjection> {
  return getJson(`/api/schedule/weeks/${scheduleId}/projection`)
}

/** Flip draft → published (republish bumps `version`); audited server-side. */
export async function publishSchedule(scheduleId: number): Promise<ScheduleWeek> {
  const res = await fetch(`/api/schedule/weeks/${scheduleId}/publish`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ScheduleWeek>
}

// --- Scheduling targets / forecast / standards (Pillar D2) -------------------
// Same require_scheduler + property-confinement gates as the D1 routes above.
// THE MONEY RULE carried to the client: targets and standards are HOURS-only —
// none of these calls can return or send a money value.

export function getStandards(property: string): Promise<LaborStandard[]> {
  return getJson('/api/schedule/standards', { property })
}

/** Upsert BY DEPARTMENT (one standard per department); re-PUT replaces basis
 * and value. An unknown basis or value <= 0 is a 422 straight from the schema. */
export async function upsertStandard(body: StandardUpsertBody): Promise<LaborStandard> {
  const res = await fetch('/api/schedule/standards', {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<LaborStandard>
}

export async function deleteStandard(standardId: number): Promise<void> {
  const res = await fetch(`/api/schedule/standards/${standardId}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

/** 7 rows for the week — the GM's saved numbers plus history HINTS (same-day-
 * last-week, trailing average) from our own promoted ROOMS_OCCUPIED facts.
 * Hints are null (never 0) when the facts are absent, and inform, never
 * dictate: the UI must never auto-fill an input from a hint. */
export function getForecast(property: string, weekStart: string): Promise<ForecastDay[]> {
  return getJson('/api/schedule/forecast', { property, week_start: weekStart })
}

export async function saveForecast(body: ForecastUpsertBody): Promise<ForecastSaved> {
  const res = await fetch('/api/schedule/forecast', {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ForecastSaved>
}

/** Target vs scheduled HOURS per department per day. A per-room day without a
 * forecast targets null, NOT zero (absence is not zero demand) — the
 * days_without_forecast counter tells the truth about the gap. */
export function getTargets(scheduleId: number): Promise<ScheduleTargets> {
  return getJson(`/api/schedule/weeks/${scheduleId}/targets`)
}

/** CRM demand for the window (Pillar J): the LATEST snapshot per stay date,
 * capability-labeled. Hints inform, never dictate — nothing here may move a
 * target or fill an input. configured:false = the feature is off; render no
 * demand UI at all (an honest gap, not an error). */
export function getDemand(
  property: string,
  start: string,
  end: string,
): Promise<DemandSurface> {
  return getJson('/api/crm/demand', { property, start, end })
}

/** Scheduled-vs-punched per department/day for the week's ELAPSED days
 * (strictly before `asOf`; omitted = server today) plus the exceptions list
 * (no_show / unscheduled_punch / deviation). HOURS ONLY — THE MONEY RULE.
 * Punches change server-side independently of anything this page mutates,
 * so the panel refreshes on demand rather than relying on invalidation. */
export function getAdherence(
  scheduleId: number,
  asOf?: string,
): Promise<ScheduleAdherence> {
  return getJson(`/api/schedule/weeks/${scheduleId}/adherence`, { as_of: asOf })
}

/** GM-maintained scheduling aid ("can't work Tuesdays") — operational, never
 * money/medical. null clears the note. The updated note travels back on the
 * roster (getEmployees), so callers invalidate ['employees']. */
export async function putAvailabilityNote(
  employeeId: number,
  note: string | null,
): Promise<AvailabilityNote> {
  const res = await fetch(`/api/schedule/employees/${employeeId}/availability-note`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ note }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<AvailabilityNote>
}

// --- Property configuration: room inventory & fiscal calendar (issue #8) ----
// org_admin | property_gm (confined to assigned properties) on the server via
// require_grants(ORG_ADMIN, PROPERTY_GM) + _require_onboardable_property; reads
// gate on _require_readable_property. Every write is audited server-side.

export function getPropertyConfig(propertyId: string): Promise<PropertyConfig> {
  return getJson(`/api/properties/${propertyId}/config`)
}

export async function setInventory(
  propertyId: string,
  body: { effective_date: string; total_rooms: number },
): Promise<InventoryRow> {
  const res = await fetch(`/api/properties/${propertyId}/inventory`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<InventoryRow>
}

export async function addOoo(
  propertyId: string,
  body: Omit<OooRow, 'ooo_id'>,
): Promise<OooRow> {
  const res = await fetch(`/api/properties/${propertyId}/out-of-order`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<OooRow>
}

export async function removeOoo(propertyId: string, oooId: number): Promise<void> {
  const res = await fetch(`/api/properties/${propertyId}/out-of-order/${oooId}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

export async function setFiscalCalendar(
  propertyId: string,
  body: FiscalConfig,
): Promise<FiscalConfig> {
  const res = await fetch(`/api/properties/${propertyId}/fiscal-calendar`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<FiscalConfig>
}

export async function setCrmRef(
  propertyId: string,
  crmRef: string | null,
): Promise<{ crm_ref: string | null }> {
  const res = await fetch(`/api/properties/${propertyId}/crm-ref`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ crm_ref: crmRef }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ crm_ref: string | null }>
}

export function getFiscalPeriods(
  propertyId: string,
  fiscalYear: number,
): Promise<{ periods: FiscalPeriod[] }> {
  return getJson(`/api/properties/${propertyId}/fiscal-periods`, {
    fiscal_year: String(fiscalYear),
  })
}

// --- Night-audit email intake (OH-23) ---------------------------------------
// Five operator routes under the same /api/properties prefix as the config
// writes above, implemented in src/usali/intake_address_api.py: reads gate on
// readability, writes on require_config_writer, and each write adds an audit
// row (`_audit` there).
//
// The statuses callers here have to branch on, and the backend tests that hold
// each one, all in tests/test_intake_address_api.py:
//   409 from create — the property already has an address, so refetch and show
//     it: ::test_a_second_create_is_refused_and_leaves_one_active_address
//   404 from rotate or the allowlist PUT — there is no ACTIVE address, and
//     nothing about ownership: ::test_rotate_without_an_address_is_404,
//     ::test_the_allowlist_needs_an_active_address
//   403, not 404, for a property outside the caller's scope or org, so a 404
//     must never be read as "not yours":
//     ::test_every_verb_confines_a_gm_of_another_property,
//     ::test_an_address_of_another_org_is_invisible_and_unrotatable

export function getIntakeAddress(propertyId: string): Promise<IntakeAddress> {
  return getJson(`/api/properties/${propertyId}/intake-address`)
}

export async function createIntakeAddress(propertyId: string): Promise<IntakeAddress> {
  const res = await fetch(`/api/properties/${propertyId}/intake-address`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<IntakeAddress>
}

/** Revoke the live address and mint a new one. The new address starts with NO
 * sender allowlist — the server does not carry the old policy across, so a
 * rotation does not set a sender policy the operator never chose for it
 * (tests/test_intake_address_api.py::
 * test_rotate_carries_the_allowlist_nowhere_and_starts_open). */
export async function rotateIntakeAddress(propertyId: string): Promise<IntakeAddress> {
  const res = await fetch(`/api/properties/${propertyId}/intake-address/rotate`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<IntakeAddress>
}

/** Narrow the live address to these envelope-sender domains. An empty list is
 * the spelling for "any authenticated sender": the server stores it as null,
 * so the address that comes back carries `sender_domains: null`
 * (tests/test_intake_address_api.py::test_an_empty_allowlist_stores_null).
 * Entries are lowercased and deduplicated on the way in — see
 * ::test_the_sender_allowlist_round_trips_lowercased_and_deduplicated — so
 * callers may send what the operator typed. */
export async function setIntakeSenderDomains(
  propertyId: string,
  senderDomains: string[],
): Promise<IntakeAddress> {
  const res = await fetch(`/api/properties/${propertyId}/intake-address`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ sender_domains: senderDomains }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<IntakeAddress>
}

/** The property's recent intake events, newest first. The server caps `limit`
 * at 100 and answers a 422 above that
 * (tests/test_intake_address_api.py::test_an_out_of_range_limit_is_refused).
 * That 422 comes from query validation, so its `detail` is a LIST, not the
 * string the allowlist PUT sends — see `senderDomainRefusal` in
 * pages/IntakeSection.tsx, which is why it does not render a detail
 * verbatim. */
export function getIntakeEvents(
  propertyId: string,
  limit: number = 20,
): Promise<{ events: IntakeEvent[] }> {
  return getJson(`/api/properties/${propertyId}/intake-events`, { limit: String(limit) })
}

// --- Core performance statistics (issue #9) ---------------------------------
// GET /api/performance is property-access gated server-side; the window is
// given EITHER by `from`+`to` OR by `period=YYYY-Pnn` — the union type makes
// mixing the two a compile-time error, mirroring the endpoint's exactly-one-form
// 422. setStatConfig is the config-writer-gated ADR-basis setter from Task A2
// (the same /api/properties router as the issue #8 config writes above).

export function getPerformance(
  property: string,
  opts: { from: string; to: string } | { period: string },
): Promise<PerformanceResponse> {
  return getJson('/api/performance', { property, ...opts })
}

export async function setStatConfig(
  property: string,
  adr_room_basis: AdrRoomBasis,
): Promise<{ adr_room_basis: AdrRoomBasis }> {
  const res = await fetch(`/api/properties/${property}/stat-config`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ adr_room_basis }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ adr_room_basis: AdrRoomBasis }>
}

export async function postIngest(file: File): Promise<IngestResult> {
  const form = new FormData()
  form.append('file', file, file.name)
  const res = await fetch('/ingest', {
    method: 'POST',
    headers: await authHeaders(),
    body: form,
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<IngestResult>
}

// --- Public preview (anonymous front door, Part 1 backend) ------------------
// POST /api/preview is the unauthenticated on-ramp: a visitor drops a PDF
// before ever creating an account.

/**
 * PUBLIC preview — the anonymous front door. Posts the raw PDF body to the
 * Part 1 endpoint. Deliberately does NOT attach the OIDC token (authHeaders)
 * and does NOT redirect to login on a 4xx: an anonymous visitor must never be
 * bounced to Keycloak. 413/415/429 surface as ApiError for a friendly message.
 */
export async function postPreview(file: File): Promise<PreviewResponse> {
  const res = await fetch('/api/preview', {
    method: 'POST',
    headers: { 'Content-Type': 'application/pdf' },
    body: file, // a File is a Blob -> sent as the raw request body
  })
  if (!res.ok) await raiseApiError(res)
  return (await res.json()) as PreviewResponse
}

// --- Night audit (explicit business date + roll) -----------------------------
// The mutations' role gate is night_audit_api.require_auditor — that dependency
// is where the allowed roles are enumerated; reads gate on property
// readability. For a pack-based PMS (choiceADVANTAGE) ONE pack upload fills every
// slot it contains.

export function getNightAudit(propertyId: string): Promise<NightAuditState> {
  return getJson(`/api/properties/${propertyId}/night-audit`)
}

export async function postNightAuditUpload(
  propertyId: string,
  file: File,
): Promise<NightAuditUploadResult> {
  const form = new FormData()
  form.append('file', file, file.name)
  const res = await fetch(`/api/properties/${propertyId}/night-audit/upload`, {
    method: 'POST',
    headers: await authHeaders(),
    body: form,
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<NightAuditUploadResult>
}

export async function postNightAuditAdjust(
  propertyId: string,
  body: { corrected_amount: string; reason: string },
): Promise<NightAuditState> {
  const res = await fetch(`/api/properties/${propertyId}/night-audit/adjust`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<NightAuditState>
}

export async function postNightAuditSegments(
  propertyId: string,
  rows: { code: string; rooms: string; room_revenue: string }[],
): Promise<NightAuditState> {
  const res = await fetch(`/api/properties/${propertyId}/night-audit/segments`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ rows }),
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<NightAuditState>
}

export async function postNightAuditRoll(propertyId: string): Promise<NightAuditState> {
  const res = await fetch(`/api/properties/${propertyId}/night-audit/roll`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<NightAuditState>
}

// --- Face enrollment (Pillar F, operator session) -----------------------------
// Onboarder-gated server-side (org_admin | property_gm with whole-person
// scope). The client sends a JPEG; the server embeds and keeps the template —
// the vector never crosses the wire in either direction.

export function getFaceTemplate(employeeId: number): Promise<FaceTemplateStatus> {
  return getJson(`/api/employees/${employeeId}/face-template`)
}

export async function enrollFaceTemplate(
  employeeId: number,
  photo: Blob,
): Promise<FaceTemplateEnrolled> {
  const form = new FormData()
  form.set('photo', photo, 'face.jpg')
  const res = await fetch(`/api/employees/${employeeId}/face-template`, {
    method: 'POST',
    headers: await authHeaders(), // no Content-Type: browser sets the multipart boundary
    body: form,
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<FaceTemplateEnrolled>
}

export async function deleteFaceTemplate(employeeId: number): Promise<void> {
  const res = await fetch(`/api/employees/${employeeId}/face-template`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

export async function setEmployeeKioskPin(
  employeeId: number,
  pin: string,
): Promise<{ employee_id: number; has_kiosk_pin: boolean }> {
  const res = await fetch(`/api/employees/${employeeId}/kiosk-pin`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ pin }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ employee_id: number; has_kiosk_pin: boolean }>
}

export async function clearEmployeeKioskPin(employeeId: number): Promise<void> {
  const res = await fetch(`/api/employees/${employeeId}/kiosk-pin`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

// --- Kiosk device admin (operator session, org_admin | property_gm) ----------

export function getKioskDevices(): Promise<KioskDeviceInfo[]> {
  return getJson('/api/kiosk-devices')
}

export async function enrollKioskDevice(
  property: string,
  name: string,
): Promise<EnrolledKiosk> {
  const res = await fetch('/api/kiosk-devices', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ property, name }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<EnrolledKiosk>
}

export async function revokeKioskDevice(deviceId: number): Promise<KioskDeviceInfo> {
  const res = await fetch(`/api/kiosk-devices/${deviceId}/revoke`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<KioskDeviceInfo>
}

// --- Kiosk time capture (B1) -------------------------------------------------
// The kiosk is authenticated by its DEVICE token, never by an operator session —
// so these calls deliberately bypass authHeaders()/redirectToLogin().

export async function getKioskRoster(
  deviceToken: string,
): Promise<KioskRosterEmployee[]> {
  const res = await fetch('/api/kiosk/employees', {
    headers: { 'X-Kiosk-Token': deviceToken },
  })
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<KioskRosterEmployee[]>
}

export async function getKioskPunchState(
  deviceToken: string,
  employeeId: number,
): Promise<KioskPunchState> {
  const res = await fetch(`/api/kiosk/punch-state?employee_id=${employeeId}`, {
    headers: { 'X-Kiosk-Token': deviceToken },
  })
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<KioskPunchState>
}

export async function getKioskMyWeek(
  deviceToken: string,
  employeeId: number,
  weekStart: string, // ISO Monday — the kiosk computes the upcoming week's
  // Monday client-side; the server validates and stays dumb (both params
  // REQUIRED there).
): Promise<KioskMyWeek> {
  const params = new URLSearchParams({
    employee_id: String(employeeId),
    week_start: weekStart,
  })
  const res = await fetch(`/api/kiosk/my-week?${params.toString()}`, {
    headers: { 'X-Kiosk-Token': deviceToken },
  })
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<KioskMyWeek>
}

export async function getKioskConfig(deviceToken: string): Promise<KioskConfig> {
  const res = await fetch('/api/kiosk/config', {
    headers: { 'X-Kiosk-Token': deviceToken },
  })
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<KioskConfig>
}

// Photo -> the one candidate for the confirm tap (Pillar F). Stateless on the
// server: the probe is discarded, nothing stored, nothing audited — the punch
// that follows is re-verified server-side from its own photo.
export async function postKioskIdentify(
  deviceToken: string,
  photo: Blob,
): Promise<KioskIdentifyResult> {
  const form = new FormData()
  form.set('photo', photo, 'frame.jpg')
  const res = await fetch('/api/kiosk/identify', {
    method: 'POST',
    headers: { 'X-Kiosk-Token': deviceToken },
    body: form,
  })
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<KioskIdentifyResult>
}

// The no-roster fallback: 3+ characters, this property's active staff only,
// capped server-side — self-identification, never roster browsing.
export async function getKioskSearch(
  deviceToken: string,
  q: string,
): Promise<KioskEmployee[]> {
  const params = new URLSearchParams({ q })
  const res = await fetch(`/api/kiosk/search?${params.toString()}`, {
    headers: { 'X-Kiosk-Token': deviceToken },
  })
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<KioskEmployee[]>
}

export async function postPunch(
  deviceToken: string,
  employeeId: number,
  punchType: PunchType,
  photo: Blob | null,
  pin?: string,
): Promise<Punched> {
  const form = new FormData()
  form.set('employee_id', String(employeeId))
  form.set('punch_type', punchType)
  if (photo !== null) {
    form.set('photo', photo, 'punch.jpg')
  }
  if (pin !== undefined && pin !== '') {
    form.set('pin', pin)
  }
  const res = await fetch('/api/kiosk/punch', {
    method: 'POST',
    headers: { 'X-Kiosk-Token': deviceToken }, // no Content-Type: browser sets the multipart boundary
    body: form,
  })
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<Punched>
}

// --- Integrations (OH-17) -----------------------------------------------------
// The gate is server-side — `require_grants(ORG_ADMIN)` in
// src/usali/integrations_api.py is where it is enforced, not here. The read
// carries the provider specs, so this client holds no credential field list
// of its own; `connect` sends whatever the spec named.

export function getIntegrations(): Promise<IntegrationsResponse> {
  return getJson('/api/integrations')
}

export async function connectIntegration(
  integration: string,
  body: { provider: string } & Record<string, string>,
): Promise<void> {
  const res = await fetch(`/api/integrations/${integration}`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res) // 422 carries the refusal wording
}

export async function disconnectIntegration(integration: string): Promise<void> {
  const res = await fetch(`/api/integrations/${integration}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

export function getAuthorizeUrl(provider?: string): Promise<AuthorizeUrl> {
  const path =
    provider === undefined || provider === 'qbo'
      ? '/api/integrations/accounting/authorize'
      : `/api/integrations/accounting/authorize?provider=${encodeURIComponent(provider)}`
  return getJson(path)
}

// --- Mapping editor (OH-20 / ADR-013) -----------------------------------------

export function getMappings(source: string, edition = 12): Promise<MappingEditorResponse> {
  return getJson('/api/mappings', { source, edition: String(edition) })
}

export async function putMappingOverride(
  source: string,
  edition: number,
  trxCode: string,
  body: OverridePutBody,
): Promise<EffectiveMapping> {
  const res = await fetch(
    `/api/mappings/${encodeURIComponent(source)}/${edition}/overrides/${encodeURIComponent(trxCode)}`,
    {
      method: 'PUT',
      headers: await authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    },
  )
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<EffectiveMapping>
}

export async function deleteMappingOverride(
  source: string,
  edition: number,
  trxCode: string,
): Promise<DeleteOverrideResponse> {
  const res = await fetch(
    `/api/mappings/${encodeURIComponent(source)}/${edition}/overrides/${encodeURIComponent(trxCode)}`,
    {
      method: 'DELETE',
      headers: await authHeaders(),
    },
  )
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<DeleteOverrideResponse>
}

export async function reapplyMapping(
  source: string,
  edition: number,
  trxCode: string,
): Promise<ReapplyResponse> {
  const res = await fetch(`/api/mappings/${encodeURIComponent(source)}/${edition}/reapply`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ pms_trx_code: trxCode }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ReapplyResponse>
}

// --- Bank feeds & reconciliation (OH-28 / ADR-012) ----------------------------

export function getBankProviders(): Promise<BankProvidersResponse> {
  return getJson('/api/bank/providers')
}

export async function createBankLinkToken(
  provider?: BankFeedProviderName,
): Promise<BankLinkToken> {
  const qs = provider ? `?${new URLSearchParams({ provider })}` : ''
  const res = await fetch(`/api/bank/link-token${qs}`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BankLinkToken>
}

export async function connectBank(body: {
  public_token: string
  institution_name?: string | null
  provider?: BankFeedProviderName
}): Promise<BankConnection> {
  const res = await fetch('/api/bank/connections', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BankConnection>
}

export function getBankConnections(): Promise<{ connections: BankConnection[] }> {
  return getJson('/api/bank/connections')
}

export async function disconnectBank(connectionId: number): Promise<void> {
  const res = await fetch(`/api/bank/connections/${connectionId}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
}

export async function linkBankAccount(
  bankAccountId: number,
  body: { property_id: string | null; gl_account_code: string | null },
): Promise<BankAccount> {
  const res = await fetch(`/api/bank/accounts/${bankAccountId}/link`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BankAccount>
}

export async function syncBankConnection(connectionId: number): Promise<BankSyncResponse> {
  const res = await fetch(`/api/bank/connections/${connectionId}/sync`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BankSyncResponse>
}

export function getBankTransactions(params?: {
  bank_account_id?: number
  status?: string
}): Promise<{ transactions: BankTransaction[] }> {
  const query: Record<string, string> = {}
  if (params?.bank_account_id !== undefined) query.bank_account_id = String(params.bank_account_id)
  if (params?.status !== undefined && params.status !== 'all') query.status = params.status
  return getJson('/api/bank/transactions', query)
}

export async function matchBankTransaction(
  bankTxnId: number,
  body: { match_kind: string; target_ref: string; notes?: string | null },
): Promise<BankMatch> {
  const res = await fetch(`/api/bank/transactions/${bankTxnId}/match`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BankMatch>
}

export async function unmatchBankTransaction(bankTxnId: number): Promise<{ status: string }> {
  const res = await fetch(`/api/bank/transactions/${bankTxnId}/unmatch`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ status: string }>
}

export async function excludeBankTransaction(
  bankTxnId: number,
  reason: string,
): Promise<{ status: string }> {
  const res = await fetch(`/api/bank/transactions/${bankTxnId}/exclude`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ reason }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ status: string }>
}

export function getBankReconciliation(
  bankAccountId: number,
  period: string,
): Promise<BankReconciliation> {
  return getJson('/api/bank/reconciliation', {
    bank_account_id: String(bankAccountId),
    period,
  })
}

// --- Night-audit report repository with sign-off (OH-24) ---------------------

export function getDailyReportDays(params: {
  property_id: string
  from_date?: string
  to_date?: string
}): Promise<DailyReportDaysResponse> {
  const query: Record<string, string> = { property_id: params.property_id }
  if (params.from_date) query.from_date = params.from_date
  if (params.to_date) query.to_date = params.to_date
  return getJson('/api/daily-reports/days', query)
}

export function getDailyReports(params: {
  property_id: string
  from_date?: string
  to_date?: string
  report_type?: string
  review_status?: string
  q?: string
  include_superseded?: boolean
}): Promise<DailyReportsListResponse> {
  const query: Record<string, string> = { property_id: params.property_id }
  if (params.from_date) query.from_date = params.from_date
  if (params.to_date) query.to_date = params.to_date
  if (params.report_type) query.report_type = params.report_type
  if (params.review_status && params.review_status !== 'all') {
    query.review_status = params.review_status
  }
  if (params.q && params.q.trim() !== '') query.q = params.q.trim()
  if (params.include_superseded) query.include_superseded = 'true'
  return getJson('/api/daily-reports', query)
}

export function getDailyReportDetail(reportId: number): Promise<DailyReportDetail> {
  return getJson(`/api/daily-reports/${reportId}`)
}

export async function postDailyReportReview(
  reportId: number,
  body: { status: 'approved' | 'flagged'; note?: string | null },
): Promise<DailyReportDetail> {
  const res = await fetch(`/api/daily-reports/${reportId}/review`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<DailyReportDetail>
}

export async function postSignOffDay(body: {
  property_id: string
  business_date: string
  note?: string | null
}): Promise<SignOffDayResponse> {
  const res = await fetch('/api/daily-reports/sign-off-day', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<SignOffDayResponse>
}

// --- Budgets and variance reporting (OH-8) -----------------------------------

export function getBudgetVersions(params: {
  property_id: string
  fiscal_year?: number
}): Promise<BudgetVersionsResponse> {
  const query: Record<string, string> = { property_id: params.property_id }
  if (params.fiscal_year !== undefined) query.fiscal_year = String(params.fiscal_year)
  return getJson('/api/budgets', query)
}

export function getBudgetVersionDetail(versionId: number): Promise<BudgetVersionDetail> {
  return getJson(`/api/budgets/${versionId}`)
}

export function getBudgetVariance(params: {
  property_id: string
  fiscal_year: number
  from_period?: number
  to_period?: number
  budget_version_id?: number
}): Promise<BudgetVarianceResponse> {
  const query: Record<string, string> = {
    property_id: params.property_id,
    fiscal_year: String(params.fiscal_year),
    from_period: String(params.from_period ?? 1),
    to_period: String(params.to_period ?? 12),
  }
  if (params.budget_version_id !== undefined) {
    query.budget_version_id = String(params.budget_version_id)
  }
  return getJson('/api/budgets/variance', query)
}

export async function downloadBudgetTemplate(propertyId: string): Promise<string> {
  const params = new URLSearchParams({ property_id: propertyId })
  const res = await fetch(`/api/budgets/template?${params.toString()}`, {
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.text()
}

export async function importBudgetFile(body: {
  property_id: string
  fiscal_year: number
  name: string
  notes?: string
  set_as_baseline: boolean
  file: File
}): Promise<BudgetVersionDetail> {
  const form = new FormData()
  form.append('property_id', body.property_id)
  form.append('fiscal_year', String(body.fiscal_year))
  form.append('name', body.name)
  if (body.notes && body.notes.trim() !== '') form.append('notes', body.notes.trim())
  form.append('set_as_baseline', body.set_as_baseline ? 'true' : 'false')
  form.append('file', body.file, body.file.name)
  const res = await fetch('/api/budgets/import', {
    method: 'POST',
    headers: await authHeaders(),
    body: form,
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BudgetVersionDetail>
}

export async function updateBudgetDraftLines(
  versionId: number,
  cells: Array<{ line_kind: string; line_code: string; period_num: number; amount: string }>,
): Promise<BudgetVersionDetail> {
  const res = await fetch(`/api/budgets/${versionId}/lines`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ cells }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BudgetVersionDetail>
}

export async function cloneBudgetVersion(
  versionId: number,
  body: { name: string; notes?: string },
): Promise<BudgetVersionDetail> {
  const res = await fetch(`/api/budgets/${versionId}/clone`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BudgetVersionDetail>
}

export async function activateBudgetVersion(versionId: number): Promise<BudgetVersionDetail> {
  const res = await fetch(`/api/budgets/${versionId}/activate`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BudgetVersionDetail>
}

export async function archiveBudgetVersion(versionId: number): Promise<BudgetVersionDetail> {
  const res = await fetch(`/api/budgets/${versionId}/archive`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BudgetVersionDetail>
}

// --- Receivables & Payables (OH-29) ------------------------------------------

export function getArAccounts(propertyId: string): Promise<{ property_id: string; accounts: ArAccount[] }> {
  return getJson('/api/arap/ar/accounts', { property_id: propertyId })
}

export async function createArAccount(body: {
  property_id: string
  account_name: string
  account_code?: string | null
  payment_terms_days?: number
  notes?: string | null
}): Promise<ArAccount> {
  const res = await fetch('/api/arap/ar/accounts', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ArAccount>
}

export function getArInvoices(
  propertyId: string,
  status?: string,
): Promise<{ property_id: string; invoices: ArInvoice[] }> {
  const query: Record<string, string> = { property_id: propertyId }
  if (status && status !== 'all') query.status = status
  return getJson('/api/arap/ar/invoices', query)
}

export async function createArInvoice(body: {
  property_id: string
  ar_account_id: number
  invoice_number: string
  invoice_date: string
  due_date?: string | null
  amount: string
  memo?: string | null
}): Promise<ArInvoice> {
  const res = await fetch('/api/arap/ar/invoices', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ArInvoice>
}

export async function applyArReceipt(
  invoiceId: number,
  body: {
    receipt_date: string
    amount: string
    cash_account_code?: string
    reference?: string | null
  },
): Promise<{ ar_receipt_id: number; invoice_status: string; journal_entry_id: number | null }> {
  const res = await fetch(`/api/arap/ar/invoices/${invoiceId}/receipts`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{
    ar_receipt_id: number
    invoice_status: string
    journal_entry_id: number | null
  }>
}

export async function syncArFromPms(
  propertyId: string,
): Promise<{ property_id: string; business_date: string | null; synced_count: number; skipped_count: number }> {
  const res = await fetch('/api/arap/ar/sync-from-pms', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ property_id: propertyId }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{
    property_id: string
    business_date: string | null
    synced_count: number
    skipped_count: number
  }>
}

export function getArAging(propertyId: string, asOf?: string): Promise<ArAgingResponse> {
  const query: Record<string, string> = { property_id: propertyId }
  if (asOf) query.as_of = asOf
  return getJson('/api/arap/ar/aging', query)
}

export function getApVendors(propertyId?: string): Promise<{ vendors: ApVendor[] }> {
  const query: Record<string, string> = {}
  if (propertyId) query.property_id = propertyId
  return getJson('/api/arap/ap/vendors', query)
}

export async function createApVendor(body: {
  property_id?: string | null
  name: string
  default_account_code?: string | null
  payment_terms_days?: number
  is_1099?: boolean
  notes?: string | null
}): Promise<ApVendor> {
  const res = await fetch('/api/arap/ap/vendors', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ApVendor>
}

export function getApBills(
  propertyId: string,
  status?: string,
): Promise<{ property_id: string; bills: ApBill[] }> {
  const query: Record<string, string> = { property_id: propertyId }
  if (status && status !== 'all') query.status = status
  return getJson('/api/arap/ap/bills', query)
}

export async function createApBill(body: {
  property_id: string
  vendor_id: number
  invoice_number: string
  bill_date: string
  due_date?: string | null
  lines: Array<{ account_code: string; description: string; amount: string }>
  memo?: string | null
}): Promise<ApBill> {
  const res = await fetch('/api/arap/ap/bills', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ApBill>
}

export async function approveApBill(billId: number): Promise<ApBill> {
  const res = await fetch(`/api/arap/ap/bills/${billId}/approve`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ApBill>
}

export async function voidApBill(billId: number): Promise<ApBill> {
  const res = await fetch(`/api/arap/ap/bills/${billId}/void`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<ApBill>
}

export async function recordApPayment(
  billId: number,
  body: {
    payment_date: string
    amount: string
    cash_account_code?: string
    reference?: string | null
  },
): Promise<{ ap_payment_id: number; bill_status: string; journal_entry_id: number | null }> {
  const res = await fetch(`/api/arap/ap/bills/${billId}/payments`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{
    ap_payment_id: number
    bill_status: string
    journal_entry_id: number | null
  }>
}

export function getApAging(propertyId: string, asOf?: string): Promise<ApAgingResponse> {
  const query: Record<string, string> = { property_id: propertyId }
  if (asOf) query.as_of = asOf
  return getJson('/api/arap/ap/aging', query)
}

const AP_BATCH_FALLBACK_EXT: Record<ApBatchFormat, string> = {
  uk_bacs: '.bacs.csv',
  au_aba: '.aba',
  ca_cpa005: '.cpa005.txt',
  sepa_pain001: '.pain001.xml',
}

function parseContentDispositionFilename(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback
  const utf8Match = /filename\*=UTF-8''([^;\s]+)/i.exec(disposition)
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1])
    } catch {
      return utf8Match[1]
    }
  }
  const quotedMatch = /filename="([^"]+)"/i.exec(disposition)
  if (quotedMatch?.[1]) return quotedMatch[1]
  const plainMatch = /filename=([^;\s]+)/i.exec(disposition)
  if (plainMatch?.[1]) return plainMatch[1].replace(/^["']|["']$/g, '')
  return fallback
}

export async function exportApBatch(
  body: ApBatchExportRequest,
): Promise<{ blob: Blob; filename: string }> {
  const res = await fetch('/api/arap/ap/batch-export', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  const blob = await res.blob()
  const fallback = `ap-batch-${body.property_id}-${body.execution_date}${AP_BATCH_FALLBACK_EXT[body.format]}`
  const filename = parseContentDispositionFilename(res.headers.get('Content-Disposition'), fallback)
  return { blob, filename }
}

// --- Configurable Reporting Packet Export (OH-14) ----------------------------

export function getReportingPacketJson(params: {
  property_id: string
  from_date: string
  to_date: string
  sections?: PacketSection[]
}): Promise<ReportingPacketPayload> {
  const query: Record<string, string> = {
    property_id: params.property_id,
    from_date: params.from_date,
    to_date: params.to_date,
    format: 'json',
  }
  if (params.sections && params.sections.length > 0) {
    query.sections = params.sections.join(',')
  }
  return getJson('/api/reports/packet', query)
}

export async function downloadReportingPacket(params: {
  property_id: string
  from_date: string
  to_date: string
  format: Exclude<PacketFormat, 'json'>
  sections?: PacketSection[]
}): Promise<Blob> {
  const qs = new URLSearchParams({
    property_id: params.property_id,
    from_date: params.from_date,
    to_date: params.to_date,
    format: params.format,
  })
  if (params.sections && params.sections.length > 0) {
    qs.set('sections', params.sections.join(','))
  }
  const res = await fetch(`/api/reports/packet?${qs.toString()}`, {
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.blob()
}

// --- 1-Click CPA / Accountant Reconciliation Pack ----------------------------

export function getReconciliationPack(params: {
  property_id: string
  from_date: string
  to_date: string
  stale_days?: number
}): Promise<ReconciliationPackResponse> {
  const query: Record<string, string | undefined> = {
    property_id: params.property_id,
    from_date: params.from_date,
    to_date: params.to_date,
    format: 'json',
    stale_days: params.stale_days !== undefined ? String(params.stale_days) : undefined,
  }
  return getJson('/api/reports/reconciliation-pack', query)
}

export async function downloadReconciliationPackXlsx(params: {
  property_id: string
  from_date: string
  to_date: string
  stale_days?: number
}): Promise<{ blob: Blob; filename: string }> {
  const qs = new URLSearchParams({
    property_id: params.property_id,
    from_date: params.from_date,
    to_date: params.to_date,
    format: 'xlsx',
  })
  if (params.stale_days !== undefined) {
    qs.set('stale_days', String(params.stale_days))
  }
  const res = await fetch(`/api/reports/reconciliation-pack?${qs.toString()}`, {
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  const blob = await res.blob()
  const fallback = `reconciliation_pack_${params.property_id}_${params.from_date}_${params.to_date}.xlsx`
  const filename = parseContentDispositionFilename(res.headers.get('Content-Disposition'), fallback)
  return { blob, filename }
}

// --- Portfolio Roll-Up (OH-11) -----------------------------------------------

export function getPortfolioRollup(params: {
  from?: string
  to?: string
  period?: string
  properties?: string[]
}): Promise<PortfolioRollupResponse> {
  const query: Record<string, string> = {}
  if (params.period) {
    query.period = params.period
  } else {
    if (params.from) query.from = params.from
    if (params.to) query.to = params.to
  }
  if (params.properties && params.properties.length > 0) {
    query.properties = params.properties.join(',')
  }
  return getJson('/api/portfolio/rollup', query)
}

// --- GOP-to-Net-Income Bridge & DSCR (OH-10) ---------------------------------

export function getGopBridge(params: {
  property_id: string
  from_date: string
  to_date: string
}): Promise<GopBridgeResponse> {
  return getJson('/api/bridge', params)
}

export async function putBridgeConfig(body: {
  property_id: string
  base_mgmt_fee_pct: string
  incentive_mgmt_fee_pct: string
  ffe_reserve_pct: string
  monthly_property_tax: string
  monthly_insurance: string
  monthly_rent_fixed: string
  monthly_depreciation: string
  min_dscr_covenant: string | null
}): Promise<BridgeConfig> {
  const res = await fetch('/api/bridge/config', {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BridgeConfig>
}

export async function createDebtTranche(body: {
  property_id: string
  lender_name: string
  tranche_name: string
  original_principal: string
  current_balance: string
  annual_interest_rate: string
  monthly_principal: string
  monthly_interest: string
  start_date: string
  maturity_date: string
  notes?: string | null
}): Promise<DebtTranche> {
  const res = await fetch('/api/bridge/debt', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<DebtTranche>
}

export async function deactivateDebtTranche(trancheId: number): Promise<DebtTranche> {
  const res = await fetch(`/api/bridge/debt/${trancheId}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<DebtTranche>
}

// --- Notification Delivery (OH-26) -------------------------------------------

export function getNotificationRoutes(propertyId?: string): Promise<NotificationRoute[]> {
  const query: Record<string, string> = {}
  if (propertyId) query.property_id = propertyId
  return getJson('/api/notifications/routes', query)
}

export async function createNotificationRoute(body: {
  property_id: string | null
  channel: NotificationChannel
  event_type: NotificationEventType
  recipient: string
  recipient_name?: string | null
}): Promise<NotificationRoute> {
  const res = await fetch('/api/notifications/routes', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<NotificationRoute>
}

export async function deactivateNotificationRoute(routeId: number): Promise<NotificationRoute> {
  const res = await fetch(`/api/notifications/routes/${routeId}`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<NotificationRoute>
}

export function getNotificationDeliveries(propertyId?: string): Promise<NotificationDelivery[]> {
  const query: Record<string, string> = {}
  if (propertyId) query.property_id = propertyId
  return getJson('/api/notifications/deliveries', query)
}

export async function dispatchDailyDigest(body: {
  property_id: string
  business_date: string
}): Promise<{ dispatched_count: number; deliveries: NotificationDelivery[] }> {
  const res = await fetch('/api/notifications/dispatch/digest', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ dispatched_count: number; deliveries: NotificationDelivery[] }>
}

// --- AI Owner Copilot & Morning Briefing (OH-21) -----------------------------

export function getAiStatus(): Promise<AiStatus> {
  return getJson('/api/ai/status')
}

export function getAiBriefing(params: {
  property_id: string
  date?: string
}): Promise<AiBriefing> {
  return getJson('/api/ai/briefing', {
    property_id: params.property_id,
    date: params.date,
  })
}

export async function postAiAsk(body: AiAskRequest): Promise<AiAskResponse> {
  const res = await fetch('/api/ai/ask', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<AiAskResponse>
}

export async function resolveAnomaly(
  anomalyId: string,
  body: {
    property_id: string
    status: AnomalyResolutionStatus
    note?: string | null
  },
): Promise<{
  anomaly_id: string
  property_id: string
  status: AnomalyResolutionStatus
  note: string | null
  resolved_by: string
  resolved_at: string
}> {
  const res = await fetch(`/api/ai/anomalies/${encodeURIComponent(anomalyId)}/resolve`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{
    anomaly_id: string
    property_id: string
    status: AnomalyResolutionStatus
    note: string | null
    resolved_by: string
    resolved_at: string
  }>
}

export async function restoreAnomaly(
  anomalyId: string,
  propertyId: string,
): Promise<{ restored: boolean; anomaly_id: string }> {
  const res = await fetch(
    `/api/ai/anomalies/${encodeURIComponent(anomalyId)}/resolve?property_id=${encodeURIComponent(propertyId)}`,
    {
      method: 'DELETE',
      headers: await authHeaders(),
    },
  )
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ restored: boolean; anomaly_id: string }>
}

// --- Consent-Gated Support Access (Sprint 3) ---------------------------------

export function getSupportGrants(): Promise<SupportGrantsResponse> {
  return getJson('/api/support/grants')
}

export async function createSupportGrant(
  body: CreateSupportGrantBody,
): Promise<CreatedSupportGrant> {
  const res = await fetch('/api/support/grants', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<CreatedSupportGrant>
}

export async function revokeSupportGrant(grantId: number): Promise<RevokedSupportGrant> {
  const res = await fetch(`/api/support/grants/${grantId}/revoke`, {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<RevokedSupportGrant>
}

export async function redeemSupportCode(code: string): Promise<RedeemSupportCodeResponse> {
  const res = await fetch('/api/support/redeem', {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ code }),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<RedeemSupportCodeResponse>
}

export async function endSupportSession(): Promise<EndSupportSessionResponse> {
  const res = await fetch('/api/support/end', {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<EndSupportSessionResponse>
}

// --- Self-Serve Stripe Billing (Sprint 4 / OH-19) ----------------------------

export function getBillingStatus(): Promise<BillingStatus> {
  return getJson('/api/billing/status')
}

export async function createBillingCheckout(
  planCode?: BillingPlanCode,
): Promise<BillingCheckoutResponse> {
  const res = await fetch('/api/billing/checkout', {
    method: 'POST',
    headers: await authHeaders(
      planCode ? { 'Content-Type': 'application/json' } : undefined,
    ),
    ...(planCode ? { body: JSON.stringify({ plan_code: planCode }) } : {}),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BillingCheckoutResponse>
}

export async function createBillingPortal(): Promise<BillingPortalResponse> {
  const res = await fetch('/api/billing/portal', {
    method: 'POST',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<BillingPortalResponse>
}

// --- Admin Night-Audit Inbox -------------------------------------------------

export type InboxListParams = {
  property_id?: string
  status?: InboxStatusFilter
  channel?: InboxChannel
  format?: InboxFormat
  q?: string
  date_from?: string
  date_to?: string
  limit?: number
  offset?: number
}

export function getInboxItems(params: InboxListParams = {}): Promise<InboxListResponse> {
  const trimmedQ = params.q?.trim()
  return getJson('/api/inbox', {
    property_id: params.property_id,
    status: params.status,
    channel: params.channel,
    format: params.format,
    q: trimmedQ ? trimmedQ : undefined,
    date_from: params.date_from || undefined,
    date_to: params.date_to || undefined,
    limit: params.limit !== undefined ? String(params.limit) : undefined,
    offset: params.offset !== undefined ? String(params.offset) : undefined,
  })
}

export function getInboxItem(itemId: number): Promise<InboxDetailResponse> {
  return getJson(`/api/inbox/${itemId}`)
}

export function getInboxPreview(itemId: number): Promise<InboxPreviewResponse> {
  return getJson(`/api/inbox/${itemId}/preview`)
}

export async function reprocessInboxItem(
  itemId: number,
  body: InboxReprocessBody = {},
): Promise<InboxReprocessResponse> {
  const res = await fetch(`/api/inbox/${itemId}/reprocess`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<InboxReprocessResponse>
}

export async function downloadInboxItem(itemId: number, fallbackFilename: string): Promise<void> {
  const res = await fetch(`/api/inbox/${itemId}/download`, {
    method: 'GET',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  const blob = await res.blob()
  const disposition = res.headers.get('Content-Disposition') ?? ''
  const match = /filename="([^"]+)"/.exec(disposition)
  const filename = match?.[1] || fallbackFilename || `inbox-item-${itemId}`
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

// --- STR / Weekly STAR Benchmarks (OH-13) ------------------------------------

export function getStrBenchmarks(
  property: string,
  weekEnd?: string,
): Promise<StrBenchmarksResponse> {
  return getJson('/api/benchmarks/str', {
    property,
    week_end: weekEnd,
  })
}

export async function uploadStrReport(
  property: string,
  file: File,
): Promise<StrUploadResponse> {
  const form = new FormData()
  form.append('file', file, file.name)
  const qs = new URLSearchParams({ property })
  const res = await fetch(`/api/benchmarks/str/upload?${qs}`, {
    method: 'POST',
    headers: await authHeaders(),
    body: form,
  })
  if (res.status === 401) {
    redirectToLogin()
    await raiseApiError(res)
  }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<StrUploadResponse>
}

// --- Direct Cloud PMS API connectors (Phase 1C) ------------------------------

export function getPmsConnections(): Promise<PmsConnectionsResponse> {
  return getJson('/api/pms/connections')
}

export function getPropertyPmsConnection(
  propertyId: string,
): Promise<PropertyPmsConnectionResponse> {
  return getJson(`/api/properties/${encodeURIComponent(propertyId)}/pms-connection`)
}

export async function savePropertyPmsConnection(
  propertyId: string,
  body: SavePmsConnectionRequest,
): Promise<PropertyPmsConnectionResponse> {
  const res = await fetch(`/api/properties/${encodeURIComponent(propertyId)}/pms-connection`, {
    method: 'PUT',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<PropertyPmsConnectionResponse>
}

export function getCloudbedsAuthorizeUrl(propertyId: string): Promise<AuthorizeUrl> {
  return getJson(`/api/properties/${encodeURIComponent(propertyId)}/pms-connection/authorize`)
}

export function getPmsAuthorizeUrl(
  propertyId: string,
  provider: 'cloudbeds' | 'apaleo' = 'cloudbeds',
): Promise<AuthorizeUrl> {
  return getJson(`/api/properties/${encodeURIComponent(propertyId)}/pms-connection/authorize`, {
    provider,
  })
}

export async function deletePropertyPmsConnection(
  propertyId: string,
): Promise<{ disconnected: boolean; property_id: string }> {
  const res = await fetch(`/api/properties/${encodeURIComponent(propertyId)}/pms-connection`, {
    method: 'DELETE',
    headers: await authHeaders(),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<{ disconnected: boolean; property_id: string }>
}

export async function syncPropertyPms(
  propertyId: string,
  businessDate?: string,
): Promise<PmsSyncResult> {
  const res = await fetch(`/api/properties/${encodeURIComponent(propertyId)}/pms-connection/sync`, {
    method: 'POST',
    headers: await authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(businessDate ? { business_date: businessDate } : {}),
  })
  if (res.status === 401) { redirectToLogin(); await raiseApiError(res) }
  if (!res.ok) await raiseApiError(res)
  return res.json() as Promise<PmsSyncResult>
}
