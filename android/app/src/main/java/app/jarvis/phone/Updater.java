package app.jarvis.phone;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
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
import java.util.function.Consumer;

/**
 * App updates from the GitHub releases that build it. The app checks when you open it and asks
 * before installing anything; Android may also ask you to confirm the install itself.
 */
final class Updater {
    private static final String TAG = "JarvisUpdate";
    private static final String CHANNEL = "updates";
    private static final int NOTICE = 4;

    static final class Release {
        final int build;
        final String url;
        Release(int build, String url) { this.build = build; this.url = url; }
    }

    private Updater() {}

    static int installedBuild(Context c) {
        try {
            return (int) c.getPackageManager().getPackageInfo(c.getPackageName(), 0).getLongVersionCode();
        } catch (Exception e) {
            return 0;
        }
    }

    /** The newest build on GitHub, or null if updates aren't set up. Call off the main thread. */
    static Release latest() throws Exception {
        if (BuildConfig.UPDATE_REPO.isEmpty()) return null;
        JSONObject latest = new JSONObject(new String(get("https://api.github.com/repos/"
                + BuildConfig.UPDATE_REPO + "/releases/latest"), "UTF-8"));
        String tag = latest.optString("tag_name");          // "android-12"
        if (!tag.startsWith("android-")) return null;
        JSONArray assets = latest.optJSONArray("assets");
        for (int i = 0; assets != null && i < assets.length(); i++) {
            JSONObject a = assets.getJSONObject(i);
            if (a.optString("name").endsWith(".apk")) {
                return new Release(Integer.parseInt(tag.substring("android-".length())), a.optString("browser_download_url"));
            }
        }
        return null;
    }

    /** Download a build and hand it to Android's installer. done hears how it went. */
    static void install(Context c, Release r, Consumer<String> done) {
        Context app = c.getApplicationContext();
        new Thread(() -> {
            try {
                File apk = new File(app.getCacheDir(), "update.apk");
                try (OutputStream out = new FileOutputStream(apk)) { out.write(get(r.url)); }
                commit(app, apk, r.build);
                done.accept("Installing build " + r.build + "…");
            } catch (Exception e) {
                Log.w(TAG, "update failed: " + e);
                done.accept("Couldn't download the update");
            }
        }, "jarvis-update").start();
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

    private static void commit(Context c, File apk, int build) throws Exception {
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

    /** Android's answer to an install: done, or it wants you to confirm. */
    public static class Result extends BroadcastReceiver {
        @Override
        public void onReceive(Context c, Intent intent) {
            int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
            int build = intent.getIntExtra("build", 0);
            if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent.class);
                if (confirm == null) return;
                confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                try {
                    c.startActivity(confirm);   // the app is open: show Android's confirm screen now
                } catch (Exception e) {
                    Updater.notify(c, "Jarvis update ready", "Build " + build + ". Tap to install.",
                            PendingIntent.getActivity(c, 40, confirm, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
                }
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
