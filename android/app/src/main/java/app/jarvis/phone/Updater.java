package app.jarvis.phone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInstaller;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Keeps the app up to date from the GitHub releases that build it. Checks a few times a day,
 * downloads a newer build and installs it. Android asks you to confirm the first time; after
 * that, an app updating itself is normally allowed to do it quietly.
 */
final class Updater {
    private static final String TAG = "JarvisUpdate";
    private static final String CHANNEL = "updates";
    private static final long EVERY_MS = 6 * 3600_000L;
    private static final int NOTICE = 4;
    private static volatile boolean busy;

    private Updater() {}

    static int installedBuild(Context c) {
        try {
            return (int) c.getPackageManager().getPackageInfo(c.getPackageName(), 0).getLongVersionCode();
        } catch (Exception e) {
            return 0;
        }
    }

    /** Check now if forced, otherwise at most every 6 hours. Runs in the background. */
    static void check(Context c, boolean force) { check(c, force, null); }

    /** As above; done (if given) hears how it went, in a few words. */
    static void check(Context c, boolean force, java.util.function.Consumer<String> done) {
        Context app = c.getApplicationContext();
        SharedPreferences p = app.getSharedPreferences("jarvis", Context.MODE_PRIVATE);
        long now = System.currentTimeMillis();
        if (BuildConfig.UPDATE_REPO.isEmpty() || busy) {
            if (done != null) done.accept(busy ? "Already checking" : "Updates aren't set up for this build");
            return;
        }
        if (!force && now - p.getLong("update_checked", 0) < EVERY_MS) return;
        p.edit().putLong("update_checked", now).apply();
        busy = true;
        new Thread(() -> {
            String said;
            try {
                said = run(app);
            } catch (Exception e) {
                Log.w(TAG, "update check failed: " + e);
                said = "Couldn't check for updates";
            }
            try {
                if (done != null) done.accept(said);
            } finally {
                busy = false;
            }
        }, "jarvis-update").start();
    }

    private static String run(Context c) throws Exception {
        JSONObject latest = new JSONObject(new String(get("https://api.github.com/repos/"
                + BuildConfig.UPDATE_REPO + "/releases/latest"), "UTF-8"));
        String tag = latest.optString("tag_name");          // "android-12"
        if (!tag.startsWith("android-")) return "No app builds found";
        int build = Integer.parseInt(tag.substring("android-".length()));
        if (build <= installedBuild(c)) return "Up to date (build " + installedBuild(c) + ")";
        String url = null;
        JSONArray assets = latest.optJSONArray("assets");
        for (int i = 0; assets != null && i < assets.length(); i++) {
            JSONObject a = assets.getJSONObject(i);
            if (a.optString("name").endsWith(".apk")) url = a.optString("browser_download_url");
        }
        if (url == null) return "Build " + build + " has no app file yet";
        Log.i(TAG, "build " + build + " available; downloading");
        File apk = new File(c.getCacheDir(), "update.apk");
        try (OutputStream out = new FileOutputStream(apk)) { out.write(get(url)); }
        install(c, apk, build);
        return "Installing build " + build + "…";
    }

    private static byte[] get(String url) throws Exception {
        for (int hop = 0; hop < 5; hop++) {   // GitHub downloads redirect to another host
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(15_000);
            c.setReadTimeout(60_000);
            c.setRequestProperty("User-Agent", "JarvisPhone");
            c.setRequestProperty("Accept", url.contains("api.github.com") ? "application/vnd.github+json" : "*/*");
            c.setInstanceFollowRedirects(false);
            int code = c.getResponseCode();
            if (code >= 300 && code < 400) {
                url = c.getHeaderField("Location");
                c.disconnect();
                continue;
            }
            if (code != 200) throw new java.io.IOException("GitHub answered " + code);
            try (InputStream in = c.getInputStream()) {
                return Api.readAll(in);
            } finally {
                c.disconnect();
            }
        }
        throw new java.io.IOException("too many redirects");
    }

    private static void install(Context c, File apk, int build) throws Exception {
        PackageInstaller pi = c.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(
                PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(c.getPackageName());
        params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
        int id = pi.createSession(params);
        try (PackageInstaller.Session s = pi.openSession(id)) {
            try (InputStream in = new FileInputStream(apk);
                 OutputStream out = s.openWrite("jarvis.apk", 0, apk.length())) {
                byte[] buf = new byte[65536];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                s.fsync(out);
            }
            Intent result = new Intent(c, Result.class).putExtra("build", build);
            PendingIntent pending = PendingIntent.getBroadcast(c, id, result,
                    PendingIntent.FLAG_MUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
            s.commit(pending.getIntentSender());
        }
    }

    private static void notify(Context c, String title, String text, PendingIntent tap) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel(CHANNEL, "App updates", NotificationManager.IMPORTANCE_DEFAULT));
        nm.notify(NOTICE, new Notification.Builder(c, CHANNEL)
                .setSmallIcon(R.drawable.ic_mic)
                .setContentTitle(title)
                .setContentText(text)
                .setAutoCancel(true)
                .setContentIntent(tap)
                .build());
    }

    /** Android's answer to an install: done, or it needs you to confirm. */
    public static class Result extends BroadcastReceiver {
        @Override
        public void onReceive(Context c, Intent intent) {
            int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
            int build = intent.getIntExtra("build", 0);
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent.class);
                if (confirm == null) return;
                confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                Updater.notify(c, "Jarvis update ready", "Build " + build + ". Tap to install.",
                        PendingIntent.getActivity(c, 40, confirm, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
            } else if (status != PackageInstaller.STATUS_SUCCESS) {
                String msg = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
                Log.w(TAG, "update failed: " + status + " " + msg);
                Updater.notify(c, "Jarvis update didn't install", msg == null ? "Try again from Settings." : msg,
                        PushService.openApp(c, null, 41));
            }
            // success: Android restarts the app on the new build
        }
    }
}
