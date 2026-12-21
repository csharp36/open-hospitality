package ai.mandati.oh.auth;

import jakarta.ws.rs.core.MultivaluedMap;
import jakarta.ws.rs.core.Response;
import org.jboss.logging.Logger;
import org.keycloak.authentication.AuthenticationFlowContext;
import org.keycloak.authentication.AuthenticationFlowError;
import org.keycloak.authentication.Authenticator;
import org.keycloak.email.EmailException;
import org.keycloak.email.EmailSenderProvider;
import org.keycloak.forms.login.LoginFormsProvider;
import org.keycloak.models.AuthenticatorConfigModel;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.RealmModel;
import org.keycloak.models.UserModel;
import org.keycloak.sessions.AuthenticationSessionModel;

import java.security.SecureRandom;
import java.time.Instant;
import java.util.Map;

/**
 * First-party Keycloak 26 Email OTP Authenticator.
 *
 * <p>Stores only the SHA-256 digest, expiry epoch, failure counter, and last
 * sent timestamp in {@link AuthenticationSessionModel} auth notes. Plaintext
 * codes are sent via Keycloak's native {@link EmailSenderProvider} and are
 * never written to logs.
 */
public class EmailOtpAuthenticator implements Authenticator {

    private static final Logger LOG = Logger.getLogger(EmailOtpAuthenticator.class);
    private static final SecureRandom SECURE_RANDOM = new SecureRandom();

    static final String TEMPLATE_NAME = "oh-email-otp.ftl";

    static final String NOTE_HASH = "oh_email_otp_hash";
    static final String NOTE_EXPIRES_AT = "oh_email_otp_expires_at";
    static final String NOTE_ATTEMPTS = "oh_email_otp_attempts";
    static final String NOTE_LAST_SENT_AT = "oh_email_otp_last_sent_at";
    static final String NOTE_USER_ID = "oh_email_otp_user_id";

    @Override
    public void authenticate(AuthenticationFlowContext context) {
        UserModel user = context.getUser();
        if (user == null || user.getEmail() == null || user.getEmail().isBlank()) {
            LOG.warn("Email OTP requested for missing user or user without email");
            context.failure(AuthenticationFlowError.INVALID_USER);
            return;
        }

        AuthenticationSessionModel authSession = context.getAuthenticationSession();
        long now = Instant.now().getEpochSecond();
        int maxAttempts = getIntConfig(
                context,
                EmailOtpAuthenticatorFactory.CONFIG_MAX_ATTEMPTS,
                EmailOtpChallenge.DEFAULT_MAX_ATTEMPTS);

        String storedUserId = authSession.getAuthNote(NOTE_USER_ID);
        if (storedUserId != null && !storedUserId.equals(user.getId())) {
            clearNotes(authSession);
        }

        String existingHash = authSession.getAuthNote(NOTE_HASH);
        long existingExpiresAt = parseLong(authSession.getAuthNote(NOTE_EXPIRES_AT), 0L);
        int existingAttempts = parseInt(authSession.getAuthNote(NOTE_ATTEMPTS), 0);

        boolean hasActiveChallenge = existingHash != null
                && !existingHash.isBlank()
                && now < existingExpiresAt
                && existingAttempts < maxAttempts;

        if (!hasActiveChallenge) {
            try {
                issueAndSendCode(context, user, now);
            } catch (EmailException e) {
                clearNotes(authSession);
                LOG.errorf(e, "Failed to deliver Email OTP for userId=%s", user.getId());
                context.failureChallenge(
                        AuthenticationFlowError.INTERNAL_ERROR,
                        buildForm(context, user, "Unable to send verification code. Please try again.", null));
                return;
            }
        }

        context.challenge(buildForm(context, user, null, null));
    }

