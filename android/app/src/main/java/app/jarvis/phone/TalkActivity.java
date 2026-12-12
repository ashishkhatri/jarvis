package app.jarvis.phone;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.media.ToneGenerator;
import android.os.Bundle;
import android.util.Base64;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayDeque;

/**
 * Tap the mic (widget or Quick Settings tile): Jarvis listens, answers out loud, then listens for a
 * follow-up for a few seconds, like talking to him in a room.
 */
public class TalkActivity extends Activity {
    private static final int RATE = 16000;
    private static final int FRAME = 320;            // 20 ms
    private static final int FIRST_WAIT_MS = 8000;   // to start speaking after the beep
    private static final int FOLLOW_WAIT_MS = 5000;  // to start a follow-up after his answer
    private static final int END_SILENCE_MS = 1200;
    private static final int MAX_MS = 25000;

    private TextView status, heard, reply;
    private Button again;
    private volatile boolean active;
    private Thread worker;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (!new Prefs(this).ready()) {
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
            return;
        }
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);
        root.setMinimumWidth((int) (300 * getResources().getDisplayMetrics().density));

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
        again = new Button(this);
        again.setText("Talk again");
        again.setOnClickListener(v -> begin(FIRST_WAIT_MS));
        Button open = new Button(this);
        open.setText("Open");
        open.setOnClickListener(v -> {
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
        });
        Button close = new Button(this);
        close.setText("Close");
        close.setOnClickListener(v -> finish());
        row.addView(again);
        row.addView(open);
        row.addView(close);
        root.addView(row);
        setContentView(root, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            begin(FIRST_WAIT_MS);
        } else {
            status.setText("Jarvis needs the microphone");
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 1);
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) begin(FIRST_WAIT_MS);
        else status.setText("Microphone permission is off. Turn it on in Settings → Apps → Jarvis.");
    }

    @Override
    protected void onStop() {
        super.onStop();
        active = false;   // closed or switched away: stop listening
        if (!isChangingConfigurations()) finish();
    }

    private void begin(int waitMs) {
        if (worker != null && worker.isAlive()) return;
        active = true;
        again.setEnabled(false);
        worker = new Thread(() -> converse(waitMs), "jarvis-talk");
        worker.start();
    }

    private void ui(Runnable r) { runOnUiThread(r); }

    private void converse(int waitMs) {
        Api api = new Api(this);
        int wait = waitMs;
        try {
            while (active) {
                ui(() -> status.setText("Listening…"));
                beep();
                byte[] pcm = record(wait);
                if (!active) break;
                if (pcm == null) {
                    ui(() -> status.setText(heard.getText().length() == 0 ? "I didn't hear anything" : "Jarvis"));
                    break;
                }
                ui(() -> status.setText("Thinking…"));
                JSONObject r = api.voice(wav(pcm));
                String said = r.optString("heard"), answer = r.optString("reply");
                if (said.isEmpty()) {
                    ui(() -> status.setText("I didn't catch that"));
                    break;
                }
                ui(() -> {
                    status.setText("Jarvis");
                    heard.setText("You: " + said);
                    reply.setText(answer);
                });
                String audio = r.optString("audio", "");
                if (!audio.isEmpty() && !"null".equals(audio) && active) {
                    Speaker.playWav(this, Base64.decode(audio, Base64.DEFAULT));
                }
                wait = FOLLOW_WAIT_MS;   // then listen for a follow-up
            }
        } catch (Exception e) {
            String msg = e.getMessage() == null ? e.toString() : e.getMessage();
            ui(() -> status.setText("Couldn't reach Jarvis: " + msg));
        } finally {
            ui(() -> again.setEnabled(true));
        }
    }

    private void beep() {
        try {
            ToneGenerator t = new ToneGenerator(AudioManager.STREAM_MUSIC, 60);
            t.startTone(ToneGenerator.TONE_PROP_BEEP, 120);
            Thread.sleep(180);
            t.release();
        } catch (Exception ignored) {
            // no beep is fine
        }
    }

    /** Record until you stop talking. Returns 16 kHz mono PCM16, or null if nothing was said. */
    @SuppressWarnings("MissingPermission")
    private byte[] record(int waitMs) {
        int min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        AudioRecord rec = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(min, FRAME * 2 * 10));
        if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
            rec.release();
            return null;
        }
        short[] frame = new short[FRAME];
        ArrayDeque<short[]> preroll = new ArrayDeque<>();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        double noise = 0;
        int frames = 0, loud = 0, quiet = 0;
        boolean speaking = false;
        rec.startRecording();
        try {
            while (active) {
                int n = rec.read(frame, 0, FRAME);
                if (n <= 0) break;
                frames++;
                double level = rms(frame, n);
                if (frames <= 10) {                      // the first 200 ms: how loud is the room?
                    noise += level / 10;
                    continue;
                }
                double threshold = Math.max(noise * 2.5, 350);
                if (!speaking) {
                    preroll.addLast(frame.clone());
                    if (preroll.size() > 15) preroll.removeFirst();
                    loud = level > threshold ? loud + 1 : 0;
                    if (loud >= 3) {
                        speaking = true;
                        for (short[] f : preroll) write(out, f, f.length);
                    } else if (frames * 20 > waitMs) {
                        return null;
                    }
                } else {
                    write(out, frame, n);
                    quiet = level > threshold ? 0 : quiet + 1;
                    if (quiet * 20 >= END_SILENCE_MS || out.size() / 2 / (RATE / 1000) >= MAX_MS) break;
                }
            }
        } finally {
            rec.stop();
            rec.release();
        }
        return speaking && active ? out.toByteArray() : null;
    }

    private static double rms(short[] s, int n) {
        double sum = 0;
        for (int i = 0; i < n; i++) sum += (double) s[i] * s[i];
        return Math.sqrt(sum / Math.max(1, n));
    }

    private static void write(ByteArrayOutputStream out, short[] s, int n) {
        ByteBuffer b = ByteBuffer.allocate(n * 2).order(ByteOrder.LITTLE_ENDIAN);
        for (int i = 0; i < n; i++) b.putShort(s[i]);
        out.write(b.array(), 0, n * 2);
    }

    private static byte[] wav(byte[] pcm) {
        ByteBuffer h = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN);
        h.put("RIFF".getBytes()).putInt(36 + pcm.length).put("WAVE".getBytes());
        h.put("fmt ".getBytes()).putInt(16).putShort((short) 1).putShort((short) 1)
                .putInt(RATE).putInt(RATE * 2).putShort((short) 2).putShort((short) 16);
        h.put("data".getBytes()).putInt(pcm.length);
        byte[] out = new byte[44 + pcm.length];
        System.arraycopy(h.array(), 0, out, 0, 44);
        System.arraycopy(pcm, 0, out, 44, pcm.length);
        return out;
    }
}
