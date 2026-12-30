// Public signup page (Track B/B1). Reached by an invited owner with no session,
// so it renders unguarded (RootShell bare Outlet). It reads ?token= from the
// URL, loads the invite on mount, and FAILS CLOSED: a missing or invalid token
// shows a single generic refusal with NO form — never a signup surface.

import { useQuery } from '@tanstack/react-query'
import { getRouteApi } from '@tanstack/react-router'
import { useState } from 'react'

import {
  completeSignup,
  getInvite,
  requestOtp,
  SignupError,
  type AuthMode,
  type CompletePayload,
  type PmsSource,
} from '../api/signup'
import { login } from '../auth/oidc'
import { controlLargeClass } from '../components/ui'

// getRouteApi avoids the router.tsx <-> SignupPage.tsx circular value import.
const routeApi = getRouteApi('/signup')

// choiceADVANTAGE was held back while its Hotel Statistics adapter was un-registered:
// offering a source whose night-audit pack would quarantine on ingest is worse
// than not listing it. Both its reports parse now.
const SUPPORTED_PMS = [
  { value: 'opera', label: 'Opera' },
  { value: 'autoclerk', label: 'AutoClerk' },
  { value: 'choiceadvantage', label: 'choiceADVANTAGE' },
  { value: 'hotelkey', label: 'HotelKey' },
  { value: 'mews', label: 'Mews' },
  { value: 'cloudbeds', label: 'Cloudbeds' },
  { value: 'apaleo', label: 'Apaleo' },
  { value: 'other', label: 'Other — my PMS isn’t listed' },
] as const satisfies readonly { value: PmsSource; label: string }[]
const JURISDICTIONS = ['US-CA', 'US-FL'] as const

// Derive a URL-safe workspace alias from the workspace name: lowercase, collapse
// non-alphanumerics to single hyphens, trim edge hyphens, cap at 63 chars. The
// trailing-hyphen trim runs AFTER the length cap so a hyphen that lands at char
// 63 isn't reintroduced.
function slugify(name: string): string {
  return name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+/, '')
    .slice(0, 63)
    .replace(/-+$/, '')
}

// The alias shape the backend enforces (signup_api.py `_ALIAS_RE`): lowercase
// alphanumeric start, then 1–62 more of alphanumeric/hyphen (2–63 total).
const ALIAS_RE = /^[a-z0-9][a-z0-9-]{1,62}$/

// Mirror the backend CompleteRequest constraints so a bad field is caught inline
// with a specific message, instead of bouncing off the server as an opaque 422
// the page can only render as "Something didn't go through." Returns the first
// problem in form (top-to-bottom) order, or null when every field is acceptable.
function validateDetails(v: {
  otp: string
  workspaceName: string
  alias: string
  propertyName: string
  pms: PmsSource
  pmsOther: string
  password: string
  isPasswordless: boolean
}): string | null {
  if (!v.otp.trim()) return 'Enter the verification code we emailed you.'
  if (!v.workspaceName.trim()) return 'Workspace name is required.'
  if (!v.alias) return 'Workspace URL is required.'
  if (!ALIAS_RE.test(v.alias))
    return 'Workspace URL can only use lowercase letters, numbers, and hyphens (2–63 characters).'
  if (!v.propertyName.trim()) return 'Property name is required.'
  if (v.pms === 'other' && !v.pmsOther.trim()) return 'Enter the name of your PMS.'
  if (!v.isPasswordless && v.password.length < 8)
    return 'Password must be at least 8 characters.'
  return null
}

export default function SignupPage() {
  const { token } = routeApi.useSearch()
  const invite = useQuery({
    queryKey: ['signup-invite', token],
    queryFn: () => getInvite(token as string),
    enabled: Boolean(token),
    retry: false,
  })

  // Fail closed: no token, or the invite lookup failed (404/expired/etc.) →
  // one generic refusal, no form. We never distinguish the failure reason.
  if (!token || invite.isError)
    return (
      <div className="mx-auto max-w-md p-8 text-center">
        <p className="text-ink-muted">
          This invite link isn&apos;t valid or has expired.
        </p>
      </div>
    )
  if (invite.isPending)
    return <div className="mx-auto max-w-md p-8 text-center text-ink-muted">Loading…</div>

  const email = typeof invite.data === 'string' ? invite.data : invite.data.email
  const authMode: AuthMode =
    typeof invite.data === 'string' ? 'password' : (invite.data.auth_mode ?? 'password')

  return <SignupFlow token={token} email={email} authMode={authMode} />
}