    @Override
    public void action(AuthenticationFlowContext context) {
        UserModel user = context.getUser();
        if (user == null || user.getEmail() == null || user.getEmail().isBlank()) {
            context.failure(AuthenticationFlowError.INVALID_USER);
            return;
        }

        MultivaluedMap<String, String> formData = context.getHttpRequest().getDecodedFormParameters();
        AuthenticationSessionModel authSession = context.getAuthenticationSession();
        long now = Instant.now().getEpochSecond();

        if ("resend".equals(formData.getFirst("resend"))) {
            long lastSent = parseLong(authSession.getAuthNote(NOTE_LAST_SENT_AT), 0L);
            long cooldown = getLongConfig(
                    context,
                    EmailOtpAuthenticatorFactory.CONFIG_RESEND_COOLDOWN_SECONDS,
                    EmailOtpChallenge.DEFAULT_RESEND_COOLDOWN_SECONDS);
            if (!EmailOtpChallenge.canResend(lastSent, now, cooldown)) {
                long remaining = Math.max(1L, cooldown - (now - lastSent));
                context.challenge(buildForm(
                        context,
                        user,
                        "Please wait " + remaining + " seconds before requesting a new code.",
                        null));
                return;
            }
            try {
                issueAndSendCode(context, user, now);
                context.challenge(buildForm(context, user, null, "A new 6-digit code was sent."));
            } catch (EmailException e) {
                LOG.errorf(e, "Failed to resend Email OTP for userId=%s", user.getId());
                context.failureChallenge(
                        AuthenticationFlowError.INTERNAL_ERROR,
                        buildForm(context, user, "Unable to send verification code. Please try again.", null));
            }
            return;
        }

        String submitted = formData.getFirst("code");
        String expectedHash = authSession.getAuthNote(NOTE_HASH);
        long expiresAt = parseLong(authSession.getAuthNote(NOTE_EXPIRES_AT), 0L);
        int attempts = parseInt(authSession.getAuthNote(NOTE_ATTEMPTS), 0);
        int maxAttempts = getIntConfig(
                context,
                EmailOtpAuthenticatorFactory.CONFIG_MAX_ATTEMPTS,
                EmailOtpChallenge.DEFAULT_MAX_ATTEMPTS);

        EmailOtpChallenge.VerificationResult result = EmailOtpChallenge.verifyCode(
                submitted, expectedHash, expiresAt, now, attempts, maxAttempts);

        switch (result) {
            case VALID -> {
                clearNotes(authSession);
                context.success();
            }
            case LOCKED -> {
                authSession.removeAuthNote(NOTE_HASH);
                context.failureChallenge(
                        AuthenticationFlowError.INVALID_CREDENTIALS,
                        buildForm(context, user, "Too many incorrect attempts. Request a new code.", null));
            }
            case EXPIRED -> context.failureChallenge(
                    AuthenticationFlowError.EXPIRED_CODE,
                    buildForm(context, user, "That code has expired. Request a new code.", null));
            case INVALID -> {
                int nextAttempts = attempts + 1;
                authSession.setAuthNote(NOTE_ATTEMPTS, String.valueOf(nextAttempts));
                if (nextAttempts >= maxAttempts) {
                    authSession.removeAuthNote(NOTE_HASH);
                    context.failureChallenge(
                            AuthenticationFlowError.INVALID_CREDENTIALS,
                            buildForm(context, user, "Too many incorrect attempts. Request a new code.", null));
                } else {
                    context.failureChallenge(
                            AuthenticationFlowError.INVALID_CREDENTIALS,
                            buildForm(context, user, "Invalid code. Please try again.", null));
                }
            }
        }
    }

    @Override
    public boolean requiresUser() {
        return true;
    }

    @Override
    public boolean configuredFor(KeycloakSession session, RealmModel realm, UserModel user) {
        return user != null && user.getEmail() != null && !user.getEmail().isBlank();
    }

    @Override
    public void setRequiredActions(KeycloakSession session, RealmModel realm, UserModel user) {
        // No required actions needed; user email is already provisioned.
    }

    @Override
    public void close() {
        // No resources to release.
    }

    private void issueAndSendCode(AuthenticationFlowContext context, UserModel user, long nowEpochSec)
            throws EmailException {
        int codeLength = getIntConfig(
                context,
                EmailOtpAuthenticatorFactory.CONFIG_CODE_LENGTH,
                EmailOtpChallenge.DEFAULT_CODE_LENGTH);
        long ttlSeconds = getLongConfig(
                context,
                EmailOtpAuthenticatorFactory.CONFIG_TTL_SECONDS,
                EmailOtpChallenge.DEFAULT_TTL_SECONDS);

        String code = EmailOtpChallenge.generateCode(SECURE_RANDOM, codeLength);
        String hashHex = EmailOtpChallenge.sha256Hex(code);

        AuthenticationSessionModel authSession = context.getAuthenticationSession();
        authSession.setAuthNote(NOTE_HASH, hashHex);
        authSession.setAuthNote(NOTE_EXPIRES_AT, String.valueOf(nowEpochSec + ttlSeconds));
        authSession.setAuthNote(NOTE_ATTEMPTS, "0");
        authSession.setAuthNote(NOTE_LAST_SENT_AT, String.valueOf(nowEpochSec));
        authSession.setAuthNote(NOTE_USER_ID, user.getId());

        long ttlMinutes = Math.max(1L, (ttlSeconds + 59L) / 60L);
        RealmModel realm = context.getRealm();
        String subject = "Your Open Hospitality sign-in code";
        String textBody = buildPlainTextEmail(code, ttlMinutes);
        String htmlBody = buildHtmlEmail(code, ttlMinutes);

        EmailSenderProvider sender = context.getSession().getProvider(EmailSenderProvider.class);
        sender.send(realm.getSmtpConfig(), user.getEmail(), subject, textBody, htmlBody);
    }

