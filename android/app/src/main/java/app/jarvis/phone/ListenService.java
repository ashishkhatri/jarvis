package app.jarvis.phone;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.IBinder;
import android.util.Log;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;

/**
 * Always listening for "Hey Jarvis", on the phone itself; nothing leaves the phone until it hears
 * it. Then the conversation runs right here (screen off or locked too), like a room. Steps aside
 * whenever another app needs the mic, and while the talk screen is open.
 */
public class ListenService extends Service implements Conversation.Listener {
    private static final String TAG = "JarvisListen";
    private static final String CHANNEL = "listening";
    private static final int ID = 2;
    private static final String STOP = "app.jarvis.phone.STOP_LISTENING";
    private static final String INTERRUPT = "app.jarvis.phone.INTERRUPT";

    private static volatile boolean held;   // the talk screen has the mic
    private volatile boolean running;
    private volatile Conversation talk;
    private volatile String line = "Listening for “Hey Jarvis”";
    private Thread loop;

    static void start(Context c) {
        Prefs p = new Prefs(c);
        if (!p.ready() || !p.listening()) return;
        if (c.checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) return;
        try {
            c.startForegroundService(new Intent(c, ListenService.class));
        } catch (Exception e) {
            Log.w(TAG, "couldn't start listening: " + e);   // e.g. not allowed from the background
        }
    }

    static void stop(Context c) {
        c.stopService(new Intent(c, ListenService.class));
    }

    static void holdOff(boolean on) { held = on; }

    static void channel(Context c) {
        NotificationChannel ch = new NotificationChannel(CHANNEL, "Listening for Hey Jarvis", NotificationManager.IMPORTANCE_LOW);
        ch.setDescription("Shown while Jarvis listens for his name, and during a conversation.");
        ch.setShowBadge(false);
        c.getSystemService(NotificationManager.class).createNotificationChannel(ch);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && STOP.equals(intent.getAction())) {
            new Prefs(this).listening(false);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (intent != null && INTERRUPT.equals(intent.getAction())) {
            Conversation t = talk;
            if (t != null) t.interrupt();
            return START_STICKY;
        }
        channel(this);
        try {
            startForeground(ID, notice(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE);
        } catch (Exception e) {
            Log.w(TAG, "Android wouldn't let the mic start: " + e);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (loop == null || !loop.isAlive()) {
            running = true;
            loop = new Thread(this::run, "jarvis-listen");
            loop.start();
        }
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        running = false;
        Conversation t = talk;
        if (t != null) t.stop();
        if (loop != null) loop.interrupt();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }

    private Notification notice() {
        Notification.Builder b = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_mic)
                .setContentTitle("Jarvis")
                .setContentText(line)
                .setStyle(new Notification.BigTextStyle().bigText(line))
                .setOngoing(true)
                .setContentIntent(PushService.openApp(this, null, 30));
        if (talk != null) {
            b.addAction(new Notification.Action.Builder(null, "Interrupt", PendingIntent.getService(this, 31,
                    new Intent(this, ListenService.class).setAction(INTERRUPT), PendingIntent.FLAG_IMMUTABLE)).build());
        }
        b.addAction(new Notification.Action.Builder(null, "Stop listening", PendingIntent.getService(this, 32,
                new Intent(this, ListenService.class).setAction(STOP), PendingIntent.FLAG_IMMUTABLE)).build());
        return b.build();
    }

    private void show(String text) {
        line = text;
        getSystemService(NotificationManager.class).notify(ID, notice());
    }

    private void run() {
        WakeWord ww = null;
        try {
            show("Getting “Hey Jarvis” ready…");
            ww = load();
            float threshold = new Prefs(this).wakeThreshold();
            show("Listening for “Hey Jarvis”");
            short[] frame = new short[WakeWord.FRAME];
            while (running) {
                if (!micFree()) {
                    Thread.sleep(500);
                    continue;
                }
                AudioRecord rec = open();
                if (rec == null) {
                    Thread.sleep(2000);
                    continue;
                }
                boolean woke = false;
                try {
                    rec.startRecording();
                    while (running && micFree()) {
                        int got = 0;
                        while (got < frame.length) {
                            int n = rec.read(frame, got, frame.length - got);
                            if (n <= 0) break;
                            got += n;
                        }
                        if (got < frame.length) break;
                        if (ww.process(frame) >= threshold) {
                            woke = true;
                            break;
                        }
                    }
                } finally {
                    rec.stop();
                    rec.release();   // let go of the mic before the conversation opens it
                }
                if (woke) {
                    Log.i(TAG, "wake word");
                    converse();
                    ww.reset();
                }
            }
        } catch (InterruptedException ignored) {
            // stopping
        } catch (Exception e) {
            Log.w(TAG, "listening stopped: " + e);
            show("Stopped listening: " + (e.getMessage() == null ? e.toString() : e.getMessage()));
        } finally {
            if (ww != null) ww.close();
        }
    }

    /** Hold back while the talk screen is open or you're on a call. */
    private boolean micFree() {
        if (held || talk != null) return false;
        int mode = getSystemService(AudioManager.class).getMode();
        return mode != AudioManager.MODE_IN_CALL && mode != AudioManager.MODE_IN_COMMUNICATION
                && mode != AudioManager.MODE_RINGTONE;
    }

    @SuppressWarnings("MissingPermission")
    private AudioRecord open() {
        int min = AudioRecord.getMinBufferSize(16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord rec = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, 16000,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(min, WakeWord.FRAME * 2 * 4));
        if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
            rec.release();
            return null;
        }
        return rec;
    }

    private void converse() throws InterruptedException {
        Conversation t = new Conversation(this, this);
        talk = t;
        show("Listening…");
        t.start();
        while (running && t.active()) Thread.sleep(200);
        t.stop();
        talk = null;
        show("Listening for “Hey Jarvis”");
    }

    /** The three model files, downloaded once from your Jarvis server (the ones the rooms use). */
    private WakeWord load() throws Exception {
        Prefs prefs = new Prefs(this);
        File dir = new File(getFilesDir(), "wake");
        String[] names = prefs.wakeFiles().split("\\|");
        boolean have = names.length == 3;
        for (String n : names) have = have && new File(dir, n).isFile();
        if (!have) {
            Api api = new Api(this);
            JSONObject info = api.get("/api/phone/wakeword");
            JSONObject files = info.getJSONObject("files");
            names = new String[]{files.getString("mel"), files.getString("embedding"), files.getString("wake")};
            //noinspection ResultOfMethodCallIgnored
            dir.mkdirs();
            for (String n : names) {
                byte[] data = api.bytes("/api/phone/wakeword/" + n);
                try (FileOutputStream out = new FileOutputStream(new File(dir, n))) { out.write(data); }
            }
            prefs.wake(String.join("|", names), (float) info.optDouble("threshold", 0.5));
        }
        return new WakeWord(dir, names[0], names[1], names[2]);
    }

    // -- Conversation.Listener: the notification shows how it's going ----------------
    @Override public void status(String text) { show(text); }
    @Override public void heard(String text) { show("You: " + text); }
    @Override public void reply(String text) { show(text); }
    @Override public void finished() { }
}
