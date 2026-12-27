package app.jarvis.phone;

import android.app.Notification;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.net.Uri;
import android.os.IBinder;
import android.os.PowerManager;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Keeps a connection open to your ntfy server (the same one Jarvis pushes to), shows each message
 * as a notification, and speaks reminders out loud straight away unless the phone is on silent.
 */
public class PushService extends Service {
    private static final String TAG = "JarvisPush";
    static final String CH_CONNECTION = "connection";
    static final String CH_REMINDERS = "reminders";
    static final String CH_APPROVALS = "approvals";
    private static final int ONGOING_ID = 1;
    private static final long MISSED_MS = 120_000;   // older than this when it arrives: don't speak it

    private volatile boolean running;
    private volatile HttpURLConnection current;
    private volatile String state = "Connecting…";   // what the notification says right now
    private Thread loop;

    static void start(Context c) {
        if (new Prefs(c).pushReady()) c.startForegroundService(new Intent(c, PushService.class));
    }

    static void stop(Context c) {
        c.stopService(new Intent(c, PushService.class));
    }

    static void channels(Context c) {
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        NotificationChannel conn = new NotificationChannel(CH_CONNECTION, "Connection", NotificationManager.IMPORTANCE_MIN);
        conn.setDescription("Shown while Jarvis is connected for reminders. You can hide this one.");
        conn.setShowBadge(false);
        NotificationChannel rem = new NotificationChannel(CH_REMINDERS, "Reminders", NotificationManager.IMPORTANCE_HIGH);
        rem.setDescription("Reminders and announcements. Jarvis speaks them himself, so this has no sound.");
        rem.setSound(null, null);
        rem.enableVibration(true);
        NotificationChannel ok = new NotificationChannel(CH_APPROVALS, "Approvals", NotificationManager.IMPORTANCE_HIGH);
        ok.setDescription("When Jarvis needs your OK for something.");
        nm.createNotificationChannel(conn);
        nm.createNotificationChannel(rem);
        nm.createNotificationChannel(ok);
    }

