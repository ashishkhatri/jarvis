package app.jarvis.phone;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.os.Bundle;
import android.util.Base64;
import android.util.Log;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/**
 * Tap the mic (widget or Quick Settings tile) and talk. For the length of the conversation the
 * phone is a hands-free room: the same engine as the rooms hears you, thinks, and streams his
 * answer back sentence by sentence, so he starts speaking before the whole answer is ready, and
 * listens for a follow-up afterwards.
 */
public class TalkActivity extends Activity {
    private static final String TAG = "JarvisTalk";
    private static final int RATE = 16000;
    private static final int CHUNK = 1600;   // 100 ms of mic per read

    private TextView status, heard, reply;
    private Button action;
    private volatile boolean active;
    private volatile int playing;             // clips playing or waiting: the mic is held back meanwhile
    private volatile int cut;                 // bumped when he's interrupted: stop the clip now
    private volatile HttpURLConnection events;
    private volatile AudioTrack track;
    private final LinkedBlockingQueue<byte[]> mic = new LinkedBlockingQueue<>();
    private final LinkedBlockingQueue<JSONObject> audio = new LinkedBlockingQueue<>();
    private Api api;
    private String ROOM;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (!new Prefs(this).ready()) {
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
            return;
        }
        api = new Api(this);
        ROOM = "/api/room/" + new Prefs(this).room();
        float dp = getResources().getDisplayMetrics().density;
        int pad = (int) (20 * dp);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);
        root.setMinimumWidth((int) (300 * dp));

        status = new TextView(this);
        status.setTextSize(22);
        status.setGravity(Gravity.CENTER_HORIZONTAL);
        root.addView(status);

        heard = new TextView(this);
        heard.setPadding(0, pad / 2, 0, 0);
        heard.setAlpha(0.7f);
        root.addView(heard);

        reply = new TextView(this);
        reply.setTextSize(17);
        reply.setPadding(0, pad / 2, 0, pad / 2);
        root.addView(reply);

        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.END);
        action = new Button(this);
        action.setOnClickListener(v -> onAction());
        Button open = new Button(this);
        open.setText("Open");
        open.setOnClickListener(v -> {
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
        });
        Button close = new Button(this);
        close.setText("Close");
        close.setOnClickListener(v -> finish());
        row.addView(action);
        row.addView(open);
        row.addView(close);
        root.addView(row);
        setContentView(root, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));

        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            begin();
        } else {
            status.setText("Jarvis needs the microphone");
            action.setText("Talk again");
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 1);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) begin();
        else status.setText("Microphone permission is off. Turn it on in Settings → Apps → Jarvis.");
    }

    @Override
    protected void onStop() {
        super.onStop();
        end();
        if (!isChangingConfigurations()) finish();
    }

    private void ui(Runnable r) { runOnUiThread(r); }

    private void onAction() {
        if (!active) {
            begin();
            return;
        }
        // Mid-conversation: cut him off and listen, like saying "Hey Jarvis" over him.
        new Thread(() -> {
            try {
                api.post(ROOM + "/interrupt", "application/json", "{}".getBytes(StandardCharsets.UTF_8));
            } catch (Exception e) {
                Log.w(TAG, "interrupt failed: " + e);
            }
        }, "jarvis-interrupt").start();
    }

    /** Join as the phone's room, start the mic, and ask him to listen. */
    private void begin() {
        if (active) return;
        active = true;
        mic.clear();
        audio.clear();
        playing = 0;
        heard.setText("");
        reply.setText("");
        status.setText("Connecting…");
        action.setText("Interrupt");
        new Thread(this::readEvents, "jarvis-events").start();
        new Thread(this::record, "jarvis-mic").start();
        new Thread(this::upload, "jarvis-upload").start();
        new Thread(this::play, "jarvis-play").start();
    }

    /** The conversation is over (or the screen closed): stop everything. */
    private void end() {
        active = false;
        cut++;
        HttpURLConnection c = events;
        events = null;
        if (c != null) new Thread(c::disconnect, "jarvis-close").start();
        ui(() -> action.setText("Talk again"));
    }

    // -- what the server says ----------------------------------------------------------
    private void readEvents() {
        boolean asked = false, listened = false;
        try {
            HttpURLConnection c = api.stream(ROOM + "/events");
            events = c;
            try (BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8))) {
                String line;
                while (active && (line = r.readLine()) != null) {
                    if (!line.startsWith("data: ")) continue;
                    JSONObject e = new JSONObject(line.substring(6));
                    switch (e.optString("type")) {
                        case "state": {
                            String s = e.optString("state");
                            if (s.equals("loading")) {
                                ui(() -> status.setText("Getting ready…"));
                            } else if (s.equals("idle") && !asked) {
                                asked = true;   // ready: listen without the wake word
                                JSONObject res = api.post(ROOM + "/listen", "application/json",
                                        "{}".getBytes(StandardCharsets.UTF_8));
                                if (!res.optBoolean("listening")) ui(() -> status.setText("Jarvis is busy, try again"));
                            } else if (s.equals("idle") && listened) {
                                waitForAudio();  // he's done and stopped listening
                                ui(() -> status.setText(heard.getText().length() == 0 ? "I didn't hear anything" : "Jarvis"));
                                end();
                            } else if (s.equals("listening")) {
                                listened = true;
                                ui(() -> status.setText("Listening…"));
                            } else if (s.equals("thinking")) {
                                ui(() -> status.setText("Thinking…"));
                            } else if (s.equals("speaking")) {
                                ui(() -> status.setText("Jarvis"));
                            }
                            break;
                        }
                        case "heard": {
                            String h = e.optString("text");
                            ui(() -> { heard.setText("You: " + h); reply.setText(""); });
                            break;
                        }
                        case "reply": {
                            String rep = e.optString("text");
                            ui(() -> reply.setText(rep));
                            break;
                        }
                        case "audio":
                            playing++;
                            audio.put(e);
                            break;
                        case "stop":
                            audio.clear();
                            playing = 0;
                            cut++;
                            break;
                        case "error": {
                            String msg = e.optString("text");
                            ui(() -> status.setText(msg));
                            break;
                        }
                        default:
                            break;
                    }
                }
            }
        } catch (Exception e) {
            if (active) {
                String msg = e.getMessage() == null ? e.toString() : e.getMessage();
                ui(() -> status.setText("Couldn't reach Jarvis: " + msg));
            }
        } finally {
            if (active) end();
        }
    }

    private void waitForAudio() {
        for (int i = 0; i < 600 && playing > 0 && active; i++) {
            try { Thread.sleep(100); } catch (InterruptedException e) { return; }
        }
    }

    // -- the mic, streamed to the room -------------------------------------------------
    @SuppressWarnings("MissingPermission")
    private void record() {
        int min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord rec = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(min, CHUNK * 2 * 4));
        if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
            rec.release();
            ui(() -> status.setText("Couldn't open the microphone"));
            return;
        }
        byte[] buf = new byte[CHUNK * 2];
        rec.startRecording();
        try {
            while (active) {
                int n = rec.read(buf, 0, buf.length);
                if (n <= 0) break;
                // While he speaks, don't send his own voice back to him.
                if (playing == 0) mic.offer(Arrays.copyOf(buf, n));
            }
        } finally {
            rec.stop();
            rec.release();
        }
    }

    private void upload() {
        ByteArrayOutputStream batch = new ByteArrayOutputStream();
        while (active) {
            try {
                byte[] first = mic.poll(500, TimeUnit.MILLISECONDS);
                if (first == null) continue;
                batch.reset();
                batch.write(first);
                byte[] more;
                while ((more = mic.poll()) != null) batch.write(more);   // catch up in one request
                api.post(ROOM + "/audio", "application/octet-stream", batch.toByteArray());
            } catch (Api.HttpError e) {
                if (e.status == 410) return;   // the room closed
                Log.w(TAG, "mic upload failed: " + e);
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                Log.w(TAG, "mic upload failed: " + e);
            }
        }
    }

    // -- his voice, played as the sentences arrive -------------------------------------
    private void play() {
        try {
            while (active) {
                JSONObject e = audio.poll(500, TimeUnit.MILLISECONDS);
                if (e == null) continue;
                try {
                    playWav(Base64.decode(e.optString("wav"), Base64.DEFAULT));
                } finally {
                    playing = Math.max(0, playing - 1);
                    try {
                        api.post(ROOM + "/played", "application/json",
                                new JSONObject().put("id", e.optInt("id")).toString().getBytes(StandardCharsets.UTF_8));
                    } catch (Exception ex) {
                        Log.w(TAG, "played report failed: " + ex);
                    }
                }
            }
        } catch (InterruptedException ignored) {
            // closing
        } finally {
            AudioTrack t = track;
            track = null;
            if (t != null) t.release();
        }
    }

    /** Write a WAV's samples to the speaker; returns once they've played (or he was cut off). */
    private void playWav(byte[] wav) {
        if (wav.length < 44) return;
        int myCut = cut;
        ByteBuffer b = ByteBuffer.wrap(wav).order(ByteOrder.LITTLE_ENDIAN);
        int rate = 0, channels = 1, offset = 12, dataStart = -1, dataLen = 0;
        while (offset + 8 <= wav.length) {
            String id = new String(wav, offset, 4, StandardCharsets.US_ASCII);
            int size = b.getInt(offset + 4);
            if (id.equals("fmt ")) {
                channels = b.getShort(offset + 10);
                rate = b.getInt(offset + 12);
            } else if (id.equals("data")) {
                dataStart = offset + 8;
                dataLen = Math.min(size, wav.length - dataStart);
                break;
            }
            offset += 8 + size + (size & 1);
        }
        if (rate <= 0 || dataStart < 0) return;
        AudioTrack t = track;
        if (t == null || t.getSampleRate() != rate || t.getChannelCount() != channels) {
            if (t != null) t.release();
            int mask = channels == 2 ? AudioFormat.CHANNEL_OUT_STEREO : AudioFormat.CHANNEL_OUT_MONO;
            t = new AudioTrack.Builder()
                    .setAudioAttributes(new AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_ASSISTANT)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
                    .setAudioFormat(new AudioFormat.Builder().setSampleRate(rate)
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT).setChannelMask(mask).build())
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .setBufferSizeInBytes(Math.max(AudioTrack.getMinBufferSize(rate, mask,
                            AudioFormat.ENCODING_PCM_16BIT), rate))
                    .build();
            track = t;
        }
        t.play();
        int written = 0;
        while (active && cut == myCut && written < dataLen) {
            int n = t.write(wav, dataStart + written, Math.min(8192, dataLen - written));
            if (n <= 0) break;
            written += n;
        }
        // write() returns once the samples are buffered; wait for them to be heard.
        long frames = written / (2L * channels);
        long ms = frames * 1000 / rate;
        long start = System.currentTimeMillis();
        while (active && cut == myCut && t.getPlaybackHeadPosition() < frames
                && System.currentTimeMillis() - start < ms + 1500) {
            try { Thread.sleep(20); } catch (InterruptedException e) { break; }
        }
        if (cut != myCut || !active) {
            t.pause();
            t.flush();   // interrupted: drop what's left
        }
        t.stop();        // the head position starts from 0 again for the next clip
    }
}
