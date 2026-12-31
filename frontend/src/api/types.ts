// TypeScript mirrors of the Pydantic response models in src/usali/portal_api.py
// (field-for-field). Conventions shared with the backend:
//   - Decimal amounts serialize as exact strings, never floats -> typed `string`.
//   - Dates serialize as ISO `YYYY-MM-DD` strings -> typed `string`.

// --- SOS report -------------------------------------------------------------

export interface SosLine {
  major: string
  sub_category: string
  line_item: string
  total: string
}

export interface DeptSection {
  sub_category: string
  lines: SosLine[]
  total: string
}

export interface SegmentLine {
  segment: string
  rooms: string
  room_revenue: string
}

export interface MetricRow {
  metric_code: string
  day: string | null
  mtd: string | null
  ytd: string | null
  day_prior: string | null
  mtd_prior: string | null
  ytd_prior: string | null
}

// Pillar B3: labor promoted from approved timecards, unioned into the SOS.
// Schedule 14 = estimated payroll expense; Schedule 15 = hours/OT/FTE. Amounts
// and hours are exact decimal strings; est_cost is an ESTIMATE.
export interface LaborLine {
  department: string
  hours: string
  ot_hours: string
  // null when the department's cost is suppressed (single-employee rate-
  // derivation guard) — hours still carry.
  est_cost: string | null
}

// Pillar C3: estimate vs provider-actual labor for the processed pay periods
// intersecting the SOS window. Mirrors LaborVarianceLineModel in portal_api.py
// field-for-field. Null money = suppressed (single-employee department, on
// EITHER side) — the burden too, since burden ~ a fixed % of gross would
// re-derive the rate. Hours still carry.
export interface LaborVarianceLine {
  department: string
  est_cost: string | null
  actual_gross: string | null
  employer_burden: string | null
  variance: string | null
  hours_actual: string
  alert: boolean
}

// Mirrors LaborVarianceModel. Estimate/actual cover the FULL pay periods
// listed in `periods` (a period can extend past the SOS window — the labels
// are the honest explanation). Totals EXCLUDE suppressed departments on both
// sides (complementary suppression).
export interface LaborVariance {
  lines: LaborVarianceLine[]
  periods: string[]
  est_total: string
  actual_total: string
  variance_total: string
  burden_total: string
  alert: boolean
  suppressed_departments: number
  unpriced_hours: string
}

export interface SosReport {
  property_id: string
  pms_source: string
  business_date: string | null
  date_from: string | null
  date_to: string | null
  operated_departments: DeptSection[]
  misc_income: SosLine[]
  misc_income_total: string
  total_operating_revenue: string
  taxes: SosLine[]
  taxes_total: string
  settlements: SosLine[]
  settlements_total: string
  other: SosLine[]
  other_total: string
  rooms_segments: SegmentLine[]
  statistics: MetricRow[]
  // Pillar B3: labor sections, ESTIMATES kept outside the operating-revenue
  // reconciliation (labor is expense, not revenue). labor_fte is null when
  // there are no promoted hours.
  payroll_expense: LaborLine[]
  payroll_expense_total: string
  labor_hours_total: string
  labor_ot_hours_total: string
  labor_fte: string | null
  // Count of departments whose cost is hidden (single-employee guard);
  // payroll_expense_total EXCLUDES them. labor_unpriced_hours = hours worked at
  // est_cost 0 (no rate on file) — Schedule 14 flags both honestly.
  labor_suppressed_departments: number
  labor_unpriced_hours: string
  // Pillar C3: estimate vs provider-actual for the pay periods intersecting
  // the window. Null when no processed pay run touches it.
  labor_variance: LaborVariance | null
  // Set by the API for a source that does not back the statement's revenue
  // side; src/usali/reporting.py chooses it, and tests/test_sos_source_notice.py::
  // test_statistics_only_statement_carries_the_notice_and_the_statistics pins
  // the shape it arrives with. Statement renders it in place of the revenue
  // sections and keeps statistics and labor.
  source_notice: string | null
}

// --- Coverage report --------------------------------------------------------

export interface NeedsReviewEntry {
  code: string
  line_item: string
  notes: string | null
}

export interface FinancialCoverage {
  dictionary_entries: number
  by_confidence: Record<string, number>
  by_review_status: Record<string, number>
  needs_review: NeedsReviewEntry[]
  staged_codes: number
  mapped_codes: number
  missing_codes: string[]
  exception_count: number
  gl_mapped: number
  gl_unmapped_codes: string[]
}

export interface SegmentCoverage {
  dictionary_entries: number
  needs_review: NeedsReviewEntry[]
  staged_codes: number
  mapped_codes: number
  unmapped_codes: string[]
}

export interface StatisticsCoverage {
  dictionary_entries: number
  staged_labels: number
  mapped_labels: number
  unmapped_labels: string[]
}

export interface SourceCoverage {
  pms_source: string
  financial: FinancialCoverage
  segments: SegmentCoverage
  statistics: StatisticsCoverage
}

export interface CoverageReport {
  sources: SourceCoverage[]
}

// --- Drill-through + property picker ---------------------------------------

export interface StagedTxn {
  stage_id: number
  pms_source: string
  business_date: string
  pms_trx_code: string
  pms_trx_desc: string | null
  amount: string
  source_file: string
}

export interface PropertyInfo {
  property_id: string
  pms_source: string
  first_date: string | null
  last_date: string | null
  // Registry display name (e.g. "HOLIDAY INN & SUITES SAN JOSE"); null when
  // the id has facts but no registry row.
  name: string | null
  country_code?: string
  currency?: string
  locale?: string
  timezone?: string
}

export type KioskAuthMode = 'pin' | 'badge_nfc' | 'photo_audit' | 'biometric_opt_in'

export interface BiometricPosture {
  status: 'allowed' | 'prohibited' | 'unknown'
  requires_written_release: boolean
  requires_cai_declaration_days: number
  citation: string | null
}

export type CreatePropertyRequest = {
  property_id: string
  name: string
  pms_source: string
  wage_jurisdiction?: string
  total_rooms?: number | null
  calendar_type?: 'calendar_month' | '4-4-5' | null
  fiscal_year_start_month?: number
  country_code?: string
  currency?: string
  locale?: string
  timezone?: string
  kiosk_auth_mode?: KioskAuthMode
  biometric_enabled?: boolean
  biometric_notice_version?: string | null
  punch_photo_retention_days?: number
  biometric_cai_declaration_date?: string | null
}

export type CreatePropertyResponse = {
  property_id: string
  name: string
  pms_source: string
  wage_jurisdiction: string
  total_rooms: number | null
  calendar_type: 'calendar_month' | '4-4-5' | null
  fiscal_year_start_month: number | null
  country_code?: string
  currency?: string
  locale?: string
  timezone?: string
  kiosk_auth_mode?: KioskAuthMode
  biometric_enabled?: boolean
  biometric_notice_version?: string | null
  punch_photo_retention_days?: number
  biometric_cai_declaration_date?: string | null
  biometric_posture?: BiometricPosture
}

export type UpdatePropertyRequest = {
  pms_source?: string
  detection_aliases?: string[]
  country_code?: string
  currency?: string
  locale?: string
  timezone?: string
  kiosk_auth_mode?: KioskAuthMode
  biometric_enabled?: boolean
  biometric_notice_version?: string | null
  punch_photo_retention_days?: number
  biometric_cai_declaration_date?: string | null
}

export type UpdatePropertyResponse = {
  property_id: string
  name: string
  pms_source: string
  detection_aliases: string[]
  country_code?: string
  currency?: string
  locale?: string
  timezone?: string
  kiosk_auth_mode?: KioskAuthMode
  biometric_enabled?: boolean
  biometric_notice_version?: string | null
  punch_photo_retention_days?: number
  biometric_cai_declaration_date?: string | null
  biometric_posture?: BiometricPosture
}

export interface Department {
  department_id: number
  property_id: string
  name: string
}

// --- CPA monthly pack (P8) ----------------------------------------------------

export interface SalesLine {
  major: string
  sub_category: string
  line_item: string
  mtd_amount: string
  day_count: number
}

export interface SalesReport {
  lines: SalesLine[]
  total_operating_revenue: string
}

export interface TaxLine {
  line_item: string
  gl_account_code: string | null
  mtd_amount: string
}

export interface TaxReport {
  lines: TaxLine[]
  taxes_total: string
  room_revenue_base: string
}

/**
 * `opening_balance` is the FIRST reported balance IN the month, not the prior
 * month's close — with daily trial-balance ingestion the two coincide, but
 * after an ingestion gap the opening is simply the earliest date that
 * reported. (Carried from the backend ArLine docstring; the UI must label
 * this honestly — "First reported", not a bare "Opening".)
 */
export interface ArLine {
  ledger_code: string
  ledger_name: string
  opening_balance: string
  closing_balance: string
  movement: string
}

export interface ArReport {
  balances: ArLine[]
}

export interface CpaPack {
  property_id: string
  pms_source: string
  month: string
  sales: SalesReport
  taxes: TaxReport
  ar: ArReport
}

// --- QBO push (P8) --------------------------------------------------------------
// Request params/bodies use the API's `property`/`date`/`month` aliases while
// responses emit `property_id`/`business_date` — that asymmetry is the backend
// contract (QboPushRequest field aliases in portal_api.py), mirrored on purpose.

export interface JeLine {
  gl_account_code: string
  account_name: string
  posting: 'Debit' | 'Credit'
  amount: string // always positive; direction is `posting`
  memo: string
}

export interface JePlan {
  property_id: string
  business_date: string
  lines: JeLine[]
  total_debits: string
  total_credits: string
  request_hash: string
}

/** Ledger rows record actual push attempts — `already-pushed` is a push
 * OUTCOME (nothing new recorded), so it never appears here. */
export type PushLedgerStatus = 'pushed' | 'failed' | 'stale'

