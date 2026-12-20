package com.sunday.mobile;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.widget.RemoteViews;
import java.util.Locale;

public class SundayWidgetProvider extends AppWidgetProvider {

    @Override
    public void onUpdate(Context context, AppWidgetManager appWidgetManager, int[] appWidgetIds) {
        for (int appWidgetId : appWidgetIds) {
            updateAppWidget(context, appWidgetManager, appWidgetId);
        }
    }

    public static void refreshAllWidgets(Context context) {
        AppWidgetManager mgr = AppWidgetManager.getInstance(context);
        if (mgr == null) return;
        int[] ids = mgr.getAppWidgetIds(new ComponentName(context, SundayWidgetProvider.class));
        if (ids == null || ids.length == 0) return;
        for (int id : ids) {
            updateAppWidget(context, mgr, id);
        }
    }

    private static PendingIntent buildActionPendingIntent(Context context, String target, int requestCode) {
        Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse("sunday://action?target=" + target), context, MainActivity.class);
        intent.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_NEW_TASK);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        return PendingIntent.getActivity(context, requestCode, intent, flags);
    }

    private static void updateAppWidget(Context context, AppWidgetManager mgr, int appWidgetId) {
        SharedPreferences prefs = context.getSharedPreferences(SundayNativePlugin.WIDGET_PREFS, Context.MODE_PRIVATE);
        String mode = prefs.getString("mode", "local").toUpperCase(Locale.US);
        String lock = prefs.getString("offlineLock", "unlocked").toUpperCase(Locale.US);
        String provider = prefs.getString("activeProvider", "ollama");
        int approvals = prefs.getInt("pendingApprovals", 0);

        RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.widget_sunday);
        views.setTextViewText(R.id.widget_status, mode + " · " + lock);
        String subtitle = approvals > 0
                ? approvals + " pending approval" + (approvals > 1 ? "s" : "") + " · " + provider
                : "Active provider: " + provider;
        views.setTextViewText(R.id.widget_subtitle, subtitle);

        views.setOnClickPendingIntent(R.id.widget_btn_chat, buildActionPendingIntent(context, "chat", 101));
        views.setOnClickPendingIntent(R.id.widget_btn_voice, buildActionPendingIntent(context, "voice", 102));
        views.setOnClickPendingIntent(R.id.widget_btn_lock, buildActionPendingIntent(context, "offline-lock", 103));

        mgr.updateAppWidget(appWidgetId, views);
    }
}
