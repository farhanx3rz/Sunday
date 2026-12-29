package com.sunday.mobile;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageManager;
import android.media.AudioManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.os.VibratorManager;
import android.service.quicksettings.TileService;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import androidx.core.app.NotificationCompat;
import androidx.core.content.ContextCompat;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.Locale;
import java.util.Set;

@CapacitorPlugin(
    name = "SundayNative",
    permissions = {
        @Permission(alias = "notifications", strings = { Manifest.permission.POST_NOTIFICATIONS }),
        @Permission(alias = "camera", strings = { Manifest.permission.CAMERA }),
        @Permission(alias = "microphone", strings = { Manifest.permission.RECORD_AUDIO })
    }
)
public class SundayNativePlugin extends Plugin {
    public static final String WIDGET_PREFS = "sunday_widget_prefs";
    private static final String CHANNEL_ID = "sunday_alerts";
    private static final Object PENDING_LOCK = new Object();
    private static SundayNativePlugin activeInstance;
    private static JSObject pendingIntentPayload;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final Set<Integer> mutedStreams = new HashSet<>();
    private final Runnable unmuteRunnable = this::unmuteBeepStreamsNow;
    private SpeechRecognizer speechRecognizer;
    private boolean speechActive = false;
    private int speechSessionId = 0;
    private boolean speechRetried = false;
    private Intent lastSpeechIntent = null;

    @Override
    public void load() {
        super.load();
        activeInstance = this;
    }

    public static void deliverIntentPayload(JSObject payload) {
        if (payload == null) return;
        SundayNativePlugin inst;
        synchronized (PENDING_LOCK) {
            pendingIntentPayload = payload;
            inst = activeInstance;
        }
        if (inst != null) {
            if (payload.has("share")) {
                inst.notifyListeners("sharedContent", payload, true);
            }
            if (payload.has("action")) {
                inst.notifyListeners("deepLinkAction", payload, true);
            }
            if (payload.has("pairUrl")) {
                inst.notifyListeners("pairPayload", payload, true);
            }
        }
    }

    @PluginMethod
    public void getPendingIntent(PluginCall call) {
        JSObject copy = null;
        synchronized (PENDING_LOCK) {
            if (pendingIntentPayload != null) {
                copy = pendingIntentPayload;
                pendingIntentPayload = null;
            }
        }
        JSObject ret = new JSObject();
        ret.put("pending", copy);
        call.resolve(ret);
    }