export interface PushLedgerRow {
  push_id: number
  property_id: string
  business_date: string
  request_hash: string
  qbo_je_id: string | null
  status: PushLedgerStatus
  message: string | null
  pushed_at: string // ISO datetime with offset — safe for `new Date()`
  provider?: string
}

/** `stale` and `failed` arrive as HTTP 200 — consumers must branch on
 * `status`, never treat a resolved push call as success. */
export type PushResultStatus = 'pushed' | 'already-pushed' | 'stale' | 'failed'

export interface PushResult {
  status: PushResultStatus
  qbo_je_id: string | null
  message: string | null
}

/** One entry of the structured 422 `detail: {"unmapped": [...]}` the QBO
 * preview/push endpoints return when GL curation is incomplete. */
export interface UnmappedGlLine {
  major: string
  sub_category: string
  line_item: string
}

// --- POST /ingest result (see server.py's ingest handler) --------------------

export interface IngestResult {
  pms_source: string
  report_type: string
  property_id: string
  business_date: string
  staged: number
  mapped: number
  unmapped: number
  skipped: number
}

// --- Employees / onboarding (A2.3) ------------------------------------------

export type EmploymentStatus = 'active' | 'inactive' | 'leave' | 'terminated'

export interface Employee {
  employee_id: number
  property_id: string
  department_id: number | null
  full_name: string
  pay_type: string
  // D2: GM-maintained scheduling aid ("can't work Tuesdays") — operational,
  // never money/medical. Written via PUT /api/schedule/employees/{id}/
  // availability-note; travels on the roster the builder already loads.
  availability_note: string | null
  // E3 classification/compliance — metadata, never money. Written via
  // PATCH /api/employees/{id}; `terminated` only via the terminate action.
  // The compliance trio (i9/w4/completeness) is null for callers below the
  // onboarder/payroll tier — need-to-know, not an absence of data.
  employment_status: EmploymentStatus
  full_part_time: 'full_time' | 'part_time' | null
  i9_submitted_on: string | null
  w4_submitted_on: string | null
  payroll_data_complete: boolean | null
  // Phase 0B: photo-free kiosk PIN & per-employee biometric opt-out / locale.
  has_kiosk_pin?: boolean
  biometric_opt_out?: boolean
  preferred_locale?: string | null
}

/** One person's worked hours and estimated cost over a window, from the same
 *  promoted labor facts Schedule 14 is built on. */
export interface EmployeeWork {
  employee_id: number
  hours: string
  ot_hours: string
  /** null = WITHHELD, not zero. Cost over hours is the person's effective pay
   *  rate, so the server serves it only to the roles that may see a rate
   *  (payroll_admin / org_admin / property_gm). A department manager gets real
   *  hours beside a null — they run the schedule, they do not price it. */
  est_cost: string | null
}

export interface EmployeeUpdate {
  full_name?: string
  pay_type?: string
  department_id?: number
  effective_from?: string
  biometric_opt_out?: boolean
  preferred_locale?: string | null
}

// --- Labor analytics (payroll dashboard) -------------------------------------
// Mirrors LaborAnalyticsModel in src/usali/portal_api.py. Every money figure is
// a DEPARTMENT aggregate carrying the statement's own suppression.

export interface LaborDay {
  business_date: string
  hours: string
  ot_hours: string
  /** Disclosed departments only, decided per day — see reporting._discloses. */
  est_cost: string
  rooms_occupied: string | null
  revenue: string | null
  /** Hours per department on this day, keyed by department name. HOURS ONLY:
   *  a per-day per-department cost would re-derive a solo employee's rate. */
  department_hours: Record<string, string>
}

export interface LaborDepartment {
  department: string
  hours: string
  ot_hours: string
  /** null = suppressed: fewer than two priced employees on a day carrying cost. */
  est_cost: string | null
  target_hours: string | null
}

export interface LaborAnalytics {
  property_id: string
  date_from: string
  date_to: string
  days: LaborDay[]
  departments: LaborDepartment[]
  hours_total: string
  ot_hours_total: string
  cost_total: string
  revenue_total: string
  rooms_total: string
  fte: string | null
  suppressed_departments: number
  unpriced_hours: string
}

/** The hourly rate on an employee's primary placement. Decimal as a string —
 *  money never becomes a float. payroll_admin-gated and audited on both sides. */
export interface PayRate {
  employee_id: number
  pay_rate: string | null
}

export interface SetPayRateBody {
  pay_rate: string
  /** Rates are effective-dated: a new rate opens from this day and the previous
   *  one closes, so days already worked keep costing what they cost. */
  effective_from?: string}

export interface Onboarded {
  employee_id: number
  keycloak_subject: string | null
  property_id: string
  full_name: string
}

export interface OnboardEmployeeRequest {
  full_name: string
  email: string | null
  property: string
  pay_type: string
  role: string | null
  department_id: number | null
}

export interface Me {
  subject: string
  username: string
  roles: string[]
}

// --- Payroll PII vault (Pillar C1) -------------------------------------------
// Mirrors PublicKeyModel / ProfileStatus / ProfileBody in src/usali/pii_api.py.

export interface PayrollPublicKey {
  key_id: string
  suite: string
  public_key: string // base64 SEC1 uncompressed P-256 point
}

export type TaxIdType =
  | 'us_ssn'
  | 'uk_nino'
  | 'ca_sin'
  | 'au_tfn'
  | 'nz_ird'
  | 'de_steuer_id'
  | 'in_pan'
  | 'ae_emirates_id'

export type DepositRailScheme =
  | 'us_ach'
  | 'uk_bacs'
  | 'sepa_iban'
  | 'ca_eft'
  | 'au_becs'
  | 'nz_bank'
  | 'in_neft'
  | 'ae_iban'

// The vault has NO read path: status is booleans only, never a sealed value or
// plaintext. The deposit destination left this surface in E5 — see the
// deposit-accounts types below.
export interface PayrollProfileStatus {
  employee_id: number
  ssn_on_file: boolean
  tax_elections_on_file: boolean
  tax_id_type?: TaxIdType
}

// Each sealed field is a SealedEnvelope JSON string (see lib/piiSeal.ts). Only
// PROVIDED fields are written (blind overwrite).
export interface SealedProfileBody {
  ssn?: string
  tax_elections?: string
  tax_id_type?: TaxIdType
}

// --- Deposit accounts (E5) ---------------------------------------------------
// Mirrors DepositAccountBody / DepositAccountsStatus in src/usali/pii_api.py.
// The chain routes NET pay: amount/percent rows carve pieces off, and exactly
// one `remainder` row — always LAST — receives everything left. PUT replaces
// the WHOLE chain (full re-entry + re-seal, the C1 contract); ordinals are
// server-assigned from array position.

export type AllocationType = 'amount' | 'percent' | 'remainder'

export interface DepositAccountBody {
  allocation_type: AllocationType
  allocation_value: string | null // decimal string; null iff remainder
  account_type: 'checking' | 'savings' | null
  sealed_account: string // SealedEnvelope JSON, aad `${employeeId}:deposit:${ordinal}:account` ("" for non-ACH rails)
  sealed_routing: string // aad `${employeeId}:deposit:${ordinal}:routing` ("" for non-ACH rails)
  rail_scheme?: DepositRailScheme
  sealed_payload?: string | null // SealedEnvelope JSON, aad `${employeeId}:deposit:${ordinal}:payload`
}

export interface DepositAccountsBody {
  accounts: DepositAccountBody[]
}

export interface DepositAccountStatus {
  ordinal: number
  allocation_type: AllocationType
  allocation_value: string | null
  // null on migration-backfilled rows or non-ACH rail rows
  account_type: string | null
  account_on_file: boolean
  routing_on_file: boolean
  rail_scheme?: DepositRailScheme
  payload_on_file?: boolean
}

export interface DepositAccountsStatus {
  employee_id: number
  accounts: DepositAccountStatus[]
}

// --- Pay runs (Pillar C2) ------------------------------------------------------
// Mirrors PayRunCreateBody / PayRunSummary / DepartmentAggregate / PayRunDetail /
// FetchResultsModel in src/usali/payroll_run_api.py field-for-field. Money is
// department-AGGREGATE only — the API never returns per-employee amounts (those
// stay encrypted at rest for C3's payroll-admin detail endpoint).

export interface PayRunCreateBody {
  property: string
  in_period: string // ISO date; any date inside the target pay period
}

export interface PayRunSummary {
  pay_run_id: number
  property_id: string
  period_start: string
  period_end: string
  check_date: string
  status: string // "draft" | "submitted" | "processed" | "failed"
  provider: string
}

export interface DepartmentAggregate {
  department: string
  hours: string
  gross: string
  employer_burden: string
}

export interface PayRunDetail extends PayRunSummary {
  failure_reason: string | null
  department_aggregates: DepartmentAggregate[]
}

export interface FetchResultsResponse {
  status: string
  lines: number
}

// Mirrors PayRunLineModel / PayRunLinesModel in src/usali/payroll_run_api.py
// field-for-field (Pillar C3): the ONLY per-employee money read in the system.
// The server audits EVERY read of this endpoint, so the UI must request it only
// on an explicit user action — never as a side effect of navigation.

export interface PayRunLineDetail {
  employee_id: number
  employee_name: string
  hours: string
  gross: string
  employee_taxes: string
  employer_taxes: string
  net: string
}

export interface PayRunLines {
  pay_run_id: number
  status: string
  lines: PayRunLineDetail[]
}

// --- Kiosk time capture (B1) -------------------------------------------------

// Mirrors DeviceModel / EnrolledModel in kiosk.py (operator-side admin).
export interface KioskDeviceInfo {
  device_id: number
  property_id: string
  name: string
  revoked: boolean
}

export interface EnrolledKiosk {
  device_id: number
  property_id: string
  name: string
  token: string // plaintext — returned exactly once, at enrollment
}

export interface KioskEmployee {
  employee_id: number
  full_name: string
  preferred_locale?: string | null
}