function SignupFlow({
  token,
  email,
  authMode,
}: {
  token: string
  email: string
  authMode: AuthMode
}) {
  const isPasswordless = authMode === 'passwordless'
  // Step machine — cell → details → done. Task 4 drives cell → details.
  //
  // The step is still called "cell" and still collects one, but the code goes
  // to the INVITED EMAIL (signup_api `_OTP_PURPOSE`). There is no SMS vendor,
  // and the cell is caller-supplied — keying delivery on it would let anyone
  // holding a leaked invite link send the code to a number they control. The
  // copy below says where the code is actually going, because a page that asks
  // for a phone number and then says "we sent your code" is telling someone to
  // watch the wrong device.
  const [step, setStep] = useState<'cell' | 'details' | 'done'>('cell')
  const [cell, setCell] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Stashed for the success screen + OIDC handoff. pmsName is the user-facing
  // PMS name (their typed "Other" value, else the selected label) for the
  // unsupported copy.
  const [result, setResult] = useState<{
    supported: boolean
    pmsName: string
    checkoutUrl: string | null
  } | null>(null)

  async function sendCode() {
    setBusy(true)
    setError(null)
    try {
      await requestOtp(token, cell)
      setStep('details')
    } catch (e) {
      // 429 -> back off; anything else collapses to the generic invalid-link
      // copy so we never leak which failure occurred.
      setError(
        e instanceof SignupError && e.status === 429
          ? 'Too many requests — please wait a minute and try again.'
          : "This invite link isn't valid or has expired.",
      )
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mx-auto max-w-md p-8">
      <h1 className="text-xl font-semibold">Create your workspace</h1>
      <p className="mt-1 text-sm text-ink-muted">Invited as {email}</p>
      {error && (
        <p role="alert" className="mt-4 text-sm text-danger-red">
          {error}
        </p>
      )}
      {step === 'cell' && (
        <form
          className="mt-6 space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            void sendCode()
          }}
        >
          <p className="text-sm text-ink-muted">
            We&apos;ll email your verification code to {email}. The mobile number is how we
            reach you about the property — we won&apos;t text you a code.
          </p>
          <label className="block text-sm">
            <span className="text-xs font-medium text-ink-muted">Mobile number</span>
            <input
              aria-label="Mobile number"
              name="cell"
              type="tel"
              inputMode="tel"
              autoComplete="tel"
              value={cell}
              onChange={(e) => setCell(e.target.value)}
              className={`mt-1 ${controlLargeClass}`}
            />
          </label>
          <button
            type="submit"
            disabled={busy || !cell}
            className="w-full rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
          >
            Send code
          </button>
        </form>
      )}
      {step === 'details' && (
        <DetailsStep
          token={token}
          cell={cell}
          isPasswordless={isPasswordless}
          onDone={(r) => {
            setResult(r)
            setStep('done')
          }}
        />
      )}
      {step === 'done' && result && (
        <DoneStep
          email={email}
          supported={result.supported}
          pmsName={result.pmsName}
          checkoutUrl={result.checkoutUrl}
        />
      )}
    </div>
  )
}

// Success screen. Confirms the workspace is ready, tells an unsupported-PMS
// owner their PMS is logged for later, and hands off to the OIDC login with the
// invited email as login_hint so Keycloak pre-fills it.
function DoneStep({
  email,
  supported,
  pmsName,
  checkoutUrl,
}: {
  email: string
  supported: boolean
  pmsName: string
  checkoutUrl: string | null
}) {
  const hasCheckout = Boolean(checkoutUrl && checkoutUrl.trim().length > 0)
  return (
    <div role="status" className="mt-6 space-y-4 text-center">
      {supported ? (
        <p className="text-sm text-ink">
          Your workspace is ready — your property is set up too.
        </p>
      ) : (
        <p className="text-sm text-ink">
          Your workspace is ready. We don&apos;t support {pmsName} yet — we&apos;ve
          logged it and will email {email} when it&apos;s live.
        </p>
      )}
      {hasCheckout && checkoutUrl !== null && (
        <div className="space-y-3 rounded-card border border-accent/30 bg-accent-soft/40 p-4 text-left">
          <p className="text-sm leading-relaxed text-ink">
            Add your payment method to start your 30-day free trial — $0.00 due today,
            auto-converts on day 31. Have a founder or pilot promo code? You can enter it on the
            Stripe Checkout screen.
          </p>
          <a
            href={checkoutUrl}
            className="block w-full rounded-control bg-accent px-3 py-2 text-center text-sm font-medium text-accent-contrast hover:opacity-95"
          >
            Continue to Stripe Checkout ($0 due today)
          </a>
        </div>
      )}
      <button
        type="button"
        onClick={() => void login(email)}
        className={
          hasCheckout
            ? 'w-full rounded-control border border-line-strong bg-surface-raised px-3 py-2 text-sm font-medium text-ink hover:bg-surface-sunken disabled:opacity-50'
            : 'w-full rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50'
        }
      >
        Go to your workspace
      </button>
    </div>
  )
}