    private Response buildForm(
            AuthenticationFlowContext context,
            UserModel user,
            String errorMessage,
            String successMessage) {
        int codeLength = getIntConfig(
                context,
                EmailOtpAuthenticatorFactory.CONFIG_CODE_LENGTH,
                EmailOtpChallenge.DEFAULT_CODE_LENGTH);
        long ttlSeconds = getLongConfig(
                context,
                EmailOtpAuthenticatorFactory.CONFIG_TTL_SECONDS,
                EmailOtpChallenge.DEFAULT_TTL_SECONDS);
        long ttlMinutes = Math.max(1L, (ttlSeconds + 59L) / 60L);

        LoginFormsProvider form = context.form()
                .setAttribute("maskedEmail", EmailOtpChallenge.maskEmail(user.getEmail()))
                .setAttribute("ttlMinutes", ttlMinutes)
                .setAttribute("codeLength", codeLength);

        if (errorMessage != null && !errorMessage.isBlank()) {
            form.setError(errorMessage);
        } else if (successMessage != null && !successMessage.isBlank()) {
            form.setSuccess(successMessage);
        }
        return form.createForm(TEMPLATE_NAME);
    }

    private static void clearNotes(AuthenticationSessionModel authSession) {
        authSession.removeAuthNote(NOTE_HASH);
        authSession.removeAuthNote(NOTE_EXPIRES_AT);
        authSession.removeAuthNote(NOTE_ATTEMPTS);
        authSession.removeAuthNote(NOTE_LAST_SENT_AT);
        authSession.removeAuthNote(NOTE_USER_ID);
    }

    private static String buildPlainTextEmail(String code, long ttlMinutes) {
        return "Open Hospitality\n\n"
                + "Your one-time sign-in code is: " + code + "\n\n"
                + "This code expires in " + ttlMinutes + " minutes.\n"
                + "If you did not request this code, you can safely ignore this email.\n";
    }

    private static String buildHtmlEmail(String code, long ttlMinutes) {
        return "<!doctype html><html><body style=\"margin:0;padding:24px;background:#0e2620;"
                + "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#f1ebde;\">"
                + "<div style=\"max-width:480px;margin:0 auto;background:#14342b;"
                + "border:1px solid rgba(207,162,87,0.35);border-radius:12px;padding:32px;\">"
                + "<div style=\"font-family:Georgia,serif;font-size:20px;font-weight:600;"
                + "color:#f1ebde;margin-bottom:16px;\">Open Hospitality</div>"
                + "<p style=\"margin:0 0 16px;color:#d6e2da;font-size:15px;line-height:1.5;\">"
                + "Use this one-time code to finish signing in:</p>"
                + "<div style=\"font-family:ui-monospace,SFMono-Regular,Menlo,monospace;"
                + "font-size:32px;font-weight:700;letter-spacing:0.25em;text-align:center;"
                + "padding:18px 16px;margin:20px 0;background:#0e2620;"
                + "border:1px solid #cfa257;border-radius:8px;color:#cfa257;\">"
                + code
                + "</div>"
                + "<p style=\"margin:0;color:#a7bcae;font-size:13px;line-height:1.5;\">"
                + "This code expires in " + ttlMinutes + " minutes. "
                + "If you did not request this code, you can safely ignore this email.</p>"
                + "</div></body></html>";
    }

    private static int getIntConfig(AuthenticationFlowContext context, String key, int defaultValue) {
        AuthenticatorConfigModel model = context.getAuthenticatorConfig();
        if (model == null || model.getConfig() == null) {
            return defaultValue;
        }
        return parseInt(model.getConfig().get(key), defaultValue);
    }

    private static long getLongConfig(AuthenticationFlowContext context, String key, long defaultValue) {
        AuthenticatorConfigModel model = context.getAuthenticatorConfig();
        if (model == null || model.getConfig() == null) {
            return defaultValue;
        }
        Map<String, String> config = model.getConfig();
        return parseLong(config.get(key), defaultValue);
    }

    private static int parseInt(String value, int defaultValue) {
        if (value == null || value.isBlank()) {
            return defaultValue;
        }
        try {
            return Integer.parseInt(value.trim());
        } catch (NumberFormatException e) {
            return defaultValue;
        }
    }

    private static long parseLong(String value, long defaultValue) {
        if (value == null || value.isBlank()) {
            return defaultValue;
        }
        try {
            return Long.parseLong(value.trim());
        } catch (NumberFormatException e) {
            return defaultValue;
        }
    }
}