/** A roster tile. `state` is on the ROSTER response only — search deliberately
 *  omits it, so a typed name never discloses whether that person is working. */
export interface KioskRosterEmployee extends KioskEmployee {
  state: 'out' | 'in' | 'on_break'
}

export type PunchType = 'clock_in' | 'lunch_start' | 'lunch_end' | 'clock_out'

/** Mirrors PunchStateModel in src/usali/kiosk.py. `allowed` is the punch
 *  order rule as the server will enforce it — the kiosk offers exactly these
 *  and never guesses at the sequence itself. */
export interface KioskPunchState {
  employee_id: number
  state: 'out' | 'in' | 'on_break'
  allowed: PunchType[]
}

export interface Punched {
  punch_id: number
  employee_id: number
  punch_type: PunchType
  business_date: string
}

// Kiosk my-week (D2): mirrors MyWeekShiftModel/MyWeekModel in
// src/usali/kiosk.py — published schedule only, the tapped employee's OWN
// shifts only, hours-and-times only (never money).
export interface KioskWeekShift {
  business_date: string // ISO YYYY-MM-DD
  department: string // name only — the kiosk shows words, not ids
  start_time: string // "HH:MM"
  end_time: string // "HH:MM"
  crosses_midnight: boolean
}

export interface KioskMyWeek {
  employee_id: number
  week_start: string
  published: boolean // false = no PUBLISHED schedule for this week (drafts invisible)
  shifts: KioskWeekShift[]
}

// --- Face-first kiosk (Pillar F) ---------------------------------------------
// Mirrors KioskConfigModel/IdentifyResultModel in src/usali/kiosk.py.

export interface KioskConfig {
  // True only when matching is enabled AND this device's state has an
  // encoded biometric posture — the kiosk picks camera-first vs roster on it.
  matching_enabled: boolean
  kiosk_auth_mode?: KioskAuthMode
  require_photo?: boolean
  require_pin?: boolean
  property_locale?: string
}

export interface KioskIdentifyResult {
  // no_template is collapsed into no_match server-side, and the raw score
  // never leaves the server — the device population reads neither
  // enrollment posture nor how close a probe got (F8 disclosure lens).
  state: 'matched' | 'no_match' | 'no_face'
  employee_id?: number | null
  full_name?: string | null
  preferred_locale?: string | null
}

// F7: enrollment status for the Employees page — mirrors
// FaceTemplateStatusModel in src/usali/face_enrollment.py. The embedding has
// NO read path; status is everything this surface ever sees.
export interface FaceTemplateStatus {
  employee_id: number
  enrolled: boolean
  model_version?: string | null
  notice_version?: string | null
  created_at?: string | null
}

// Mirrors FaceTemplateModel — the 201 body from enrollment.
export interface FaceTemplateEnrolled {
  employee_id: number
  model_version: string
  notice_version: string | null
}

// --- Scheduling (Pillar D1) --------------------------------------------------
// Mirrors TemplateBody/TemplateModel/WeekBody/ShiftBody/ShiftModel/WeekModel
// and the Projection* models in src/usali/schedule_api.py field-for-field.
// Conventions carried from the backend: request bodies use the `property`
// alias while responses emit `property_id` (the P8 asymmetry, on purpose);
// times serialize as zero-padded "HH:MM" strings (no seconds); dates as ISO
// `YYYY-MM-DD`; hours/cost decimals as exact strings.

export interface TemplateCreateBody {
  property: string
  department_id: number
  name: string
  start_time: string // "HH:MM"
  end_time: string // "HH:MM"
  crosses_midnight: boolean
}

export interface ShiftTemplate {
  template_id: number
  property_id: string
  department_id: number
  name: string
  start_time: string // "HH:MM"
  end_time: string // "HH:MM"
  crosses_midnight: boolean
}

export interface ScheduleWeekCreateBody {
  property: string
  week_start: string // ISO date; MUST be on the payroll Monday grid — the
  // server is authoritative and 422s off-grid dates (rendered verbatim).
}

export interface ShiftCreateBody {
  business_date: string
  department_id: number
  start_time: string // "HH:MM"
  end_time: string // "HH:MM"
  crosses_midnight: boolean
  employee_id: number | null // null = OPEN shift (planned, unassigned)
  template_id: number | null // provenance only
}

export interface ScheduleShift {
  shift_id: number
  schedule_id: number
  business_date: string
  department_id: number
  start_time: string // "HH:MM"
  end_time: string // "HH:MM"
  crosses_midnight: boolean
  employee_id: number | null
  template_id: number | null
}

export interface ScheduleWeek {
  schedule_id: number
  property_id: string
  week_start: string
  status: string // "draft" | "published"
  version: number // 0 until first publish; bumped on each publish
  published_at: string | null // ISO timestamp of the latest publish; null on draft
  shifts: ScheduleShift[]
}

// THE MONEY DISCIPLINE (B3/C2/C3, carried to schedules): per-employee fields
// are HOURS ONLY; money exists solely as department aggregates with the
// fewer-than-two-assigned-employees suppression (est_cost null) and a
// complementary total. Never add a per-employee money field here.

export interface ScheduleProjectionEmployee {
  employee_id: number
  full_name: string
  total_hours: string
  regular_hours: string
  ot_hours: string
}

export interface ScheduleProjectionWarning {
  code: string // "scheduled_overtime" | "clopening" | "seventh_day"
  employee_id: number
  full_name: string
  business_date: string
  hours: string // OT hours for scheduled_overtime; "0.00" otherwise — never money
}

export interface ScheduleProjectionDepartment {
  department: string
  hours: string
  est_cost: string | null // null = suppressed (< 2 distinct assigned employees)
}

export interface ScheduleProjection {
  schedule_id: number
  week_start: string
  // D3: last day whose PUNCHED hours were merged into the projection
  // ("Includes actual hours through …"); null when the week is not current.
  merged_through: string | null
  employees: ScheduleProjectionEmployee[]
  warnings: ScheduleProjectionWarning[]
  departments: ScheduleProjectionDepartment[]
  total_est_cost: string // sums ONLY non-suppressed departments (complementary)
  suppressed_departments: number
  unpriced_hours: string // assigned hours carrying no cost (exempt or rate-less)
}

// --- Scheduling targets / forecast / standards (Pillar D2) -------------------
// Mirrors StandardBody/StandardModel, ForecastDayBody/ForecastBody/
// ForecastDayModel/ForecastSavedModel, TargetDayModel/TargetDepartmentModel/
// TargetsModel and AvailabilityNoteModel in src/usali/schedule_api.py
// field-for-field. THE MONEY RULE: targets are HOURS-only — a target cost
// would need an average department rate, which for a small priced population
// IS an individual's rate. No money-shaped field may ever appear here.

export type StandardBasis = 'fixed_hours_per_day' | 'minutes_per_occupied_room'

export interface StandardUpsertBody {
  property: string
  department_id: number
  basis: StandardBasis
  value: number // hours or minutes — never money
}

export interface LaborStandard {
  standard_id: number
  property_id: string
  department_id: number
  basis: string
  value: string // "16.00" — the numeric-string convention, 2dp
}

export interface ForecastDay {
  business_date: string
  occupied_rooms: number | null // null = the GM has not forecast this day
  // History hints from our own promoted ROOMS_OCCUPIED facts. Hints inform,
  // never dictate — and they NEVER auto-fill the input.
  hint_same_day_last_week: number | null
  hint_trailing_avg: number | null
}

export interface ForecastUpsertBody {
  property: string
  days: { business_date: string; occupied_rooms: number }[]
}

export interface ForecastSaved {
  property_id: string
  saved: number
}

export interface TargetDay {
  business_date: string
  // null = no standard for the department, or a per-room day with no
  // forecast — null, NOT zero: absence of a forecast is not zero demand.
  target_hours: string | null
  scheduled_hours: string
}

export interface TargetDepartment {
  department: string
  days: TargetDay[]
  target_total: string | null // sums the NON-null days; null when every day is
  scheduled_total: string
  days_without_forecast: number
}

export interface ScheduleTargets {
  schedule_id: number
  week_start: string
  departments: TargetDepartment[]
}

export interface AvailabilityNote {
  employee_id: number
  availability_note: string | null
}

// --- CRM demand (Pillar J) ---------------------------------------------------
// Mirrors DemandSurfaceModel/DemandDayModel/DemandCapabilitiesModel in
// src/usali/crm_api.py field-for-field. Demand INFORMS the forecast, never
// becomes it: nothing here is a target and nothing auto-fills an input. A
// null figure means "this provider does not speak that dimension" — render
// an absent chip part, NEVER a 0 (the D2 forecast-null rule). `labels`
// (block/event names — a wedding's name is somebody's name) are scheduler-
// surface working data: this page only, never the kiosk.

export interface DemandCapabilities {
  rooms_on_books: boolean
  group_rooms: boolean
  event_covers: boolean
}

export interface DemandDay {
  stay_date: string
  rooms_on_books: number | null
  group_rooms: number | null
  event_covers: number | null
  labels: string
  pulled_at: string // the as-of stamp — say WHEN a figure is from
}

export interface DemandSurface {
  configured: boolean // false = no CRM provider configured; render nothing
  provider: string | null
  capabilities: DemandCapabilities
  days: DemandDay[]
}

// --- Schedule adherence (Pillar D3) ------------------------------------------
// Mirrors AdherenceDayModel/AdherenceDepartmentModel/AdherenceExceptionModel/
// AdherenceModel in src/usali/schedule_api.py field-for-field. ELAPSED days
// only (strictly before as_of — the future has nothing to adhere to); punched
// hours come from B2's merged timeline, so manager-corrected days are clean.
// THE MONEY RULE: every employee-level row is HOURS ONLY — no money-shaped
// field may ever appear here.

export interface AdherenceDay {
  business_date: string
  scheduled_hours: string
  punched_hours: string
}

