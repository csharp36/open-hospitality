# Design: Sprint 2 — 100% Passwordless Auth (First-Party Email OTP SPI + Native Keycloak 26 Passkeys)

Date: 2026-12-21
Status: Approved
Scope: Zero-password operator authentication in PROD via a first-party Keycloak 26 Email OTP SPI over Postmark SMTP paired with native Keycloak 26 WebAuthn Passkeys (TouchID / FaceID / Windows Hello / YubiKey), passwordless `/signup` & operator provisioning (`USALI_AUTH_MODE=passwordless`), and 1-click Passkey enrollment from the portal sidebar.

---

## 1. First-Party Keycloak 26 Email OTP SPI (`scripts/cloud/keycloak-spi/email-otp/`)

- Built inside a `maven:3.9-eclipse-temurin-21` builder stage in `scripts/cloud/keycloak.Dockerfile` and installed into `/opt/keycloak/providers/oh-email-otp.jar` (zero third-party runtime JARs; compiles strictly against provided Keycloak 26 SPI interfaces).
- **Core security invariants (`EmailOtpChallenge` + `EmailOtpAuthenticator`):**
  - 6-digit numeric OTP generated via `java.security.SecureRandom`.
  - Only the **SHA-256 hex digest**, expiry epoch (`300s` TTL), failure count (max `5` attempts), and resend cooldown (`30s`) are stored in Keycloak `AuthenticationSessionModel` auth notes; plaintext codes are never logged.
  - Constant-time digest comparison (`MessageDigest.isEqual`).
  - Delivered via Keycloak's native `EmailSenderProvider` using the realm's Postmark SMTP configuration.
  - Pine-&-brass themed `oh-email-otp.ftl` template (`inputmode="numeric" autocomplete="one-time-code"`, masked email address, **Resend code**, and native Keycloak **Try another way / Use a Passkey** button).

---

## 2. PROD Passwordless Browser Flow & Passkey Policy

- Active ONLY under `--prod` in `scripts/cloud/make_cloud_realm.py` and `scripts/cloud/configure_auth.py` (dev/demo `devpass` flows remain untouched).
- `browserFlow: "oh-passwordless-browser"`:
  1. `auth-cookie` (`ALTERNATIVE`)
  2. `oh-passwordless-forms` (`ALTERNATIVE` sub-flow):
     - `auth-username-form` (`REQUIRED`) — email-only prompt + conditional WebAuthn Passkey sign-in; zero `auth-username-password-form`.
     - `oh-passwordless-methods` (`REQUIRED` sub-flow):
       - `webauthn-authenticator-passwordless` (`ALTERNATIVE`)
       - `oh-email-otp-authenticator` (`ALTERNATIVE`)
- WebAuthn Passwordless Policy: `rpEntityName = "Open Hospitality"`, `rpId = <AUTH_HOST>` (e.g. `auth.mandati.ai`), `userVerificationRequirement = "required"`, `requireResidentKey = "Yes"`, `passkeysEnabled = true`, `webauthn-register-passwordless` required action enabled.
- `configure_auth.py --prod` configures the realm's `smtpServer` block from Postmark env vars + `usali-smtp-password` Secret Manager secret.

---

## 3. Passwordless `/signup`, Provisioning & Portal Passkey Link

- `Settings.auth_mode: Literal["password", "passwordless"] = "password"` (`USALI_AUTH_MODE=passwordless` set in `scripts/cloud/deploy_prod.sh`).
- `KeycloakAdmin.mark_passwordless_ready(subject_id)`: sets `emailVerified=True` and `requiredActions=[]` with zero password credential stored.
- `GET /api/signup/validate` returns `auth_mode`. In `passwordless` mode, `POST /api/signup/complete` accepts omitted `password`, creates the Keycloak user with zero password, and `SignupPage.tsx` hides the password input.
- Operator creation in `workforce.py` honors `auth_mode == "passwordless"` (zero `UPDATE_PASSWORD` required action).
- `Layout.tsx` adds a **"Passkeys & Security"** link in the sidebar footer opening Keycloak's Account Security signing-in view.