    @PluginMethod
    public void requestNotificationPermission(PluginCall call) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            JSObject ret = new JSObject();
            ret.put("granted", true);
            call.resolve(ret);
            return;
        }
        if (getPermissionState("notifications") == PermissionState.GRANTED) {
            JSObject ret = new JSObject();
            ret.put("granted", true);
            call.resolve(ret);
            return;
        }
        requestPermissionForAlias("notifications", call, "notificationsPermissionCallback");
    }

    @PermissionCallback
    private void notificationsPermissionCallback(PluginCall call) {
        boolean granted = getPermissionState("notifications") == PermissionState.GRANTED;
        JSObject ret = new JSObject();
        ret.put("granted", granted);
        call.resolve(ret);
    }

    @PluginMethod
    public void requestCameraPermission(PluginCall call) {
        if (getPermissionState("camera") == PermissionState.GRANTED) {
            JSObject ret = new JSObject();
            ret.put("granted", true);
            call.resolve(ret);
            return;
        }
        requestPermissionForAlias("camera", call, "cameraPermissionCallback");
    }

    @PermissionCallback
    private void cameraPermissionCallback(PluginCall call) {
        boolean granted = getPermissionState("camera") == PermissionState.GRANTED;
        JSObject ret = new JSObject();
        ret.put("granted", granted);
        call.resolve(ret);
    }

    @PluginMethod
    public void showLocalNotification(PluginCall call) {
        Context ctx = getContext();
        if (ctx == null) {
            call.reject("Context unavailable");
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
                && ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            call.reject("Notification permission not granted");
            return;
        }

        String title = call.getString("title", "Sunday Update");
        String body = call.getString("body", "");
        int id = call.getInt("id", (int) (System.currentTimeMillis() & 0x7fffffff));

        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null) {
            call.reject("NotificationManager unavailable");
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL_ID,
                    "Sunday Alerts",
                    NotificationManager.IMPORTANCE_HIGH
            );
            channel.setDescription("Task updates and Permission Broker approval alerts");
            nm.createNotificationChannel(channel);
        }

        Intent launchIntent = new Intent(ctx, MainActivity.class);
        launchIntent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pi = PendingIntent.getActivity(ctx, id, launchIntent, flags);

        NotificationCompat.Builder builder = new NotificationCompat.Builder(ctx, CHANNEL_ID)
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .setAutoCancel(true)
                .setContentIntent(pi);

        nm.notify(id, builder.build());
        call.resolve();
    }

    @PluginMethod
    @SuppressWarnings("deprecation")
    public void haptic(PluginCall call) {
        Context ctx = getContext();
        if (ctx == null) {
            call.resolve();
            return;
        }
        String style = call.getString("style", "light");
        Vibrator vibrator = null;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            VibratorManager vm = (VibratorManager) ctx.getSystemService(Context.VIBRATOR_MANAGER_SERVICE);
            if (vm != null) {
                vibrator = vm.getDefaultVibrator();
            }
        } else {
            vibrator = (Vibrator) ctx.getSystemService(Context.VIBRATOR_SERVICE);
        }
        if (vibrator == null || !vibrator.hasVibrator()) {
            call.resolve();
            return;
        }

        long durationMs = 15L;
        int amplitude = 90;
        if ("medium".equals(style) || "success".equals(style)) {
            durationMs = 24L;
            amplitude = 140;
        } else if ("heavy".equals(style) || "warning".equals(style) || "error".equals(style)) {
            durationMs = 42L;
            amplitude = 210;
        }

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                vibrator.vibrate(VibrationEffect.createOneShot(durationMs, amplitude));
            } else {
                vibrator.vibrate(durationMs);
            }
        } catch (Exception ignored) {
            // Ignore haptic failure on restricted devices
        }
        call.resolve();
    }

    @PluginMethod
    public void updateWidgetState(PluginCall call) {
        Context ctx = getContext();
        if (ctx == null) {
            call.resolve();
            return;
        }
        String mode = call.getString("mode", "local");
        String offlineLock = call.getString("offlineLock", "unlocked");
        String activeProvider = call.getString("activeProvider", "ollama");
        int pendingApprovals = call.getInt("pendingApprovals", 0);

        SharedPreferences prefs = ctx.getSharedPreferences(WIDGET_PREFS, Context.MODE_PRIVATE);
        prefs.edit()
                .putString("mode", mode)
                .putString("offlineLock", offlineLock)
                .putString("activeProvider", activeProvider)
                .putInt("pendingApprovals", pendingApprovals)
                .apply();

        SundayWidgetProvider.refreshAllWidgets(ctx);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            try {
                TileService.requestListeningState(
                        ctx,
                        new ComponentName(ctx, SundayQuickTileService.class)
                );
            } catch (Exception ignored) {
                // Ignore if tile is not pinned
            }
        }
        call.resolve();
    }

    @PluginMethod
    public void isSpeechRecognitionAvailable(PluginCall call) {
        Context ctx = getContext();
        boolean available = ctx != null && SpeechRecognizer.isRecognitionAvailable(ctx);
        JSObject ret = new JSObject();
        ret.put("available", available);
        call.resolve(ret);
    }

    @PluginMethod
    public void startSpeechRecognition(PluginCall call) {
        if (getPermissionState("microphone") != PermissionState.GRANTED) {
            requestPermissionForAlias("microphone", call, "microphonePermissionCallback");
            return;
        }
        beginSpeechRecognition(call);
    }

    @PermissionCallback
    private void microphonePermissionCallback(PluginCall call) {
        if (getPermissionState("microphone") != PermissionState.GRANTED) {
            call.reject("Microphone permission denied");
            return;
        }
        beginSpeechRecognition(call);
    }

    private void beginSpeechRecognition(PluginCall call) {
        Context ctx = getContext();
        if (ctx == null || getActivity() == null) {
            call.reject("Android activity unavailable");
            return;
        }
        if (!SpeechRecognizer.isRecognitionAvailable(ctx)) {
            call.reject("Android speech recognition service unavailable");
            return;
        }
        String rawLang = call.getString("language", "");
        final String resolvedLang;
        if (rawLang == null || rawLang.trim().isEmpty()) {
            resolvedLang = Locale.getDefault().toLanguageTag();
        } else if ("en".equalsIgnoreCase(rawLang.trim())) {
            resolvedLang = "en-US";
        } else {
            resolvedLang = rawLang.trim();
        }

        getActivity().runOnUiThread(() -> {
            final int session = ++speechSessionId;
            speechRetried = false;
            try {
                if (speechRecognizer == null) {
                    speechRecognizer = SpeechRecognizer.createSpeechRecognizer(ctx);
                } else if (speechActive) {
                    try {
                        speechRecognizer.cancel();
                    } catch (Exception ignored) {
                        // ignore
                    }
                    speechActive = false;
                }
                speechRecognizer.setRecognitionListener(new RecognitionListener() {
                    @Override
                    public void onReadyForSpeech(Bundle params) {
                        if (session != speechSessionId) return;
                        JSObject data = new JSObject();
                        data.put("listening", true);
                        notifyListeners("speechState", data);
                    }

                    @Override
                    public void onBeginningOfSpeech() {
                        // no-op
                    }

                    @Override
                    public void onRmsChanged(float rmsdB) {
                        if (session != speechSessionId) return;
                        float level = Math.max(0.08f, Math.min(1.0f, (rmsdB + 2.0f) / 12.0f));
                        JSObject data = new JSObject();
                        data.put("level", level);
                        notifyListeners("speechRms", data);
                    }

                    @Override
                    public void onBufferReceived(byte[] buffer) {
                        // no-op
                    }

                    @Override
                    public void onEndOfSpeech() {
                        if (session != speechSessionId) return;
                        JSObject data = new JSObject();
                        data.put("listening", false);
                        notifyListeners("speechState", data);
                    }

                    @Override
                    public void onError(int error) {
                        if (session != speechSessionId) return;
                        if (error == SpeechRecognizer.ERROR_RECOGNIZER_BUSY
                                && !speechRetried
                                && lastSpeechIntent != null) {
                            speechRetried = true;
                            try {
                                speechRecognizer.cancel();
                            } catch (Exception ignored) {
                                // ignore
                            }
                            mainHandler.postDelayed(() -> {
                                if (session == speechSessionId && speechRecognizer != null) {
                                    speechActive = true;
                                    speechRecognizer.startListening(lastSpeechIntent);
                                }
                            }, 220L);
                            return;
                        }
                        speechActive = false;
                        scheduleUnmuteBeepStreams(450L);
                        if (error == SpeechRecognizer.ERROR_CLIENT) {
                            return;
                        }
                        JSObject err = new JSObject();
                        err.put("code", error);
                        err.put("message", mapSpeechError(error));
                        notifyListeners("speechError", err);

                        JSObject state = new JSObject();
                        state.put("listening", false);
                        notifyListeners("speechState", state);
                    }

                    @Override
                    public void onResults(Bundle results) {
                        if (session != speechSessionId) return;
                        speechActive = false;
                        scheduleUnmuteBeepStreams(450L);
                        String text = extractTopTranscript(results);
                        JSObject res = new JSObject();
                        res.put("text", text);
                        res.put("final", true);
                        notifyListeners("speechResult", res);

                        JSObject state = new JSObject();
                        state.put("listening", false);
                        notifyListeners("speechState", state);
                    }

                    @Override
                    public void onPartialResults(Bundle partialResults) {
                        if (session != speechSessionId) return;
                        String text = extractTopTranscript(partialResults);
                        if (!text.isEmpty()) {
                            JSObject res = new JSObject();
                            res.put("text", text);
                            notifyListeners("speechPartial", res);
                        }
                    }

                    @Override
                    public void onEvent(int eventType, Bundle params) {
                        // no-op
                    }
                });

                Intent intent = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
                intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
                intent.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
                intent.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1);
                intent.putExtra(RecognizerIntent.EXTRA_LANGUAGE, resolvedLang);
                intent.putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, ctx.getPackageName());
                lastSpeechIntent = intent;

                speechActive = true;
                muteBeepStreams(ctx);
                speechRecognizer.startListening(intent);

                JSObject ret = new JSObject();
                ret.put("started", true);
                call.resolve(ret);
            } catch (Exception e) {
                speechActive = false;
                unmuteBeepStreamsNow();
                call.reject("Failed to start speech recognition: " + e.getMessage(), e);
            }
        });
    }

    @PluginMethod
    public void stopSpeechRecognition(PluginCall call) {
        if (getActivity() == null) {
            JSObject ret = new JSObject();
            ret.put("stopped", true);
            call.resolve(ret);
            return;
        }
        getActivity().runOnUiThread(() -> {
            if (speechRecognizer != null && speechActive) {
                try {
                    speechRecognizer.stopListening();
                } catch (Exception ignored) {
                    // ignore
                }
                scheduleUnmuteBeepStreams(1200L);
            }
            JSObject ret = new JSObject();
            ret.put("stopped", true);
            call.resolve(ret);
        });
    }

    @PluginMethod
    public void cancelSpeechRecognition(PluginCall call) {
        if (getActivity() == null) {
            speechActive = false;
            JSObject ret = new JSObject();
            ret.put("cancelled", true);
            call.resolve(ret);
            return;
        }
        getActivity().runOnUiThread(() -> {
            speechSessionId++;
            speechActive = false;
            if (speechRecognizer != null) {
                try {
                    speechRecognizer.cancel();
                } catch (Exception ignored) {
                    // ignore
                }
            }
            scheduleUnmuteBeepStreams(250L);
            JSObject ret = new JSObject();
            ret.put("cancelled", true);
            call.resolve(ret);
        });
    }

    @PluginMethod
    public void setOrientation(PluginCall call) {
        String mode = call.getString("orientation", "auto");
        final int target;
        if ("landscape".equalsIgnoreCase(mode)) {
            target = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE;
        } else if ("portrait".equalsIgnoreCase(mode)) {
            target = ActivityInfo.SCREEN_ORIENTATION_PORTRAIT;
        } else {
            target = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED;
        }
        if (getActivity() != null) {
            getActivity().runOnUiThread(() -> getActivity().setRequestedOrientation(target));
        }
        JSObject ret = new JSObject();
        ret.put("orientation", mode);
        call.resolve(ret);
    }

    @Override
    protected void handleOnDestroy() {
        super.handleOnDestroy();
        if (getActivity() != null) {
            getActivity().runOnUiThread(this::destroySpeechRecognizer);
        } else {
            speechActive = false;
        }
    }

    private void destroySpeechRecognizer() {
        unmuteBeepStreamsNow();
        if (speechRecognizer != null) {
            try {
                speechRecognizer.cancel();
            } catch (Exception ignored) {
                // ignore
            }
            try {
                speechRecognizer.destroy();
            } catch (Exception ignored) {
                // ignore
            }
            speechRecognizer = null;
        }
    }

    private void muteBeepStreams(Context ctx) {
        mainHandler.removeCallbacks(unmuteRunnable);
        if (ctx != null) {
            AudioManager am = (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE);
            if (am != null) {
                int[] streams = new int[] {
                    AudioManager.STREAM_MUSIC,
                    AudioManager.STREAM_NOTIFICATION,
                    AudioManager.STREAM_SYSTEM
                };
                for (int stream : streams) {
                    if (mutedStreams.contains(stream)) continue;
                    try {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && am.isStreamMute(stream)) {
                            continue;
                        }
                        am.adjustStreamVolume(stream, AudioManager.ADJUST_MUTE, 0);
                        mutedStreams.add(stream);
                    } catch (Exception ignored) {
                        // Some devices restrict muting notification/system streams without DND access
                    }
                }
            }
        }
        mainHandler.postDelayed(unmuteRunnable, 25000L);
    }

    private void scheduleUnmuteBeepStreams(long delayMs) {
        mainHandler.removeCallbacks(unmuteRunnable);
        mainHandler.postDelayed(unmuteRunnable, delayMs);
    }

    private void unmuteBeepStreamsNow() {
        mainHandler.removeCallbacks(unmuteRunnable);
        if (mutedStreams.isEmpty()) return;
        Context ctx = getContext();
        if (ctx != null) {
            AudioManager am = (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE);
            if (am != null) {
                for (int stream : new HashSet<>(mutedStreams)) {
                    try {
                        am.adjustStreamVolume(stream, AudioManager.ADJUST_UNMUTE, 0);
                    } catch (Exception ignored) {
                        // ignore
                    }
                }
            }
        }
        mutedStreams.clear();
    }

    private static String extractTopTranscript(Bundle bundle) {
        if (bundle == null) return "";
        ArrayList<String> matches = bundle.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION);
        if (matches != null && !matches.isEmpty() && matches.get(0) != null) {
            return matches.get(0).trim();
        }
        return "";
    }

    private static String mapSpeechError(int error) {
        switch (error) {
            case SpeechRecognizer.ERROR_NO_MATCH:
            case SpeechRecognizer.ERROR_SPEECH_TIMEOUT:
                return "No speech detected";
            case SpeechRecognizer.ERROR_AUDIO:
                return "Microphone audio error";
            case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS:
                return "Microphone permission denied";
            case SpeechRecognizer.ERROR_NETWORK:
            case SpeechRecognizer.ERROR_NETWORK_TIMEOUT:
                return "Speech recognizer network error";
            case SpeechRecognizer.ERROR_RECOGNIZER_BUSY:
                return "Speech recognizer busy";
            case SpeechRecognizer.ERROR_SERVER:
                return "Speech recognizer service error";
            default:
                return "Speech recognition failed (" + error + ")";
        }
    }
}