export interface AdherenceDepartment {
  department: string
  days: AdherenceDay[]
  scheduled_total: string
  punched_total: string
}

export type AdherenceExceptionCode = 'no_show' | 'unscheduled_punch' | 'deviation'

export interface AdherenceException {
  code: AdherenceExceptionCode
  employee_id: number
  full_name: string
  business_date: string
  scheduled_hours: string
  punched_hours: string
}

export interface ScheduleAdherence {
  schedule_id: number
  week_start: string
  as_of: string
  departments: AdherenceDepartment[]
  exceptions: AdherenceException[]
}

// --- Timecards (B2) ----------------------------------------------------------
// Mirrors DayModel / TimecardModel / TimecardSummaryModel in timecard_api.py.

export interface TimecardDayPunch {
  punch_id: number
  punch_type: string
  punched_at: string
  // False for purged AND never-stored alike: the manager-facing meaning
  // ("no evidence to show") is the same.
  has_photo: boolean
  // F6: server-side verification verdict from punch time. verified=green,
  // unverified=red (gates approval until acknowledged), no_template=grey
  // (cold start), null=recorded before/without matching.
  match_state: 'verified' | 'unverified' | 'no_template' | null
  match_score: number | null
}

export interface TimecardDay {
  business_date: string
  worked_minutes: number
  warnings: string[]
  punches: TimecardDayPunch[]
}

export interface TimecardSummary {
  timecard_id: number
  employee_id: number
  employee_name: string
  period_start: string
  status: string
  total_minutes: number
}

export interface Timecard extends TimecardSummary {
  period_end: string
  days: TimecardDay[]
}

// --- Property configuration: room inventory & fiscal calendar (issue #8) ----
// Mirrors InventoryRow/OooRow/FiscalConfigModel/ConfigResponse/PeriodRow in
// src/usali/property_config_api.py field-for-field.

export interface InventoryRow {
  inventory_id: number
  effective_date: string
  total_rooms: number
}

export interface OooRow {
  ooo_id: number
  start_date: string
  end_date: string
  room_count: number
  reason_code: string
  note: string | null
}

export interface FiscalConfig {
  calendar_type: 'calendar_month' | '445'
  fiscal_year_start_month: number
  week_start_weekday: number | null
}

export interface PropertyConfig {
  property_id: string
  name?: string
  pms_source?: string
  detection_aliases?: string[]
  wage_jurisdiction?: string
  country_code?: string
  currency?: string
  locale?: string
  timezone?: string
  kiosk_auth_mode?: KioskAuthMode
  biometric_enabled?: boolean
  biometric_notice_version?: string | null
  punch_photo_retention_days?: number
  biometric_cai_declaration_date?: string | null
  biometric_posture?: BiometricPosture
  inventory: InventoryRow[]
  out_of_order: OooRow[]
  fiscal_calendar: FiscalConfig | null
  crm_ref: string | null
}

// The night-audit email address and its event log (OH-23). Mirrors
// IntakeAddressModel/IntakeEventModel in src/usali/intake_address_api.py.

/**
 * Every outcome a received message can be recorded with, as of this build. The
 * set is closed on the server by the `email_intake_event` CHECK constraint in
 * src/usali/models.py.
 *
 * It is NOT closed at runtime here: nothing validates a response against this
 * union, so a release that adds an outcome delivers a value no build before it
 * had heard of. What the union buys is a compile-time obligation on code that
 * enumerates it — `OUTCOME_LABELS` in pages/IntakeSection.tsx is typed
 * `Record<IntakeOutcome, string>`, so a member added here without a label
 * fails `npx tsc -b`. Code that RENDERS an outcome still has to cope with a
 * value outside the union.
 *
 * Neither toolchain compares this union with the server's set, so a Python
 * test does it: tests/test_intake_schema.py::
 * test_the_frontend_outcome_union_matches_intake_outcomes reads this file and
 * asserts set equality with `intake.INTAKE_OUTCOMES`. Editing the members
 * below without editing that set fails there.
 */
export type IntakeOutcome =
  | 'ingested'
  | 'partial'
  | 'duplicate'
  | 'no_attachment'
  | 'sender_rejected'
  | 'wrong_property'
  | 'not_a_night_audit_report'
  | 'unreadable'
  | 'failed'
  | 'revoked_address'

export interface IntakeAttachment {
  name: string
  sha256: string
  bytes: number
  outcome: IntakeOutcome
  /** The batch the attachment staged into. Absent, or explicitly null,
   * when it did not stage one: intake_api writes the key with a null
   * value rather than omitting it. */
  batch_id?: number | null
  /** Present only when the attachment failed. */
  error?: string
}

export interface IntakeEvent {
  event_id: number
  received_at: string
  envelope_from: string
  subject: string | null
  outcome: IntakeOutcome
  message_id: string | null
  attachments: IntakeAttachment[]
}

/**
 * The property's live address. All four fields are null together, and only on
 * GET, when the property has no active address — the create/rotate/PUT routes
 * answer an address or an error. `sender_domains` is null ("any authenticated
 * sender"), never an empty array: an empty list sent to the PUT is stored as
 * null (tests/test_intake_address_api.py::test_an_empty_allowlist_stores_null),
 * so callers need not tell `[]` and null apart on the way back.
 */
export interface IntakeAddress {
  address: string | null
  local_part: string | null
  created_at: string | null
  sender_domains: string[] | null
}

export interface NightAuditSlot {
  report_type: string
  label: string
  landed: boolean
}

export interface NightAuditCheckAdjust {
  business_date: string
  ledger_code: string
  stored: string
  suggested: string
}

export interface NightAuditCheck {
  name: string
  status: 'pass' | 'fail' | 'skipped'
  detail: string
  delta: string | null
  adjust: NightAuditCheckAdjust | null
}

export interface NightAuditWindow {
  open: boolean
  hours: string
  timezone: string
  local_time: string
}

export interface NightAuditSegmentRow {
  code: string
  description: string
  rooms: string
  room_revenue: string
}

export interface NightAuditSegments {
  status: 'pass' | 'fail' | 'skipped'
  detail: string
  rows: NightAuditSegmentRow[]
  rooms_total: string | null
  revenue_total: string | null
  rooms_ref: string | null
  revenue_ref: string | null
  rooms_delta: string | null
  revenue_delta: string | null
  report_total_rooms: string | null
  report_total_revenue: string | null
}

export interface NightAuditState {
  property_id: string
  pms_source: string
  business_date: string
  closed_through: string
  upload_mode: 'reports' | 'pack'
  pack_label: string | null
  slots: NightAuditSlot[]
  verification: NightAuditCheck[]
  segments: NightAuditSegments | null
  window: NightAuditWindow
  all_reports_landed: boolean
  can_roll: boolean
  last_rolled_at: string | null
}

export interface NightAuditPackSection {
  title: string
  report_type: string | null
  staged: number
  mapped: number
  skipped: boolean
}

export interface NightAuditUploadResult extends NightAuditState {
  sections: NightAuditPackSection[]
}

export interface FiscalPeriod {
  key: string
  start: string
  end: string
}

export const OOO_REASONS = [
  'maintenance',
  'renovation',
  'damage',
  'deep_clean',
  'other',
  'do_not_rent',
  'owner_occupied',
] as const

// --- Core performance statistics (issue #9) ---------------------------------
// Mirrors CoreMetricsModel/ReconLineModel/TrendPairModel/RollingStatModel/
// TrendsModel/PerformanceResponse in src/usali/portal_api.py field-for-field.
// Every decimal is an exact string (never a float); a `string | null` figure is
// WITHHELD (e.g. occupancy with no rooms available), not zero. The ADR basis is
// the property's stat-config choice, echoed on every metrics block.

export type AdrRoomBasis = 'as_reported' | 'exclude_comp_house'

export interface CoreMetrics {
  start: string
  end: string
  rooms_available: string
  total_rooms_capacity?: string | null
  ooo_rooms?: string | null
  rooms_sold: string
  adr_rooms_sold: string
  room_revenue: string
  total_revenue: string
  occupancy: string | null
  adr: string | null
  revpar: string | null
  trevpar: string | null
  adr_room_basis: string
}

/** One line of the PMS-KPI reconciliation: our computed value vs the ingested
 *  statistic, and whether they agree. Any field is null when its side is absent. */
export interface ReconLine {
  computed: string | null
  ingested: string | null
  agrees: boolean | null
}

/** A current-vs-prior trend basis (WoW / same-day-of-week). */
export interface TrendPair {
  current: string | null
  prior: string | null
  delta_pct: string | null
}

/** A 30-day rolling stat: mean, standard deviation, and the sample size `n`. */
export interface RollingStat {
  avg: string | null
  stdev: string | null
  n: number
}

export interface Trends {
  anchor: string
  wow: Record<string, TrendPair>
  mtd: Record<string, string | null>
  rolling_30: Record<string, RollingStat>
  dow: Record<string, TrendPair>
}

/** Labor productivity (issue #9): labor hours and cost per occupied room over
 *  the window. Mirrors LaborProductivityModel in portal_api.py. Hours are pure
 *  operational detail (never withheld); the cost fields are null and
 *  `cost_suppressed` is true when any contributing day withheld its labor cost
 *  (single-employee rate-derivation guard) — a WITHHELD figure, not zero. */
export interface LaborProductivity {
  labor_hours: string | null
  rooms_sold: string | null
  hours_per_occupied_room: string | null
  labor_cost: string | null
  cost_per_occupied_room: string | null
  cost_suppressed: boolean
}

export interface OperatingExpenseLine {
  account_code: string
  account_name: string
  usali_major_category: string | null
  usali_schedule_id: number | null
  amount: string
  cpor: string | null
}

