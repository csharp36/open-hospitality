package ai.mandati.oh.auth;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.util.Locale;
import java.util.Objects;

/**
 * Pure-Java cryptographic and validation primitives for the Open Hospitality
 * passwordless Email OTP challenge.
 *
 * <p>Intentionally free of Keycloak runtime dependencies so all security
 * invariants (zero-padded SecureRandom generation, SHA-256 hashing,
 * constant-time verification, attempt lockout, expiry, resend cooldown, and
 * email masking) are unit-tested cleanly offline.
 */
public final class EmailOtpChallenge {

    public static final int DEFAULT_CODE_LENGTH = 6;
    public static final long DEFAULT_TTL_SECONDS = 300L;
    public static final int DEFAULT_MAX_ATTEMPTS = 5;
    public static final long DEFAULT_RESEND_COOLDOWN_SECONDS = 30L;

    public enum VerificationResult {
        VALID,
        EXPIRED,
        LOCKED,
        INVALID
    }

    private EmailOtpChallenge() {
    }

    /**
     * Generates a zero-padded numeric OTP of {@code length} digits using the
     * supplied {@link SecureRandom}.
     */
    public static String generateCode(SecureRandom random, int length) {
        Objects.requireNonNull(random, "random must not be null");
        if (length < 1 || length > 16) {
            throw new IllegalArgumentException("length must be between 1 and 16");
        }
        StringBuilder sb = new StringBuilder(length);
        for (int i = 0; i < length; i++) {
            sb.append(random.nextInt(10));
        }
        return sb.toString();
    }

    /**
     * Returns the lowercase hexadecimal SHA-256 digest of {@code code}.
     */
    public static String sha256Hex(String code) {
        Objects.requireNonNull(code, "code must not be null");
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] hash = digest.digest(code.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(hash.length * 2);
            for (byte b : hash) {
                hex.append(Character.forDigit((b >> 4) & 0xF, 16));
                hex.append(Character.forDigit(b & 0xF, 16));
            }
            return hex.toString();
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 algorithm unavailable", e);
        }
    }

    /**
     * Verifies a user-submitted OTP against a stored SHA-256 hex digest using
     * constant-time byte comparison ({@link MessageDigest#isEqual}).
     */
    public static VerificationResult verifyCode(
            String submitted,
            String expectedHashHex,
            long expiresAtEpochSec,
            long nowEpochSec,
            int attempts,
            int maxAttempts) {
        if (maxAttempts <= 0 || attempts >= maxAttempts) {
            return VerificationResult.LOCKED;
        }
        if (expectedHashHex == null || expectedHashHex.isBlank()) {
            return VerificationResult.EXPIRED;
        }
        if (nowEpochSec >= expiresAtEpochSec) {
            return VerificationResult.EXPIRED;
        }
        if (submitted == null) {
            return VerificationResult.INVALID;
        }
        String normalized = submitted.trim();
        if (normalized.isEmpty()) {
            return VerificationResult.INVALID;
        }
        byte[] actual = sha256Hex(normalized).getBytes(StandardCharsets.UTF_8);
        byte[] expected = expectedHashHex.trim().toLowerCase(Locale.ROOT).getBytes(StandardCharsets.UTF_8);
        if (MessageDigest.isEqual(actual, expected)) {
            return VerificationResult.VALID;
        }
        return VerificationResult.INVALID;
    }

    /**
     * Returns {@code true} when at least {@code cooldownSec} seconds have
     * elapsed since {@code lastSentEpochSec}.
     */
    public static boolean canResend(long lastSentEpochSec, long nowEpochSec, long cooldownSec) {
        if (lastSentEpochSec <= 0L || cooldownSec <= 0L) {
            return true;
        }
        return (nowEpochSec - lastSentEpochSec) >= cooldownSec;
    }

    /**
     * Masks an email address for display on the OTP prompt, e.g.
     * {@code alice@hotel.com} -> {@code a***@hotel.com}.
     */
    public static String maskEmail(String email) {
        if (email == null) {
            return "";
        }
        String trimmed = email.trim();
        if (trimmed.isEmpty()) {
            return "";
        }
        int at = trimmed.indexOf('@');
        if (at <= 0 || at >= trimmed.length() - 1) {
            return "***";
        }
        String local = trimmed.substring(0, at);
        String domain = trimmed.substring(at + 1);
        return local.charAt(0) + "***@" + domain;
    }
}