    @Override
    public void onCreate() {
        super.onCreate();
        channels(this);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        // Started again while already running (every time the app opens): keep showing the real state.
        startForeground(ONGOING_ID, ongoing(state), ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        if (!new Prefs(this).pushReady()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        if (loop == null || !loop.isAlive()) {
            running = true;
            loop = new Thread(this::run, "jarvis-push");
            loop.start();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        HttpURLConnection c = current;
        if (c != null) c.disconnect();
        if (loop != null) loop.interrupt();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }

    private Notification ongoing(String text) {
        return new Notification.Builder(this, CH_CONNECTION)
                .setSmallIcon(R.drawable.ic_mic)
                .setContentTitle("Jarvis")
                .setContentText(text)
                .setOngoing(true)
                .setContentIntent(openApp(this, null, 0))
                .build();
    }

    private void status(String text) {
        state = text;
        getSystemService(NotificationManager.class).notify(ONGOING_ID, ongoing(text));
    }

    private void run() {
        long backoff = 2000;
        while (running) {
            Prefs prefs = new Prefs(this);
            try {
                String since = prefs.lastId();
                URL url = new URL(prefs.ntfyUrl() + "/" + prefs.ntfyTopic() + "/json"
                        + (since.isEmpty() ? "" : "?since=" + since));
                HttpURLConnection c = (HttpURLConnection) url.openConnection();
                current = c;
                c.setConnectTimeout(15_000);
                c.setReadTimeout(100_000);   // ntfy sends a keepalive every 45 s
                c.setRequestProperty("User-Agent", "JarvisPhone");
                if (!prefs.ntfyToken().isEmpty()) c.setRequestProperty("Authorization", "Bearer " + prefs.ntfyToken());
                int code = c.getResponseCode();
                if (code != 200) throw new java.io.IOException("ntfy answered " + code);
                status("Connected for reminders");
                backoff = 2000;
                NextWidget.refresh(this);
                try (InputStream in = c.getInputStream();
                     BufferedReader r = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
                    String line;
                    while (running && (line = r.readLine()) != null) {
                        if (line.isEmpty()) continue;
                        JSONObject m = new JSONObject(line);
                        if (!"message".equals(m.optString("event"))) continue;
                        prefs.lastId(m.optString("id"));
                        handle(m);
                    }
                }
            } catch (Exception e) {
                if (!running) break;
                Log.w(TAG, "connection dropped: " + e);
                status("Reconnecting…");
            } finally {
                HttpURLConnection c = current;
                if (c != null) c.disconnect();
                current = null;
            }
            try {
                Thread.sleep(backoff);
            } catch (InterruptedException e) {
                break;
            }
            backoff = Math.min(backoff * 2, 60_000);
        }
    }

    private void handle(JSONObject m) {
        PowerManager.WakeLock wl = getSystemService(PowerManager.class)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis:speak");
        wl.acquire(90_000);
        try {
            String title = m.optString("title", "Jarvis");
            String text = m.optString("message", "");
            String click = m.optString("click", "");
            boolean reminder = hasTag(m, "bell") || hasTag(m, "door");   // spoken aloud: reminders and the doorbell
            boolean fresh = System.currentTimeMillis() - m.optLong("time", 0) * 1000 < MISSED_MS;
            boolean speak = reminder && fresh && Speaker.allowedNow(this);

            // Already spoken: a tap just opens Jarvis. Not spoken: a tap opens it and plays it.
            String open = speak && click.contains("#hear=") ? click.substring(0, click.indexOf('#')) : click;
            int id = m.optString("id", text).hashCode();
            // A picture (the doorbell snapshot) shows in the notification; other attachments are voice clips.
            JSONObject pic = m.optJSONObject("attachment");
            Bitmap picture = null;
            if (pic != null && pic.optString("type", "").startsWith("image/")) {
                byte[] img = download(pic.optString("url"));
                if (img != null) picture = BitmapFactory.decodeByteArray(img, 0, img.length);
            }
            Notification n = new Notification.Builder(this, reminder ? CH_REMINDERS : CH_APPROVALS)
                    .setSmallIcon(R.drawable.ic_mic)
                    .setContentTitle(title)
                    .setContentText(text)
                    .setLargeIcon(picture)
                    .setStyle(picture != null
                            ? new Notification.BigPictureStyle().bigPicture(picture).setSummaryText(text)
                            : new Notification.BigTextStyle().bigText(text))
                    .setAutoCancel(true)
                    .setWhen(m.optLong("time", System.currentTimeMillis() / 1000) * 1000)
                    .setShowWhen(true)
                    .setContentIntent(openApp(this, open, id))
                    .build();
            getSystemService(NotificationManager.class).notify(id, n);

            if (speak && picture != null) {
                // The attachment is the picture; Jarvis's voice clip is linked from the tap (#hear=<clip>).
                byte[] wav = null;
                if (click.contains("#hear=")) {
                    try {
                        String cid = click.substring(click.indexOf("#hear=") + 6);
                        wav = new Api(this).bytes("/api/clips/" + Uri.encode(cid) + "/audio");
                    } catch (Exception e) {
                        Log.w(TAG, "couldn't fetch Jarvis's voice for the picture: " + e);
                    }
                }
                if (wav != null && wav.length > 44) Speaker.playWav(this, wav);
                else Speaker.sayText(this, text);
            } else if (speak) {
                JSONObject att = m.optJSONObject("attachment");
                byte[] wav = att != null ? download(att.optString("url")) : null;
                if (wav != null && wav.length > 44) Speaker.playWav(this, wav);
                else Speaker.sayText(this, text);
            }
            NextWidget.refresh(this);
        } catch (Exception e) {
            Log.w(TAG, "couldn't handle a message: " + e);
        } finally {
            if (wl.isHeld()) wl.release();
        }
    }

    private byte[] download(String url) {
        if (url == null || url.isEmpty()) return null;
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(10_000);
            c.setReadTimeout(20_000);
            String token = new Prefs(this).ntfyToken();
            if (!token.isEmpty()) c.setRequestProperty("Authorization", "Bearer " + token);
            if (c.getResponseCode() != 200) return null;
            try (InputStream in = c.getInputStream()) {
                return Api.readAll(in);
            } finally {
                c.disconnect();
            }
        } catch (Exception e) {
            Log.w(TAG, "couldn't fetch the voice clip: " + e);
            return null;
        }
    }

    private static boolean hasTag(JSONObject m, String tag) {
        JSONArray tags = m.optJSONArray("tags");
        if (tags == null) return false;
        for (int i = 0; i < tags.length(); i++) if (tag.equals(tags.optString(i))) return true;
        return false;
    }

    /** Opens the app at a link from Jarvis (or its home page). */
    static PendingIntent openApp(Context c, String link, int requestCode) {
        if (link != null && link.startsWith("geo:")) {   // directions: the phone's maps app
            Intent maps = new Intent(Intent.ACTION_VIEW, Uri.parse(link));
            maps.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            return PendingIntent.getActivity(c, requestCode, maps,
                    PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        }
        Intent i = new Intent(c, MainActivity.class);
        i.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        if (link != null && !link.isEmpty()) {
            i.setAction(Intent.ACTION_VIEW);
            i.setData(Uri.parse(link));
        }
        return PendingIntent.getActivity(c, requestCode, i,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }
}
