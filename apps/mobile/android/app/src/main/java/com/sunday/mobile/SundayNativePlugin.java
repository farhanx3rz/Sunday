package com.sunday.mobile;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.os.VibratorManager;
import android.service.quicksettings.TileService;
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

@CapacitorPlugin(
    name = "SundayNative",
    permissions = {
        @Permission(alias = "notifications", strings = { Manifest.permission.POST_NOTIFICATIONS }),
        @Permission(alias = "camera", strings = { Manifest.permission.CAMERA })
    }
)
public class SundayNativePlugin extends Plugin {
    public static final String WIDGET_PREFS = "sunday_widget_prefs";
    private static final String CHANNEL_ID = "sunday_alerts";
    private static final Object PENDING_LOCK = new Object();
    private static SundayNativePlugin activeInstance;
    private static JSObject pendingIntentPayload;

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
}
