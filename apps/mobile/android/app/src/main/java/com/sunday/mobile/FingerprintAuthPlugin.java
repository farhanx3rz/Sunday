package com.sunday.mobile;

import android.app.Activity;
import android.content.Context;
import android.content.pm.PackageManager;
import android.hardware.biometrics.BiometricManager;
import android.hardware.biometrics.BiometricPrompt;
import android.hardware.fingerprint.FingerprintManager;
import android.os.Build;
import android.os.CancellationSignal;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.util.concurrent.Executor;

/**
 * Fingerprint-only biometric authentication plugin.
 * Strictly enforces fingerprint hardware + enrolled fingerprints; never allows
 * face unlock, iris, or device PIN/pattern/password fallback.
 */
@CapacitorPlugin(name = "FingerprintAuth")
public class FingerprintAuthPlugin extends Plugin {

    private static final class SupportStatus {
        final boolean available;
        final boolean hardwareDetected;
        final boolean hasEnrolledFingerprints;
        final String reason;

        SupportStatus(boolean available, boolean hardwareDetected, boolean hasEnrolledFingerprints, String reason) {
            this.available = available;
            this.hardwareDetected = hardwareDetected;
            this.hasEnrolledFingerprints = hasEnrolledFingerprints;
            this.reason = reason;
        }
    }

    @SuppressWarnings("deprecation")
    private SupportStatus checkFingerprintSupport() {
        Context ctx = getContext();
        if (ctx == null) {
            return new SupportStatus(false, false, false, "Context unavailable");
        }
        PackageManager pm = ctx.getPackageManager();
        if (pm == null || !pm.hasSystemFeature(PackageManager.FEATURE_FINGERPRINT)) {
            return new SupportStatus(false, false, false, "Device does not have fingerprint hardware");
        }

        FingerprintManager fm = ctx.getSystemService(FingerprintManager.class);
        if (fm == null || !fm.isHardwareDetected()) {
            return new SupportStatus(false, false, false, "Fingerprint sensor not detected");
        }
        if (!fm.hasEnrolledFingerprints()) {
            return new SupportStatus(false, true, false, "No fingerprints enrolled in Android Settings");
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            BiometricManager bm = ctx.getSystemService(BiometricManager.class);
            if (bm != null) {
                int canAuth = bm.canAuthenticate(BiometricManager.Authenticators.BIOMETRIC_STRONG);
                if (canAuth != BiometricManager.BIOMETRIC_SUCCESS) {
                    return new SupportStatus(false, true, true, "Strong fingerprint biometric is not ready");
                }
            }
        }
        return new SupportStatus(true, true, true, "Fingerprint ready");
    }

    @PluginMethod
    public void isAvailable(PluginCall call) {
        SupportStatus st = checkFingerprintSupport();
        JSObject ret = new JSObject();
        ret.put("available", st.available);
        ret.put("hardwareDetected", st.hardwareDetected);
        ret.put("hasEnrolledFingerprints", st.hasEnrolledFingerprints);
        ret.put("biometryType", "fingerprint");
        ret.put("reason", st.reason);
        call.resolve(ret);
    }

    @PluginMethod
    public void authenticate(PluginCall call) {
        SupportStatus st = checkFingerprintSupport();
        if (!st.available) {
            call.reject(st.reason, "FINGERPRINT_UNAVAILABLE");
            return;
        }
        Activity activity = getActivity();
        if (activity == null) {
            call.reject("Activity unavailable", "NO_ACTIVITY");
            return;
        }

        String title = call.getString("title", "Fingerprint Unlock");
        String subtitle = call.getString("subtitle", "Touch the fingerprint sensor");
        String negativeText = call.getString("negativeText", "Cancel");

        activity.runOnUiThread(() -> {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                authenticateWithBiometricPrompt(activity, title, subtitle, negativeText, call);
            } else {
                authenticateWithLegacyFingerprintManager(activity, call);
            }
        });
    }

    @SuppressWarnings("NewApi")
    private void authenticateWithBiometricPrompt(
            Activity activity,
            String title,
            String subtitle,
            String negativeText,
            PluginCall call
    ) {
        try {
            BiometricPrompt.Builder builder = new BiometricPrompt.Builder(activity)
                    .setTitle(title != null ? title : "Fingerprint Unlock")
                    .setSubtitle(subtitle != null ? subtitle : "Touch the fingerprint sensor");

            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                builder.setConfirmationRequired(false);
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                builder.setAllowedAuthenticators(BiometricManager.Authenticators.BIOMETRIC_STRONG);
            }

            Executor executor = activity.getMainExecutor();
            builder.setNegativeButton(
                    negativeText != null ? negativeText : "Cancel",
                    executor,
                    (dialog, which) -> call.reject("Fingerprint authentication cancelled", "USER_CANCELLED")
            );

            BiometricPrompt prompt = builder.build();
            CancellationSignal cancelSignal = new CancellationSignal();
            prompt.authenticate(cancelSignal, executor, new BiometricPrompt.AuthenticationCallback() {
                @Override
                public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                    JSObject ret = new JSObject();
                    ret.put("authenticated", true);
                    ret.put("biometryType", "fingerprint");
                    call.resolve(ret);
                }

                @Override
                public void onAuthenticationError(int errorCode, CharSequence errString) {
                    String msg = errString != null ? errString.toString() : "Fingerprint authentication error";
                    call.reject(msg, "AUTH_ERROR_" + errorCode);
                }

                @Override
                public void onAuthenticationFailed() {
                    // System keeps sensor active until retry limit or cancellation.
                }
            });
        } catch (Exception e) {
            call.reject("Fingerprint prompt failed: " + e.getMessage(), "PROMPT_FAILED");
        }
    }

    @SuppressWarnings("deprecation")
    private void authenticateWithLegacyFingerprintManager(Activity activity, PluginCall call) {
        try {
            FingerprintManager fm = activity.getSystemService(FingerprintManager.class);
            if (fm == null) {
                call.reject("FingerprintManager unavailable", "FINGERPRINT_UNAVAILABLE");
                return;
            }
            CancellationSignal cancelSignal = new CancellationSignal();
            fm.authenticate(null, cancelSignal, 0, new FingerprintManager.AuthenticationCallback() {
                @Override
                public void onAuthenticationSucceeded(FingerprintManager.AuthenticationResult result) {
                    JSObject ret = new JSObject();
                    ret.put("authenticated", true);
                    ret.put("biometryType", "fingerprint");
                    call.resolve(ret);
                }

                @Override
                public void onAuthenticationError(int errorCode, CharSequence errString) {
                    String msg = errString != null ? errString.toString() : "Fingerprint authentication error";
                    call.reject(msg, "AUTH_ERROR_" + errorCode);
                }

                @Override
                public void onAuthenticationFailed() {
                    // Allow retry until system lockout.
                }
            }, null);
        } catch (Exception e) {
            call.reject("Legacy fingerprint auth failed: " + e.getMessage(), "AUTH_FAILED");
        }
    }
}