export interface OperatingProfitability {
  revenue_basis: 'gl' | 'pms_statistics' | 'none'
  operating_revenue: string | null
  has_operating_expenses: boolean
  has_non_labor_expenses: boolean
  non_labor_operating_expenses: string | null
  labor_operating_expenses: string | null
  total_operating_expenses: string | null
  gop: string | null
  gop_margin: string | null
  goppar: string | null
  non_labor_cpor: string | null
  total_cpor: string | null
  gop_suppressed: boolean
  expense_breakdown: OperatingExpenseLine[]
}

export interface PerformanceResponse {
  property_id: string
  adr_room_basis: string
  // Echoes the fiscal period key when the `period=YYYY-Pnn` form was used;
  // null for an explicit `from`+`to` range.
  period: string | null
  start: string
  end: string
  current: CoreMetrics
  // null when there is no comparable prior window (e.g. no earlier data).
  prior_period: CoreMetrics | null
  prior_year: CoreMetrics | null
  prior_period_delta_pct: Record<string, string | null>
  prior_year_delta_pct: Record<string, string | null>
  reconciliation: Record<string, ReconLine>
  trends: Trends
  // Labor hours/cost per occupied room; cost fields withheld when suppressed.
  labor: LaborProductivity
  // OH-7 completion: GOPPAR, GOP margin, non-labor & total CPOR.
  profitability?: OperatingProfitability
  // Window length minus its data-complete days.
  days_excluded: number
  latest_night_audit_date?: string | null
}

// --- Public preview (anonymous front door, Part 1 backend) ------------------
// Mirrors the POST /api/preview response models. Anonymous, unauthenticated —
// no property_id, no persistence: a single PDF in, a preview payload out.

export interface PreviewPnlLine {
  major: string
  sub: string
  line_item: string
  amount: string
}

export interface PreviewPayload {
  pms_source: string
  report_type: string
  business_date: string
  pnl_lines: PreviewPnlLine[]
  kpis: { label: string; value: string }[]
  codes_recognized: number
  codes_mapped: number
  codes_needs_review: number
}

export type PreviewResponse =
  | { status: 'ok'; payload: PreviewPayload }
  | { status: 'unsupported'; vendor: string; reason: string }
  | { status: 'unreadable'; hints: string[] }

// --- Onboarding open-items checklist (Track B/B4) ----------------------------
// Mirrors ItemModel / ChecklistModel in src/usali/checklist_api.py.

export type ChecklistStatus = 'done' | 'open' | 'dismissed' | 'error'

export interface ChecklistItem {
  key: string
  title: string
  description: string
  required: boolean
  /** The SPA route that closes this item, or null when there is none yet —
   *  in which case `unavailable_reason` says why (D-B4.8). Exactly one of the
   *  two is set. */
  where: string | null
  unavailable_reason: string | null
  status: ChecklistStatus
  /** Populated only for `status: 'error'` — the probe's exception type. */
  detail: string | null
}

export interface Checklist {
  items: ChecklistItem[]
  open_count: number
  error_count: number
  /** Zero open AND zero errors. The ONLY predicate any surface gates on: an
   *  item we could not check is not a finished item, and `open_count` alone
   *  goes to zero on a total probe failure. */
  all_clear: boolean
}

// --- Integrations (OH-17) -----------------------------------------------------
// Shapes for the routes in src/usali/integrations_api.py: GET /api/integrations,
// PUT/DELETE /api/integrations/{integration}, and
// GET /api/integrations/accounting/authorize.

/** One credential field a provider needs. A `secret` field is write-only:
 * `tests/test_integrations_api.py::test_no_secret_is_ever_on_the_wire`
 * is what holds the API to never returning its value, which is why an input
 * for one starts blank.
 *
 * `label` is the visible text a form must draw beside the input — e.g.
 * "Company ID" for `company_id`. It comes from `field_label` in
 * src/usali/integrations.py, the same place `IntegrationProvider.label`
 * below comes from `product_name`: this file holds no humanizing transform
 * of its own (design doc, section 3). */
export type ProviderField = {
  name: string
  secret: boolean
  label: string
}

export type IntegrationProvider = {
  provider: string
  label: string
  /** Obtained by redirect, not typed in — the card offers a button, not
   * inputs. Which providers those are is closed in Python;
   * `tests/test_integrations.py::test_only_qbo_is_an_oauth_provider` pins
   * the set. */
  oauth: boolean
  fields: ProviderField[]
}

export type Integration = {
  integration: string
  connected: boolean
  provider: string | null
  /** Non-secret identifiers — a QBO realm, a Gusto company id. */
  identifiers: Record<string, string>
  connected_at: string | null
  providers: IntegrationProvider[]
}

export type IntegrationsResponse = {
  items: Integration[]
}

export type AuthorizeUrl = {
  url: string
}

// --- General ledger (OH-27) --------------------------------------------------
// Mirrors PeriodModel/CloseResponse/TrialBalance*/JournalEntriesModel/
// PostOutcomeModel in src/usali/gl_api.py field-for-field. Every amount is an
// exact decimal string (str(Decimal)) — never parse to float.

/** One fiscal period with its derived state and both gap directions:
 *  `unposted_dates` — fact dates with no current posted pms_daily entry;
 *  `orphaned_dates` — dates with a current entry whose fact side is empty.
 *  `state` narrows the model's plain str to the pair
 *  `gl_posting.period_state` derives ("closed" iff the last event closed). */
export interface GlPeriod {
  period_key: string
  state: 'open' | 'closed'
  date_from: string
  date_to: string
  unposted_dates: string[]
  orphaned_dates: string[]
}

/** The close's answer: state after the event plus the gaps as they stand —
 *  the same two directions as GlPeriod, but no date bounds. */
export interface GlCloseResponse {
  period_key: string
  state: 'open' | 'closed'
  unposted_dates: string[]
  orphaned_dates: string[]
}

/** The set ck_gl_account_type (models.py) walls in on the chart column. */
export type GlAccountType =
  | 'asset'
  | 'contra_asset'
  | 'liability'
  | 'equity'
  | 'income'
  | 'expense'

/** One org-scoped chart-of-accounts row from GET /api/gl/accounts. */
export interface GlAccount {
  account_code: string
  name: string
  account_type: GlAccountType
  usali_schedule_id: number | null
  usali_major_category?: string | null
  usali_sub_category?: string | null
  usali_line_item?: string | null
  system_role: string | null
  is_active: boolean
  statutory_account_code?: string | null
  tax_code?: string | null
}

export interface TrialBalanceLine {
  account_code: string
  name: string
  account_type: GlAccountType
  debits: string
  credits: string
}

export interface TrialBalance {
  property_id: string
  period_key: string
  date_from: string
  date_to: string
  lines: TrialBalanceLine[]
  total_debits: string
  total_credits: string
}

/** One journal line. The four nullable provenance fields are set for lines
 *  posted from staged PMS transactions and null for payroll-accrual lines,
 *  whose provenance is the department memo instead. */
export interface JournalLine {
  line_id: number
  account_code: string
  account_name: string
  posting: 'Debit' | 'Credit'
  amount: string
  memo: string | null
  fact_id: number | null
  pms_trx_code: string | null
  pms_trx_desc: string | null
  source_file: string | null
}

export interface JournalEntry {
  entry_id: number
  business_date: string
  source_type: string
  memo: string | null
  /** The entry this one reverses, or null for an original posting. */
  reversal_of: number | null
  posted_by: string
  posted_at: string
  lines: JournalLine[]
}

export interface JournalEntries {
  property_id: string
  period_key: string
  account_code: string
  entries: JournalEntry[]
}

/** The body of POST /api/gl/post — mirrors PostBody in src/usali/gl_api.py. */
export interface GlPostRangeBody {
  property_id: string
  date_from: string
  date_to: string
}

/** One (date, source) grain's outcome from POST /api/gl/post. `entry_id` is
 *  the entry the outcome names, or null when it names none. */
export interface GlPostOutcome {
  business_date: string
  source_type: string
  status: 'posted' | 'noop' | 'reposted' | 'reversed' | 'skipped' | 'failed'
  entry_id: number | null
  message: string | null
}

// --- Mapping editor (OH-20 / ADR-013) -----------------------------------------
// Mirrors src/usali/mapping_api.py: merged global base + per-org overrides,
// unmapped exception worklist, and explicit open-period re-apply.

export type MappingOrigin = 'base' | 'override' | 'custom'
export type MappingReviewStatus = 'reviewed' | 'needs-review' | 'unreviewed'

export interface BaseMapping {
  usali_schedule_id: number | null
  usali_major_category: string
  usali_sub_category: string
  usali_line_item: string
  gl_account_code: string | null
  confidence: string
  review_status: MappingReviewStatus
  notes: string | null
}

export interface EffectiveMapping {
  pms_source: string
  pms_trx_code: string
  usali_edition: number
  usali_schedule_id: number | null
  usali_major_category: string
  usali_sub_category: string
  usali_line_item: string
  gl_account_code: string | null
  confidence: string
  review_status: MappingReviewStatus
  notes: string | null
  origin: MappingOrigin
  base: BaseMapping | null
  updated_at: string | null
  updated_by: string | null
}

export interface MappingListItem {
  mapping: EffectiveMapping
  exception_count: number
  staged_count: number
}

export interface UnmappedCodeItem {
  pms_trx_code: string
  sample_description: string | null
  exception_count: number
  staged_count: number
  staged_dates: string[]
  total_raw_amount: string
}

export interface ScheduleOption {
  schedule_id: number
  name: string
}

export interface GlAccountOption {
  account_code: string
  name: string
  account_type: string
}

export interface MappingEditorResponse {
  pms_source: string
  usali_edition: number
  entries: MappingListItem[]
  unmapped: UnmappedCodeItem[]
  schedules: ScheduleOption[]
  gl_accounts: GlAccountOption[]
  can_reapply: boolean
}

export interface OverridePutBody {
  usali_schedule_id: number | null
  usali_major_category: string
  usali_sub_category: string
  usali_line_item: string
  gl_account_code: string | null
  review_status: MappingReviewStatus
  notes: string | null
}