// The details form: OTP + workspace/property fields, PMS select with an
// "Other" reveal, jurisdiction, password, and the completing submit.
function DetailsStep({
  token,
  cell,
  isPasswordless,
  onDone,
}: {
  token: string
  cell: string
  isPasswordless: boolean
  onDone: (r: { supported: boolean; pmsName: string; checkoutUrl: string | null }) => void
}) {
  const [otp, setOtp] = useState('')
  const [workspaceName, setWorkspaceName] = useState('')
  const [alias, setAlias] = useState('')
  const [aliasEdited, setAliasEdited] = useState(false)
  const [propertyName, setPropertyName] = useState('')
  const [pms, setPms] = useState<PmsSource>('opera')
  const [pmsOther, setPmsOther] = useState('')
  const [jurisdiction, setJurisdiction] = useState<string>('US-CA')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // Set when a refusal arrived AFTER the code was verified and therefore
  // consumed. The owner's typed details are all still here and still valid —
  // the only thing they are missing is a live code — so the fix is offered in
  // place rather than by sending them back to the first step, which would
  // unmount this component and discard everything they entered.
  const [codeSpent, setCodeSpent] = useState(false)

  async function resendCode() {
    setBusy(true)
    setError(null)
    try {
      await requestOtp(token, cell)
      setCodeSpent(false)
      setError('A new code is on its way — check your email.')
    } catch (e) {
      setError(
        e instanceof SignupError && e.status === 429
          ? 'Too many attempts — please wait a minute and try again.'
          : 'We could not send a new code just now. Please try again in a moment.',
      )
    } finally {
      setBusy(false)
    }
  }

  // The alias tracks the workspace name until the user edits the URL field.
  const effectiveAlias = aliasEdited ? alias : slugify(workspaceName)

  async function submit() {
    setError(null)
    // Catch what the backend would 422 on, BEFORE the request — a specific,
    // fixable message beats the opaque catch-all, and we never burn a round-trip.
    const clientError = validateDetails({
      otp,
      workspaceName,
      alias: effectiveAlias,
      propertyName,
      pms,
      pmsOther,
      password,
      isPasswordless,
    })
    if (clientError) {
      setError(clientError)
      return
    }
    setBusy(true)
    const payload: CompletePayload = {
      token,
      otp,
      workspace_name: workspaceName,
      workspace_alias: effectiveAlias,
      property_name: propertyName,
      pms_source: pms,
      wage_jurisdiction: jurisdiction,
      timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      cell,
      ...(isPasswordless ? {} : { password }),
      ...(pms === 'other' ? { pms_other_name: pmsOther } : {}),
    }
    try {
      const res = await completeSignup(payload)
      const pmsName =
        pms === 'other'
          ? pmsOther
          : (SUPPORTED_PMS.find((o) => o.value === pms)?.label ?? pms)
      const checkoutUrl =
        res.checkout_url && res.checkout_url.trim().length > 0 ? res.checkout_url : null
      onDone({ supported: res.pms_supported, pmsName, checkoutUrl })
    } catch (e) {
      const status = e instanceof SignupError ? e.status : 0
      // The code is single-use and `otp.verify` DELETES it the moment it
      // matches (usali/otp.py). Every refusal raised after that point therefore
      // leaves the owner holding a spent code: resubmitting the same form can
      // only ever come back 403, however correct their details are. So the
      // failures below split on one question — is the code still good? — and
      // the ones that burned it say so and offer a fresh one.
      const burnedTheCode = status === 422 || status >= 500 || status === 0
      setError(
        status === 403
          ? // Verified BEFORE the delete, so this code is still live: retype it.
            'That code is incorrect or expired.'
          : status === 429
            ? 'Too many attempts — please wait a minute and try again.'
            : status === 404
              ? // The invite itself is gone (expired, or already used to create
                // a workspace). A new code cannot revive it; only a new link.
                'This invite link has already been used or has expired. Request a new one to continue.'
              : status === 422
                ? 'Some details weren’t accepted. Check your entries, then request a new code and try again.'
                : // Ours, not theirs. Their details reached the server and
                  // passed the same checks the client applies, so blaming them
                  // sends the owner hunting a problem that is not in the form —
                  // which is exactly what a Keycloak read timeout and a database
                  // sequence collision both did here, wearing this same message.
                  'Something went wrong on our end — no workspace was created. Request a new code and try again in a moment.',
      )
      if (burnedTheCode) {
        setOtp('')
        setCodeSpent(true)
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <form
      className="mt-6 space-y-4"
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      {error && (
        <p role="alert" className="text-sm text-danger-red">
          {error}
        </p>
      )}
      {codeSpent && (
        <button
          type="button"
          onClick={() => void resendCode()}
          disabled={busy}
          className="text-sm underline underline-offset-2 disabled:opacity-50"
        >
          Send me a new code
        </button>
      )}
      <Field
        label="Verification code"
        value={otp}
        onChange={setOtp}
        inputMode="numeric"
        autoComplete="one-time-code"
      />
      <Field label="Workspace name" value={workspaceName} onChange={setWorkspaceName} />
      <Field
        label="Workspace URL"
        value={effectiveAlias}
        onChange={(v) => {
          setAliasEdited(true)
          setAlias(v)
        }}
      />
      <Field label="Property name" value={propertyName} onChange={setPropertyName} />
      <label className="block text-sm">
        <span className="text-xs font-medium text-ink-muted">PMS</span>
        {/* NOTE for test authors: /pms/i also matches the "Which PMS do you use?"
            reveal field, so once "Other" is selected, query this select by role
            (getByRole('combobox', { name: 'PMS' })) to avoid an ambiguous match. */}
        <select
          aria-label="PMS"
          value={pms}
          onChange={(e) => setPms(e.target.value as typeof pms)}
          className={`mt-1 ${controlLargeClass}`}
        >
          {SUPPORTED_PMS.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
      </label>
      {pms === 'other' && (
        <Field label="Which PMS do you use?" value={pmsOther} onChange={setPmsOther} />
      )}
      <label className="block text-sm">
        <span className="text-xs font-medium text-ink-muted">Jurisdiction</span>
        <select
          aria-label="Jurisdiction"
          value={jurisdiction}
          onChange={(e) => setJurisdiction(e.target.value)}
          className={`mt-1 ${controlLargeClass}`}
        >
          {JURISDICTIONS.map((j) => (
            <option key={j} value={j}>
              {j}
            </option>
          ))}
        </select>
      </label>
      {isPasswordless ? (
        <div
          role="note"
          className="rounded-control border border-line bg-surface-sunken px-3.5 py-3 text-xs leading-relaxed text-ink-muted"
        >
          <strong className="font-semibold text-ink">Passwordless sign-in enabled</strong> — after
          creating your workspace, you&apos;ll sign in with a one-time 6-digit email code or a
          Passkey (TouchID, FaceID, or security key). No password to remember or store.
        </div>
      ) : (
        <label className="block text-sm">
          <span className="text-xs font-medium text-ink-muted">Password</span>
          <input
            aria-label="Password"
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            className={`mt-1 ${controlLargeClass}`}
          />
        </label>
      )}
      <button
        type="submit"
        disabled={busy}
        className="w-full rounded-control bg-accent px-3 py-2 text-sm font-medium text-accent-contrast disabled:opacity-50"
      >
        Create workspace
      </button>
    </form>
  )
}

function Field({
  label,
  value,
  onChange,
  type,
  inputMode,
  autoComplete,
}: {
  label: string
  value: string
  onChange: (v: string) => void
  type?: string
  inputMode?: 'text' | 'numeric'
  autoComplete?: string
}) {
  return (
    <label className="block text-sm">
      <span className="text-xs font-medium text-ink-muted">{label}</span>
      <input
        aria-label={label}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        type={type}
        inputMode={inputMode}
        autoComplete={autoComplete}
        className={`mt-1 ${controlLargeClass}`}
      />
    </label>
  )
}
