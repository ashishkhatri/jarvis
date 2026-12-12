package app.jarvis.phone;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.widget.RemoteViews;

import org.json.JSONObject;

/** Home-screen widget: what's next (tap to open Jarvis) and a mic button (tap to talk). */
public class NextWidget extends AppWidgetProvider {

    @Override
    public void onUpdate(Context c, AppWidgetManager mgr, int[] ids) {
        PendingResult pending = goAsync();
        new Thread(() -> {
            try {
                update(c, mgr, ids);
            } finally {
                pending.finish();
            }
        }, "jarvis-widget").start();
    }

    /** Refresh every Jarvis widget on the home screen (off the main thread). */
    static void refresh(Context c) {
        Context app = c.getApplicationContext();
        AppWidgetManager mgr = AppWidgetManager.getInstance(app);
        int[] ids = mgr.getAppWidgetIds(new ComponentName(app, NextWidget.class));
        if (ids.length == 0) return;
        new Thread(() -> update(app, mgr, ids), "jarvis-widget").start();
    }

    private static void update(Context c, AppWidgetManager mgr, int[] ids) {
        String when = "Jarvis", what = "Tap the mic to talk";
        if (new Prefs(c).ready()) {
            try {
                JSONObject n = new Api(c).get("/api/phone/next");
                if (!n.optString("what").isEmpty()) {
                    when = "Next · " + n.optString("when");
                    what = n.optString("what");
                } else {
                    when = "Jarvis";
                    what = "Nothing else coming up";
                }
            } catch (Exception e) {
                when = "Jarvis";
                what = "Can't reach Jarvis right now";
            }
        } else {
            what = "Open the app to connect";
        }
        RemoteViews v = new RemoteViews(c.getPackageName(), R.layout.widget_next);
        v.setTextViewText(R.id.widget_when, when);
        v.setTextViewText(R.id.widget_what, what);
        Intent talk = new Intent(c, TalkActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        v.setOnClickPendingIntent(R.id.widget_mic, PendingIntent.getActivity(c, 10, talk,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
        v.setOnClickPendingIntent(R.id.widget_text, PushService.openApp(c, null, 11));
        mgr.updateAppWidget(ids, v);
    }
}