export interface DeleteOverrideResponse {
  reverted_to: EffectiveMapping | null
}

export interface ReapplyResponse {
  pms_source: string
  pms_trx_code: string
  usali_edition: number
  reapplied_dates: string[]
  skipped_closed_dates: string[]
  facts_written: number
  exceptions_resolved: number
  gl_reposted: number
}

// --- Bank feeds & reconciliation (OH-28 / ADR-012) ----------------------------
// Mirrors src/usali/bank_api.py. access_token is NEVER on any wire type.

export type BankTxnStatus = 'unmatched' | 'matched' | 'excluded'

export type BankFeedProviderName = 'plaid' | 'enable_banking' | 'truelayer'

export interface BankProviderInfo {
  provider: BankFeedProviderName
  label: string
  regions: string[]
  countries: string[]
  configured: boolean
}

export interface BankProvidersResponse {
  providers: BankProviderInfo[]
}

export interface BankLinkToken {
  link_token: string
  expiration: string
  provider: string
  auth_url?: string | null
}

export interface BankAccount {
  bank_account_id: number
  connection_id: number
  name: string
  mask: string | null
  subtype: string | null
  property_id: string | null
  gl_account_code: string | null
  current_balance: string
  balance_as_of: string | null
  currency?: string
}

export interface BankConnection {
  connection_id: number
  provider: string
  institution_name: string
  connected_at: string
  connected_by: string
  last_synced_at: string | null
  accounts: BankAccount[]
}

export interface BankMatch {
  match_id: number
  match_kind: string
  target_ref: string
  matched_amount: string
  confidence: string
  matched_by: string
  matched_at: string
  notes: string | null
}

export interface BankCandidate {
  match_kind: string
  target_ref: string
  label: string
  business_date: string
  amount: string
}

export interface BankTransaction {
  bank_txn_id: number
  bank_account_id: number
  posted_date: string
  authorized_date: string | null
  amount: string
  currency?: string
  name: string
  merchant_name: string | null
  category: string | null
  pending: boolean
  status: BankTxnStatus
  excluded_reason: string | null
  match: BankMatch | null
  candidates: BankCandidate[]
}

export interface BankSyncResponse {
  connection_id: number
  added: number
  modified: number
  removed: number
  auto_matched: number
  cursor: string
}

export interface BankReconciliation {
  bank_account_id: number
  property_id: string
  gl_account_code: string
  period_key: string
  period_start: string
  period_end: string
  bank_balance: string
  gl_book_balance: string
  variance: string
  matched_count: number
  matched_net: string
  unmatched_count: number
  unmatched_net: string
  excluded_count: number
  pending_count: number
  reconciled: boolean
}

// --- Night-audit report repository with sign-off (OH-24) ---------------------

export type DailyReportReviewStatus = 'unreviewed' | 'approved' | 'flagged'
export type DailyReportIntakeChannel = 'upload' | 'night_audit' | 'email' | 'cli'
export type DailyReportDayStatus = 'complete_approved' | 'pending_review' | 'flagged' | 'incomplete'

export interface DailyReportRedactionStats {
  pans_masked?: number
  cells_dropped?: number
  header_cells_dropped?: number
}

export interface DailyReportSummary {
  report_id: number
  property_id: string
  ingest_batch_id: number
  pms_source: string
  report_type: string
  report_label: string
  business_date: string
  title: string
  source_file: string
  file_sha256: string
  file_bytes: number
  kind: 'single' | 'pack'
  intake_channel: DailyReportIntakeChannel
  sections_dropped: string[]
  redaction_stats: DailyReportRedactionStats
  created_at: string
  revision_count: number
  is_latest: boolean
  review_status: DailyReportReviewStatus
  reviewed_by: string | null
  reviewed_at: string | null
  review_note: string | null
}

export interface DailyReportReview {
  review_id: number
  report_id: number
  status: 'approved' | 'flagged'
  note: string | null
  reviewer_subject: string
  reviewer_username: string
  created_at: string
}

export interface DailyReportRevision {
  report_id: number
  source_file: string
  file_sha256: string
  intake_channel: DailyReportIntakeChannel
  created_at: string
  is_latest: boolean
}

export interface DailyReportWord {
  text: string
  x0: number
  top: number
}

export interface DailyReportDetail extends DailyReportSummary {
  rendered_text: string
  words: DailyReportWord[]
  reviews: DailyReportReview[]
  revisions: DailyReportRevision[]
}

export interface DailyReportDayMissing {
  report_type: string
  label: string
}

export interface DailyReportDaySummary {
  property_id: string
  business_date: string
  expected_count: number
  received_count: number
  approved_count: number
  flagged_count: number
  unreviewed_count: number
  missing_reports: DailyReportDayMissing[]
  day_status: DailyReportDayStatus
  last_reviewed_by: string | null
  last_reviewed_at: string | null
  reports: DailyReportSummary[]
}

export interface DailyReportDaysResponse {
  property_id: string
  pms_source: string
  days: DailyReportDaySummary[]
}

export interface DailyReportsListResponse {
  property_id: string
  reports: DailyReportSummary[]
}

export interface SignOffDayResponse {
  property_id: string
  business_date: string
  signed_off_count: number
  already_approved_count: number
}

// --- Budgets and variance reporting (OH-8) -----------------------------------

export type BudgetVersionStatus = 'draft' | 'active' | 'archived'
export type BudgetLineKind = 'account' | 'statistic' | 'labor_hours'

export interface BudgetVersionSummary {
  budget_version_id: number
  property_id: string
  fiscal_year: number
  name: string
  status: BudgetVersionStatus
  is_baseline: boolean
  notes: string | null
  created_by: string
  created_at: string
  activated_at: string | null
  line_count: number
}

export interface BudgetMatrixLine {
  line_kind: BudgetLineKind
  line_code: string
  label: string
  account_type: string | null
  periods: Record<string, string | null>
  annual_total: string | null
}

export interface BudgetVersionDetail extends BudgetVersionSummary {
  lines: BudgetMatrixLine[]
}

export interface BudgetVersionsResponse {
  property_id: string
  versions: BudgetVersionSummary[]
}

export interface BudgetVarianceRow {
  line_kind: string
  line_code: string
  label: string
  account_type: string | null
  actual: string | null
  budget: string | null
  variance: string | null
  variance_pct: string | null
  favorable: boolean | null
}

export interface BudgetVarianceResponse {
  property_id: string
  fiscal_year: number
  from_period: number
  to_period: number
  period_label: string
  window_start: string
  window_end: string
  version: BudgetVersionSummary
  labor_basis: 'actual' | 'estimated' | 'none'
  money: BudgetVarianceRow[]
  totals: {
    total_operating_revenue: BudgetVarianceRow
    total_operating_expenses: BudgetVarianceRow
    net_operating_contribution: BudgetVarianceRow
  }
  statistics: BudgetVarianceRow[]
  labor_hours: BudgetVarianceRow[]
}

// --- Receivables & Payables (OH-29) ------------------------------------------

export interface AgingBuckets {
  current: string
  '1_30': string
  '31_60': string
  '61_90': string
  '90_plus': string
  total: string
}

export interface ArAccount {
  ar_account_id: number
  property_id: string
  account_name: string
  account_code: string | null
  payment_terms_days: number
  is_active: boolean
  notes: string | null
  created_at: string
}

export interface ArInvoice {
  ar_invoice_id: number
  property_id: string
  ar_account_id: number
  account_name: string
  invoice_number: string
  invoice_date: string
  due_date: string
  amount: string
  paid_amount: string
  balance_due: string
  status: 'open' | 'partial' | 'paid' | 'void'
  source: 'manual' | 'pms_aging'
  memo: string | null
  created_by: string
  created_at: string
}

export interface ArAgingResponse {
  property_id: string
  as_of: string
  totals: AgingBuckets
  accounts: Array<AgingBuckets & { ar_account_id: number; account_name: string }>
}

export interface ApVendor {
  vendor_id: number
  property_id: string | null
  name: string
  default_account_code: string | null
  payment_terms_days: number
  is_1099: boolean
  is_active: boolean
  notes: string | null
  created_at: string
}

export interface ApBillLine {
  bill_line_id: number
  account_code: string
  description: string
  amount: string
}

export interface ApBill {
  bill_id: number
  property_id: string
  vendor_id: number
  vendor_name: string
  invoice_number: string
  bill_date: string
  due_date: string
  total_amount: string
  paid_amount: string
  balance_due: string
  status: 'draft' | 'approved' | 'partial' | 'paid' | 'void'
  memo: string | null
  journal_entry_id: number | null
  reversal_entry_id: number | null
  created_by: string
  approved_by: string | null
  approved_at: string | null
  created_at: string
  lines: ApBillLine[]
}

export interface ApAgingResponse {
  property_id: string
  as_of: string
  totals: AgingBuckets
  vendors: Array<AgingBuckets & { vendor_id: number; vendor_name: string }>
}

export type ApBatchFormat = 'uk_bacs' | 'au_aba' | 'ca_cpa005' | 'sepa_pain001'

export interface ApBatchOriginatorInput {
  name: string
  bank_id: string
  account_number: string
  bic?: string | null
  user_id?: string | null
  fi_code?: string | null
}

export interface ApBatchPaymentTargetInput {
  bill_id: number
  bank_id: string
  account_number: string
  bic?: string | null
  reference?: string | null
}

export interface ApBatchExportRequest {
  property_id: string
  format: ApBatchFormat
  execution_date: string
  originator: ApBatchOriginatorInput
  payments: ApBatchPaymentTargetInput[]
}

// --- Configurable Reporting Packet Export (OH-14) ----------------------------

export type PacketSection =
  | 'executive_summary'
  | 'operating_statement'
  | 'statistics'
  | 'variance'
  | 'ar_ap'
  | 'open_items'

export type PacketFormat = 'json' | 'xlsx' | 'pdf' | 'docx'

