<#import "template.ftl" as layout>
<@layout.registrationLayout displayInfo=false displayMessage=true; section>
    <#if section = "header">
        ${msg("ohOtpHeader")}
    <#elseif section = "form">
        <div id="kc-form">
            <div id="kc-form-wrapper">
                <p class="instruction" style="margin-bottom: 18px; line-height: 1.5;">
                    ${msg("ohOtpInstructionPrefix", codeLength!6)}
                    <strong style="color: var(--oh-ivory, #f1ebde);">${maskedEmail!''}</strong>.
                    ${msg("ohOtpInstructionExpiry", ttlMinutes!5)}
                </p>

                <form id="kc-form-login" action="${url.loginAction}" method="post">
                    <div class="${properties.kcFormGroupClass!}">
                        <label for="code" class="${properties.kcLabelClass!}">
                            ${msg("ohOtpCodeLabel")}
                        </label>
                        <input
                            id="code"
                            name="code"
                            type="text"
                            inputmode="numeric"
                            pattern="[0-9]*"
                            autocomplete="one-time-code"
                            maxlength="${codeLength!6}"
                            autofocus
                            required
                            placeholder="000000"
                            class="${properties.kcInputClass!}"
                            style="font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 22px; letter-spacing: 0.3em; text-align: center; padding: 12px 14px;"
                        />
                    </div>

                    <div id="kc-form-buttons" class="${properties.kcFormGroupClass!}">
                        <button
                            id="kc-login"
                            type="submit"
                            class="${properties.kcButtonClass!} ${properties.kcButtonPrimaryClass!} ${properties.kcButtonBlockClass!} ${properties.kcButtonLargeClass!}">
                            ${msg("ohOtpVerifyButton")}
                        </button>
                    </div>
                </form>

                <div style="display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-top: 16px; flex-wrap: wrap;">
                    <form id="kc-resend-otp-form" action="${url.loginAction}" method="post" style="margin: 0;">
                        <button
                            type="submit"
                            name="resend"
                            value="resend"
                            formnovalidate
                            class="pf-c-button pf-m-link"
                            style="padding-left: 0; padding-right: 0;">
                            ${msg("ohOtpResendButton")}
                        </button>
                    </form>

                    <#if auth?has_content && auth.showTryAnotherWayLink()>
                        <form id="kc-select-try-another-way-form" action="${url.loginAction}" method="post" style="margin: 0;">
                            <input type="hidden" name="tryAnotherWay" value="on"/>
                            <button
                                type="submit"
                                id="try-another-way"
                                class="pf-c-button pf-m-link"
                                style="padding-left: 0; padding-right: 0;">
                                ${msg("ohOtpTryAnotherWay")}
                            </button>
                        </form>
                    </#if>
                </div>
            </div>
        </div>
    </#if>
</@layout.registrationLayout>
