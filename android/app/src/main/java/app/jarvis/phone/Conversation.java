package app.jarvis.phone;

import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.util.Base64;
import android.util.Log;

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
 * One conversation with Jarvis, through the same engine as the rooms: the phone joins as its own
 * hands-free room, asks him to listen (no wake word needed), streams the mic, and plays his answer
 * sentence by sentence as it arrives. Ends when he stops listening for a follow-up.
 */
final class Conversation {
    interface Listener {
        void status(String text);
        void heard(String text);
        void reply(String text);
        void finished();
    }

    private static final String TAG = "JarvisTalk";
    private static final int RATE = 16000;
    private static final int CHUNK = 1600;   // 100 ms of mic per read

    private final Context context;
    private final Listener out;
    private final Api api;
    private final String room;
    private volatile boolean active;
    private volatile boolean heardSomething;
    private volatile int playing;             // clips playing or waiting: the mic is held back meanwhile
    private volatile int cut;                 // bumped when he's interrupted: stop the clip now
    private volatile HttpURLConnection events;
    private volatile AudioTrack track;
    private final LinkedBlockingQueue<byte[]> mic = new LinkedBlockingQueue<>();
    private final LinkedBlockingQueue<JSONObject> audio = new LinkedBlockingQueue<>();

    Conversation(Context c, Listener listener) {
        context = c.getApplicationContext();
        out = listener;
        api = new Api(context);
        room = "/api/room/" + new Prefs(context).room();
    }

    boolean active() { return active; }

    void start() {
        if (active) return;
        active = true;
        heardSomething = false;
        mic.clear();
        audio.clear();
        playing = 0;
        out.status("Connecting…");
        new Thread(this::readEvents, "jarvis-events").start();
        new Thread(this::record, "jarvis-mic").start();
        new Thread(this::upload, "jarvis-upload").start();
        new Thread(this::play, "jarvis-play").start();
    }

    /** Cut him off mid-sentence and listen, like saying "Hey Jarvis" over him. */
    void interrupt() {
        if (!active) return;
        new Thread(() -> {
            try {
                api.post(room + "/interrupt", "application/json", "{}".getBytes(StandardCharsets.UTF_8));
            } catch (Exception e) {
                Log.w(TAG, "interrupt failed: " + e);
            }
        }, "jarvis-interrupt").start();
    }

    synchronized void stop() {
        if (!active) return;
        active = false;
        cut++;
        HttpURLConnection c = events;
        events = null;
        if (c != null) new Thread(c::disconnect, "jarvis-close").start();
        out.finished();
    }

    // -- what the server says ----------------------------------------------------------
    private void readEvents() {
        boolean asked = false, listened = false;
        try {
            HttpURLConnection c = api.stream(room + "/events");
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
                                out.status("Getting ready…");
                            } else if (s.equals("idle") && !asked) {
                                asked = true;   // ready: listen without the wake word
                                // Locked phone: the server won't take a spoken "yes" for approvals.
                                boolean locked = context.getSystemService(android.app.KeyguardManager.class)
                                        .isKeyguardLocked();
                                JSONObject res = api.post(room + "/listen", "application/json",
                                        new JSONObject().put("locked", locked).toString().getBytes(StandardCharsets.UTF_8));
                                if (!res.optBoolean("listening")) out.status("Jarvis is busy, try again");
                            } else if (s.equals("idle") && listened) {
                                waitForAudio();  // he's done and stopped listening
                                out.status(heardSomething ? "Jarvis" : "I didn't hear anything");
                                stop();
                            } else if (s.equals("listening")) {
                                if (!listened) buzz();   // "go ahead": silent, so the mic hears only you
                                listened = true;
                                out.status("Listening…");
                            } else if (s.equals("thinking")) {
                                out.status("Thinking…");
                            } else if (s.equals("speaking")) {
                                out.status("Jarvis");
                            }
                            break;
                        }
                        case "heard":
                            heardSomething = true;
                            out.heard(e.optString("text"));
                            break;
                        case "reply":
                            out.reply(e.optString("text"));
                            break;
                        case "audio":
                            playing++;
                            audio.put(e);
                            break;
                        case "stop":
                            audio.clear();
                            playing = 0;
                            cut++;
                            break;
                        case "error":
                            out.status(e.optString("text"));
                            break;
                        default:
                            break;
                    }
                }
            }
        } catch (Exception e) {
            if (active) out.status("Couldn't reach Jarvis: " + (e.getMessage() == null ? e.toString() : e.getMessage()));
        } finally {
            stop();
        }
    }

    private void buzz() {
        try {
            context.getSystemService(android.os.VibratorManager.class).getDefaultVibrator()
                    .vibrate(android.os.VibrationEffect.createPredefined(android.os.VibrationEffect.EFFECT_CLICK));
        } catch (Exception ignored) {
            // no buzz is fine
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
            out.status("Couldn't open the microphone");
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
                api.post(room + "/audio", "application/octet-stream", batch.toByteArray());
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
                        api.post(room + "/played", "application/json",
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