export interface ReportingPacketPayload {
  property_id: string
  property_name: string
  pms_source: string
  from_date: string
  to_date: string
  generated_at: string
  sections: PacketSection[]
  executive_summary?: string[]
  operating_statement?: Record<string, unknown>
  statistics?: Record<string, unknown>
  variance?: Record<string, unknown>
  ar_ap?: Record<string, unknown>
  open_items?: {
    total_open: number
    items: Array<{ category: string; item: string; count: number; severity: string }>
  }
}

// --- Portfolio Roll-Up (OH-11) -----------------------------------------------

export interface PortfolioSosLine {
  major: string
  sub_category: string
  line_item: string
  amount: string
}

export interface PortfolioDeptSection {
  sub_category: string
  total: string
  lines: PortfolioSosLine[]
}

export interface PortfolioPropertyRow {
  property_id: string
  property_name: string
  pms_source: string
  fiscal_calendar: string
  currency?: string | null
  locale?: string
  window_start: string | null
  window_end: string | null
  sos_basis: string
  total_operating_revenue: string | null
  rooms_available: string | null
  rooms_sold: string | null
  occupancy: string | null
  adr: string | null
  revpar: string | null
  trevpar: string | null
  gop: string | null
  gop_margin: string | null
  goppar: string | null
  non_labor_cpor: string | null
  total_cpor: string | null
  gop_suppressed: boolean
  revenue_share_pct: string | null
  excluded_reason: string | null
  warnings: string[]
}

export interface PortfolioRollupResponse {
  mode: 'range' | 'period'
  period: string | null
  from_date: string | null
  to_date: string | null
  property_count: number
  included_stats_count: number
  fiscal_calendars_aligned: boolean
  calendar_warnings: string[]
  currencies_aligned?: boolean
  currency?: string | null
  kpis: {
    rooms_available: string | null
    rooms_sold: string | null
    room_revenue: string | null
    total_revenue: string | null
    occupancy: string | null
    adr: string | null
    revpar: string | null
    trevpar: string | null
    gop: string | null
    gop_margin: string | null
    goppar: string | null
    non_labor_operating_expenses: string | null
    non_labor_cpor: string | null
    total_operating_expenses: string | null
    total_cpor: string | null
    gop_suppressed: boolean
    gop_note: string | null
  }
  consolidated_sos: {
    operated_departments: PortfolioDeptSection[]
    misc_income: PortfolioSosLine[]
    misc_income_total: string
    total_operating_revenue: string
    taxes: PortfolioSosLine[]
    taxes_total: string
    settlements: PortfolioSosLine[]
    settlements_total: string
    other: PortfolioSosLine[]
    other_total: string
  }
  properties: PortfolioPropertyRow[]
}

// --- GOP-to-Net-Income Bridge & DSCR (OH-10) ---------------------------------

export interface BridgeConfig {
  property_id: string
  configured: boolean
  base_mgmt_fee_pct: string
  incentive_mgmt_fee_pct: string
  ffe_reserve_pct: string
  monthly_property_tax: string
  monthly_insurance: string
  monthly_rent_fixed: string
  monthly_depreciation: string
  min_dscr_covenant: string | null
  updated_by: string | null
  updated_at: string | null
}

export interface DebtTranche {
  tranche_id: number
  property_id: string
  lender_name: string
  tranche_name: string
  original_principal: string
  current_balance: string
  annual_interest_rate: string
  monthly_principal: string
  monthly_interest: string
  monthly_debt_service: string
  start_date: string
  maturity_date: string
  is_active: boolean
  notes: string | null
  created_by: string
  created_at: string
}

export interface BridgeLine {
  key: string
  label: string
  amount: string | null
  pct_of_revenue: string | null
  source: string
  is_subtotal: boolean
  definition?: string
}

export interface GopBridgeResponse {
  property_id: string
  property_name: string
  from_date: string
  to_date: string
  available: boolean
  gop_suppressed: boolean
  unavailable_reason: string | null
  revenue_basis: string
  lines: BridgeLine[]
  summary: {
    operating_revenue: string | null
    total_operating_expenses: string | null
    gop: string | null
    management_fees: string | null
    fixed_charges: string | null
    ebitda: string | null
    ffe_reserve: string | null
    noi: string | null
    interest_expense: string | null
    depreciation: string | null
    net_income: string | null
    scheduled_principal: string | null
    total_debt_service: string | null
    total_debt_balance: string | null
    dscr: string | null
    min_dscr_covenant: string | null
    covenant_status: 'compliant' | 'breach' | 'unconfigured' | 'unavailable'
  }
  definitions: Record<string, string>
  config: BridgeConfig
  debt_tranches: DebtTranche[]
}

// --- Notification Delivery (OH-26) -------------------------------------------

export type NotificationChannel = 'email' | 'slack' | 'sms'
export type NotificationEventType =
  | 'daily_digest'
  | 'night_audit_flagged'
  | 'ap_bill_approval'
  | 'dscr_breach'
  | 'mapping_exception'

export interface NotificationRoute {
  route_id: number
  property_id: string | null
  channel: NotificationChannel
  event_type: NotificationEventType
  recipient: string
  recipient_name: string | null
  is_active: boolean
  created_by: string
  created_at: string
}

export interface NotificationDelivery {
  delivery_id: number
  route_id: number | null
  property_id: string | null
  channel: NotificationChannel
  event_type: string
  recipient: string
  subject: string
  body_preview: string
  disclosure_redacted: boolean
  status: 'sent' | 'mock_sent' | 'failed' | 'suppressed'
  provider: string
  provider_message_id: string | null
  error_message: string | null
  triggered_by: string
  created_at: string
}

// --- AI Owner Copilot & Morning Briefing (OH-21 / OH-9 / OH-12 / OH-15) ------

export type AiProviderMode = 'gemini' | 'deterministic' | 'deterministic_fallback'

export interface AiStatus {
  provider: 'gemini' | 'deterministic'
  model: string
  live_llm_configured: boolean
}

export type AnomalyResolutionStatus = 'acknowledged' | 'dismissed'

export interface AnomalyResolutionInfo {
  status: AnomalyResolutionStatus
  note: string | null
  resolved_by: string
  resolved_at: string
}

export interface BriefingAlert {
  id: string
  severity: 'critical' | 'warning' | 'info' | 'positive'
  category: string
  title: string
  detail: string
  metric_label: string | null
  deep_link: string
  ask_prompt: string
  resolution?: AnomalyResolutionInfo | null
}

export interface BriefingHighlight {
  label: string
  value: string
  tone: 'neutral' | 'positive' | 'warning' | 'critical'
}

export interface AiBriefing {
  property_id: string
  property_name: string | null
  as_of_date: string
  provider_mode: AiProviderMode
  model: string
  provider_warning: string | null
  headline: string
  narrative: string
  disclosure_redacted: boolean
  disclosure_notes: string[]
  grounding_verified: boolean
  grounding_warnings: string[]
  alerts: BriefingAlert[]
  resolved_alerts?: BriefingAlert[]
  resolved_count?: number
  highlights: BriefingHighlight[]
}

export interface AiChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface AiAskRequest {
  question: string
  property_id?: string
  as_of_date?: string
  history?: AiChatMessage[]
}

export interface AiEvidence {
  tool: string
  label: string
  deep_link: string
  highlights: string[]
}

export interface AiAskResponse {
  answer_markdown: string
  provider_mode: AiProviderMode
  model: string
  provider_warning: string | null
  grounding_verified: boolean
  grounding_warnings: string[]
  disclosure_redacted: boolean
  disclosure_notes: string[]
  evidence: AiEvidence[]
  suggested_followups: string[]
}

// --- Consent-Gated Support Access (Sprint 3) ---------------------------------

export type SupportGrantScope = 'read_only' | 'read_write'
export type SupportGrantStatus = 'pending' | 'active' | 'expired' | 'revoked'

export interface CreateSupportGrantBody {
  scope: SupportGrantScope
  ttl_hours: number
  reason: string
}

export interface CreatedSupportGrant {
  grant_id: number
  one_time_code: string
  org_alias: string
  scope: SupportGrantScope
  reason: string
  expires_at: string
  created_at: string
}

export interface SupportGrantItem {
  grant_id: number
  scope: SupportGrantScope
  reason: string
  created_by_username: string
  created_at: string
  expires_at: string
  redeemed_at: string | null
  redeemed_by_username: string | null
  revoked_at: string | null
  status: SupportGrantStatus
}

export interface SupportAuditEvent {
  event_id: number
  occurred_at: string
  actor_subject: string
  action: string
  resource_type: string
  resource_id: string
}

export interface SupportGrantsResponse {
  grants: SupportGrantItem[]
  audit_events: SupportAuditEvent[]
}

export interface RevokedSupportGrant {
  grant_id: number
  revoked_at: string
  status: 'revoked'
}

export interface RedeemSupportCodeResponse {
  support_session_token: string
  grant_id: number
  org_alias: string
  org_name: string
  scope: SupportGrantScope
  reason: string
  expires_at: string
}

export interface EndSupportSessionResponse {
  ended: boolean
}

// --- Self-Serve Stripe Billing (Sprint 4 / OH-19) ----------------------------

export type BillingSubscriptionStatus =
  | 'not_started'
  | 'incomplete'
  | 'trialing'
  | 'active'
  | 'past_due'
  | 'canceled'

export type BillingPlanCode = 'core_per_property' | 'pro_per_property'

export interface BillingPlanInfo {
  plan_code: string
  name: string
  price_display: string
  badge?: string | null
  summary: string
  features: string[]
}

export type BillingStatus = {
  configured: boolean
  provider: 'none' | 'mock' | 'stripe'
  status: BillingSubscriptionStatus
  plan_code: string
  price_display: string
  currency?: string
  trial_days: number
  property_count: number
  property_seats: number
  trial_ends_at: string | null
  current_period_end: string | null
  cancel_at_period_end: boolean
  has_customer: boolean
  has_subscription: boolean
  available_plans?: BillingPlanInfo[]
}

