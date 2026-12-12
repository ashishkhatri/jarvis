package app.jarvis.phone;

import android.app.NotificationManager;
import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** Plays Jarvis's voice (a WAV from the server), or the phone's own voice if there's no clip. */
final class Speaker {
    private static final AudioAttributes SPEECH = new AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_ASSISTANT)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build();

    private Speaker() {}

    /** Speak out loud only when the ringer is on, Do Not Disturb is off and you're not on a call. */
    static boolean allowedNow(Context c) {
        AudioManager am = c.getSystemService(AudioManager.class);
        NotificationManager nm = c.getSystemService(NotificationManager.class);
        if (am.getRingerMode() != AudioManager.RINGER_MODE_NORMAL) return false;
        if (nm.getCurrentInterruptionFilter() != NotificationManager.INTERRUPTION_FILTER_ALL) return false;
        int mode = am.getMode();
        return mode != AudioManager.MODE_IN_CALL && mode != AudioManager.MODE_IN_COMMUNICATION
                && mode != AudioManager.MODE_RINGTONE;
    }

    /** Play WAV bytes and wait until done (call off the main thread). */
    static void playWav(Context c, byte[] wav) throws IOException {
        File f = new File(c.getCacheDir(), "speak-" + System.nanoTime() + ".wav");
        try (FileOutputStream out = new FileOutputStream(f)) { out.write(wav); }
        try {
            playFile(c, f);
        } finally {
            //noinspection ResultOfMethodCallIgnored
            f.delete();
        }
    }

    static void playFile(Context c, File f) throws IOException {
        AudioManager am = c.getSystemService(AudioManager.class);
        AudioFocusRequest focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(SPEECH).build();
        am.requestAudioFocus(focus);
        MediaPlayer mp = new MediaPlayer();
        CountDownLatch done = new CountDownLatch(1);
        try {
            mp.setAudioAttributes(SPEECH);
            mp.setDataSource(f.getAbsolutePath());
            mp.setOnCompletionListener(p -> done.countDown());
            mp.setOnErrorListener((p, what, extra) -> { done.countDown(); return true; });
            mp.prepare();
            mp.start();
            done.await(Math.max(5000, mp.getDuration() + 3000L), TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } finally {
            mp.release();
            am.abandonAudioFocusRequest(focus);
        }
    }

    /** The phone's built-in voice, for a message that came without Jarvis's clip. */
    static void sayText(Context c, String text) {
        CountDownLatch ready = new CountDownLatch(1);
        CountDownLatch done = new CountDownLatch(1);
        final int[] status = {TextToSpeech.ERROR};
        TextToSpeech tts = new TextToSpeech(c.getApplicationContext(), s -> { status[0] = s; ready.countDown(); });
        try {
            if (!ready.await(5, TimeUnit.SECONDS) || status[0] != TextToSpeech.SUCCESS) return;
            tts.setLanguage(Locale.UK);
            tts.setAudioAttributes(SPEECH);
            tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                @Override public void onStart(String id) {}
                @Override public void onDone(String id) { done.countDown(); }
                @Override public void onError(String id) { done.countDown(); }
            });
            tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "jarvis");
            done.await(60, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        } finally {
            tts.shutdown();
        }
    }
}
