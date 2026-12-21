package ai.mandati.oh.auth;

import org.keycloak.Config;
import org.keycloak.authentication.Authenticator;
import org.keycloak.authentication.AuthenticatorFactory;
import org.keycloak.models.AuthenticationExecutionModel;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.KeycloakSessionFactory;
import org.keycloak.provider.ProviderConfigProperty;

import java.util.List;

/**
 * SPI factory registering {@link EmailOtpAuthenticator} under provider ID
 * {@value #PROVIDER_ID}.
 */
public class EmailOtpAuthenticatorFactory implements AuthenticatorFactory {

    public static final String PROVIDER_ID = "oh-email-otp-authenticator";

    public static final String CONFIG_CODE_LENGTH = "code_length";
    public static final String CONFIG_TTL_SECONDS = "ttl_seconds";
    public static final String CONFIG_MAX_ATTEMPTS = "max_attempts";
    public static final String CONFIG_RESEND_COOLDOWN_SECONDS = "resend_cooldown_seconds";

    private static final EmailOtpAuthenticator SINGLETON = new EmailOtpAuthenticator();

    private static final AuthenticationExecutionModel.Requirement[] REQUIREMENT_CHOICES = {
            AuthenticationExecutionModel.Requirement.REQUIRED,
            AuthenticationExecutionModel.Requirement.ALTERNATIVE,
            AuthenticationExecutionModel.Requirement.DISABLED
    };

    private static final List<ProviderConfigProperty> CONFIG_PROPERTIES = List.of(
            property(
                    CONFIG_CODE_LENGTH,
                    "OTP Code Length",
                    "Number of numeric digits in each one-time sign-in code.",
                    String.valueOf(EmailOtpChallenge.DEFAULT_CODE_LENGTH)),
            property(
                    CONFIG_TTL_SECONDS,
                    "Code TTL (seconds)",
                    "Number of seconds a verification code remains valid.",
                    String.valueOf(EmailOtpChallenge.DEFAULT_TTL_SECONDS)),
            property(
                    CONFIG_MAX_ATTEMPTS,
                    "Max Verification Attempts",
                    "Maximum incorrect submissions allowed before the code is invalidated.",
                    String.valueOf(EmailOtpChallenge.DEFAULT_MAX_ATTEMPTS)),
            property(
                    CONFIG_RESEND_COOLDOWN_SECONDS,
                    "Resend Cooldown (seconds)",
                    "Minimum seconds between consecutive code emails.",
                    String.valueOf(EmailOtpChallenge.DEFAULT_RESEND_COOLDOWN_SECONDS)));

    private static ProviderConfigProperty property(
            String name, String label, String helpText, String defaultValue) {
        ProviderConfigProperty prop = new ProviderConfigProperty();
        prop.setName(name);
        prop.setLabel(label);
        prop.setHelpText(helpText);
        prop.setType(ProviderConfigProperty.STRING_TYPE);
        prop.setDefaultValue(defaultValue);
        return prop;
    }

    @Override
    public String getId() {
        return PROVIDER_ID;
    }

    @Override
    public String getDisplayType() {
        return "Open Hospitality Email OTP";
    }

    @Override
    public String getReferenceCategory() {
        return "otp";
    }

    @Override
    public boolean isConfigurable() {
        return true;
    }

    @Override
    public AuthenticationExecutionModel.Requirement[] getRequirementChoices() {
        return REQUIREMENT_CHOICES.clone();
    }

    @Override
    public boolean isUserSetupAllowed() {
        return false;
    }

    @Override
    public String getHelpText() {
        return "Sends a single-use numeric verification code to the user's email address via realm SMTP.";
    }

    @Override
    public List<ProviderConfigProperty> getConfigProperties() {
        return CONFIG_PROPERTIES;
    }

    @Override
    public Authenticator create(KeycloakSession session) {
        return SINGLETON;
    }

    @Override
    public void init(Config.Scope config) {
        // No factory-level init needed.
    }

    @Override
    public void postInit(KeycloakSessionFactory factory) {
        // No post-init needed.
    }

    @Override
    public void close() {
        // No resources to release.
    }
}
