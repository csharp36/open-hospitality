package ai.mandati.oh.auth;

import org.junit.jupiter.api.Test;

import java.security.SecureRandom;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class EmailOtpChallengeTest {

    @Test
    void generateCodeReturnsZeroPaddedNumericStringOfRequestedLength() {
        SecureRandom fixedZero = new SecureRandom() {
            @Override
            public int nextInt(int bound) {
                return 0;
            }
        };
        assertEquals("000000", EmailOtpChallenge.generateCode(fixedZero, 6));
        assertEquals("0000", EmailOtpChallenge.generateCode(fixedZero, 4));

        SecureRandom realRandom = new SecureRandom();
        for (int i = 0; i < 50; i++) {
            String code = EmailOtpChallenge.generateCode(realRandom, 6);
            assertEquals(6, code.length());
            assertTrue(code.matches("\\d{6}"), "Expected 6 digits, got: " + code);
        }
    }

    @Test
    void generateCodeRejectsInvalidArguments() {
        assertThrows(NullPointerException.class, () -> EmailOtpChallenge.generateCode(null, 6));
        assertThrows(IllegalArgumentException.class, () -> EmailOtpChallenge.generateCode(new SecureRandom(), 0));
        assertThrows(IllegalArgumentException.class, () -> EmailOtpChallenge.generateCode(new SecureRandom(), 17));
    }

    @Test
    void sha256HexMatchesStandardDigestAndIsLowercase() {
        // Known SHA-256 of "123456"
        String hash = EmailOtpChallenge.sha256Hex("123456");
        assertEquals("8d969eef6ecad3c29a3a629280e686cf0c3f5d5a86aff3ca12020c923adc6c92", hash);
        assertEquals(64, hash.length());
        assertNotEquals(hash, EmailOtpChallenge.sha256Hex("654321"));
    }

    @Test
    void verifyCodeAcceptsValidCodeAndTrimsWhitespace() {
        String hash = EmailOtpChallenge.sha256Hex("042918");
        assertEquals(
                EmailOtpChallenge.VerificationResult.VALID,
                EmailOtpChallenge.verifyCode("042918", hash, 1_300L, 1_000L, 0, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.VALID,
                EmailOtpChallenge.verifyCode("  042918 \n", hash.toUpperCase(), 1_300L, 1_299L, 4, 5));
    }

    @Test
    void verifyCodeRejectsWrongOrBlankCodeAsInvalid() {
        String hash = EmailOtpChallenge.sha256Hex("042918");
        assertEquals(
                EmailOtpChallenge.VerificationResult.INVALID,
                EmailOtpChallenge.verifyCode("999999", hash, 1_300L, 1_000L, 0, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.INVALID,
                EmailOtpChallenge.verifyCode("", hash, 1_300L, 1_000L, 0, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.INVALID,
                EmailOtpChallenge.verifyCode("   ", hash, 1_300L, 1_000L, 0, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.INVALID,
                EmailOtpChallenge.verifyCode(null, hash, 1_300L, 1_000L, 0, 5));
    }

    @Test
    void verifyCodeEnforcesExpiry() {
        String hash = EmailOtpChallenge.sha256Hex("042918");
        assertEquals(
                EmailOtpChallenge.VerificationResult.EXPIRED,
                EmailOtpChallenge.verifyCode("042918", hash, 1_300L, 1_300L, 0, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.EXPIRED,
                EmailOtpChallenge.verifyCode("042918", hash, 1_300L, 1_301L, 0, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.EXPIRED,
                EmailOtpChallenge.verifyCode("042918", null, 1_300L, 1_000L, 0, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.EXPIRED,
                EmailOtpChallenge.verifyCode("042918", " ", 1_300L, 1_000L, 0, 5));
    }

    @Test
    void verifyCodeEnforcesLockoutBeforeExpiryAndMatch() {
        String hash = EmailOtpChallenge.sha256Hex("042918");
        assertEquals(
                EmailOtpChallenge.VerificationResult.LOCKED,
                EmailOtpChallenge.verifyCode("042918", hash, 1_300L, 1_000L, 5, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.LOCKED,
                EmailOtpChallenge.verifyCode("042918", hash, 1_300L, 2_000L, 6, 5));
        assertEquals(
                EmailOtpChallenge.VerificationResult.LOCKED,
                EmailOtpChallenge.verifyCode("042918", hash, 1_300L, 1_000L, 0, 0));
    }

    @Test
    void canResendEnforcesCooldownBoundary() {
        assertTrue(EmailOtpChallenge.canResend(0L, 1_000L, 30L));
        assertFalse(EmailOtpChallenge.canResend(1_000L, 1_000L, 30L));
        assertFalse(EmailOtpChallenge.canResend(1_000L, 1_029L, 30L));
        assertTrue(EmailOtpChallenge.canResend(1_000L, 1_030L, 30L));
        assertTrue(EmailOtpChallenge.canResend(1_000L, 1_100L, 30L));
        assertTrue(EmailOtpChallenge.canResend(1_000L, 1_005L, 0L));
    }

    @Test
    void maskEmailHandlesNormalShortAndMalformedAddresses() {
        assertEquals("a***@hotel.com", EmailOtpChallenge.maskEmail("alice@hotel.com"));
        assertEquals("a***@hotel.com", EmailOtpChallenge.maskEmail("a@hotel.com"));
        assertEquals("a***@hotel.com", EmailOtpChallenge.maskEmail("ab@hotel.com"));
        assertEquals("a***@hotel.com", EmailOtpChallenge.maskEmail("  alice@hotel.com  "));
        assertEquals("", EmailOtpChallenge.maskEmail(null));
        assertEquals("", EmailOtpChallenge.maskEmail("   "));
        assertEquals("***", EmailOtpChallenge.maskEmail("not-an-email"));
        assertEquals("***", EmailOtpChallenge.maskEmail("@hotel.com"));
        assertEquals("***", EmailOtpChallenge.maskEmail("alice@"));
    }
}