export type BillingCheckoutResponse = {
  checkout_url: string
  session_id: string
}

export type BillingPortalResponse = {
  portal_url: string
}

// --- Admin Night-Audit Inbox -------------------------------------------------

export type InboxStatus =
  | 'processed'
  | 'failed'
  | 'unsupported'
  | 'duplicate'
  | 'wrong_property'
  | 'needs_review'

export type InboxStatusFilter = InboxStatus | 'needs_attention'
export type InboxChannel = 'email' | 'upload'
export type InboxFormat = 'pdf' | 'xlsx' | 'xml' | 'text' | 'unknown'
export type InboxDateSource =
  | 'report_body'
  | 'email_subject'
  | 'paired_trial_balance'
  | 'email_date_inferred'
  | 'night_audit_state'
  | 'manual_override'

export interface InboxItem {
  item_id: number
  property_id: string | null
  email_event_id: number | null
  channel: InboxChannel
  filename: string
  detected_format: InboxFormat
  declared_content_type: string | null
  byte_size: number
  sha256: string
  sender: string | null
  subject: string | null
  status: InboxStatus
  pms_source: string | null
  report_type: string | null
  business_date: string | null
  date_source: InboxDateSource | null
  batch_id: number | null
  error_message: string | null
  received_at: string
  reprocessed_at: string | null
  expires_at: string
}

export interface InboxListCounts {
  all: number
  needs_attention: number
  processed: number
  duplicate: number
}

export interface InboxListResponse {
  items: InboxItem[]
  total: number
  counts: InboxListCounts
}

export interface InboxBatchSummary {
  batch_id: number
  status: string
  staged: number
  mapped: number
  unmapped: number
}

export interface InboxDetailResponse {
  item: InboxItem
  batch: InboxBatchSummary | null
}

export interface InboxPreviewSummary {
  root_tag: string | null
  resort_code: string | null
  detected_pms: string | null
  detected_report_type: string | null
  detected_date: string | null
  page_count: number | null
  sheet_names: string[] | null
  row_count: number | null
}

export interface InboxTablePreview {
  sheet_name: string
  rows: string[][]
}

export interface InboxPreviewResponse {
  item_id: number
  detected_format: InboxFormat
  renderable: boolean
  truncated: boolean
  byte_size: number
  magic_hex: string
  summary: InboxPreviewSummary
  text_preview: string | null
  table_preview: InboxTablePreview | null
  refusal_reason: string | null
}

export interface InboxReprocessBody {
  business_date?: string | null
  property_id?: string | null
}

export interface InboxReprocessResponse {
  item: InboxItem
}

// --- STR / Weekly STAR Benchmarks (OH-13) ------------------------------------

export interface StrMetricCard {
  my_value: string | null
  my_yoy_pct: string | null
  comp_set_value: string | null
  comp_set_yoy_pct: string | null
  index_value: string | null
  index_yoy_pct: string | null
  rank_position: number | null
  rank_total: number | null
}

export interface StrMetricTriplet {
  occupancy: StrMetricCard | null
  adr: StrMetricCard | null
  revpar: StrMetricCard | null
}

export interface StrAvailableWeek {
  run_id: number
  week_start: string
  week_end: string
  source_file: string
  row_count: number
  ingested_at: string
}

export interface StrDowRow extends StrMetricTriplet {
  day_of_week: 'sun' | 'mon' | 'tue' | 'wed' | 'thu' | 'fri' | 'sat'
}

export interface StrSegmentRow extends StrMetricTriplet {
  segment: 'total' | 'transient' | 'group' | 'contract'
}

export interface StrWeeklyTrendPoint {
  week_start: string
  week_end: string
  my_occ: string | null
  comp_occ: string | null
  mpi: string | null
  my_adr: string | null
  comp_adr: string | null
  ari: string | null
  my_revpar: string | null
  comp_revpar: string | null
  rgi: string | null
  revpar_rank_position: number | null
  revpar_rank_total: number | null
}

export interface StrDailyPoint {
  business_date: string
  my_occ: string | null
  comp_occ: string | null
  mpi: string | null
  my_adr: string | null
  comp_adr: string | null
  ari: string | null
  my_revpar: string | null
  comp_revpar: string | null
  rgi: string | null
}

export interface StrReconciliation {
  available: boolean
  reason: string | null
  basis: string | null
  star_occupancy: string | null
  pms_occupancy: string | null
  occupancy_diff: string | null
  star_adr: string | null
  pms_adr: string | null
  adr_diff: string | null
  star_revpar: string | null
  pms_revpar: string | null
  revpar_diff: string | null
}

export interface StrBenchmarksResponse {
  property_id: string
  has_data: boolean
  selected_week_start: string | null
  selected_week_end: string | null
  str_property_id: string | null
  chain_id: string | null
  currency: string
  comp_set_size: number | null
  available_weeks: StrAvailableWeek[]
  weekly: StrMetricTriplet
  running_28d: StrMetricTriplet
  dow_weekly: StrDowRow[]
  dow_28d: StrDowRow[]
  segmentation: {
    weekly: StrSegmentRow[]
    running_28d: StrSegmentRow[]
  }
  weekly_trend: StrWeeklyTrendPoint[]
  daily_series: StrDailyPoint[]
  reconciliation: StrReconciliation
}

export interface StrUploadResponse {
  run_id: number
  property_id: string
  week_start: string
  week_end: string
  row_count: number
  duplicate: boolean
  inbox_item_id: number
}

// --- Direct Cloud PMS API connectors (Phase 1C) ------------------------------

export type PmsApiProvider = 'mews' | 'cloudbeds' | 'apaleo'

export interface PmsConnectionStatus {
  property_id: string
  provider: PmsApiProvider
  external_property_id: string | null
  api_base_url: string | null
  has_access_token: boolean
  has_refresh_token: boolean
  token_expires_at: string | null
  last_synced_at: string | null
  last_sync_business_date: string | null
  last_sync_status: 'ok' | 'error' | null
  last_sync_error: string | null
  connected_at: string
  connected_by: string
}

export interface PmsConnectionsResponse {
  connections: PmsConnectionStatus[]
}

export interface PropertyPmsConnectionResponse {
  connection: PmsConnectionStatus | null
}

export interface SavePmsConnectionRequest {
  provider: PmsApiProvider
  access_token: string
  external_property_id?: string | null
  api_base_url?: string | null
}

export interface PmsSyncResult {
  property_id: string
  provider: PmsApiProvider
  business_date: string
  batch_id: number
  financial_rows: number
  statistic_rows: number
  promoted_facts: number
  mapping_exceptions: number
  journal_entry_id: number | null
  retained_report_id: number | null
  idempotent_replay: boolean
}

// --- 1-Click CPA / Accountant Reconciliation Pack ----------------------------

export interface ArRollforwardMonth {
  month: string
  charges: string
  collections: string
}

export interface ArRollforwardCustomer {
  ar_account_id: number
  account_name: string
  account_code: string | null
  opening_balance: string
  charges: string
  collections: string
  adjustments: string
  closing_balance: string
  monthly: ArRollforwardMonth[]
}

export interface ArRollforwardTotals {
  opening_balance: string
  charges: string
  collections: string
  adjustments: string
  closing_balance: string
}

export interface ArRollforwardSection {
  customers: ArRollforwardCustomer[]
  totals: ArRollforwardTotals
  gl_ar_account_code: string | null
  gl_ar_closing_balance: string | null
  ar_control_variance: string | null
  pms_ar_ledger_balance: string | null
}

export interface TenderCollectionRow {
  tender: string
  sub_category: string
  gl_account_code: string | null
  monthly: Record<string, string>
  total: string
}

export interface CollectionsByTenderSection {
  rows: TenderCollectionRow[]
  total_collections: string
  cash_and_card_total: string
  direct_bill_total: string
  matched_bank_inflows: string
}

export interface BankLedgerTxn {
  bank_txn_id: number
  posted_date: string
  name: string
  merchant_name: string | null
  deposit: string
  withdrawal: string
  net_amount: string
  running_balance: string
  pending: boolean
  status: string
  match_kind: string | null
  target_ref: string | null
  notes: string | null
}

export interface BankLedgerAccount {
  bank_account_id: number
  name: string
  mask: string | null
  currency: string
  gl_account_code: string | null
  opening_balance: string
  opening_basis: string
  closing_balance: string
  total_deposits: string
  total_withdrawals: string
  net_change: string
  matched_count: number
  unmatched_count: number
  excluded_count: number
  pending_count: number
  transactions: BankLedgerTxn[]
}

export interface BankLedgerSection {
  accounts: BankLedgerAccount[]
  total_deposits: string
  total_withdrawals: string
  net_change: string
}

export interface UnclearedDepositItem {
  side: string
  date: string
  days_outstanding: number
  is_stale: boolean
  classification: string
  amount: string
  account_code: string | null
  source_type: string | null
  reference: string | null
  memo: string | null
  pending: boolean
}

export interface UnclearedDepositsAgingBuckets {
  '0_5_days': string
  '6_15_days': string
  '16_30_days': string
  '31_plus_days': string
}

export interface UnclearedDepositsSection {
  items: UnclearedDepositItem[]
  total_uncleared_book: string
  total_uncleared_bank: string
  stale_count: number
  stale_total: string
  cash_pending_total: string
  card_ota_timing_total: string
  unclassified_bank_total: string
  aging_buckets: UnclearedDepositsAgingBuckets
}

export interface ReconciliationPackResponse {
  property_id: string
  property_name: string
  currency: string
  locale: string
  from_date: string
  to_date: string
  stale_days_threshold: number
  months: string[]
  ar_rollforward: ArRollforwardSection
  collections_by_tender: CollectionsByTenderSection
  bank_ledger: BankLedgerSection
  uncleared_deposits: UnclearedDepositsSection
}
