package app.jarvis.phone;

import java.io.File;
import java.nio.FloatBuffer;
import java.nio.file.Files;
import java.util.ArrayDeque;
import java.util.Collections;

import ai.onnxruntime.OnnxTensor;
import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtException;
import ai.onnxruntime.OrtSession;

/**
 * "Hey Jarvis" on the phone itself: openWakeWord's three models (melspectrogram, speech
 * embedding, wake word), the same files the rooms use, run the same way openWakeWord streams them.
 * Feed 80 ms frames (1280 samples at 16 kHz); returns the wake-word score for each.
 */
final class WakeWord implements AutoCloseable {
    static final int FRAME = 1280;
    private static final int LOOKBACK = 480;      // 160 * 3 extra samples of context for the melspectrogram
    private static final int MEL_WINDOW = 76;     // mel frames per embedding
    private static final int EMBEDDINGS = 16;     // embeddings per wake-word prediction
    private static final int WARMUP = 5;          // like openWakeWord, ignore the first few predictions

    private final OrtEnvironment env = OrtEnvironment.getEnvironment();
    private final OrtSession mel, embed, wake;
    private final String melIn, embedIn, wakeIn;
    private final float[] raw = new float[FRAME + LOOKBACK];
    private final ArrayDeque<float[]> mels = new ArrayDeque<>();
    private final ArrayDeque<float[]> embeddings = new ArrayDeque<>();
    private int seen;

    WakeWord(File folder, String melFile, String embedFile, String wakeFile) throws Exception {
        OrtSession.SessionOptions opts = new OrtSession.SessionOptions();
        opts.setIntraOpNumThreads(1);   // small models: one core keeps battery use down
        mel = env.createSession(Files.readAllBytes(new File(folder, melFile).toPath()), opts);
        embed = env.createSession(Files.readAllBytes(new File(folder, embedFile).toPath()), opts);
        wake = env.createSession(Files.readAllBytes(new File(folder, wakeFile).toPath()), opts);
        melIn = mel.getInputNames().iterator().next();
        embedIn = embed.getInputNames().iterator().next();
        wakeIn = wake.getInputNames().iterator().next();
        reset();
    }

    void reset() {
        java.util.Arrays.fill(raw, 0f);
        mels.clear();
        embeddings.clear();
        for (int i = 0; i < MEL_WINDOW; i++) {
            float[] ones = new float[32];
            java.util.Arrays.fill(ones, 1f);   // openWakeWord starts its mel buffer at ones
            mels.add(ones);
        }
        for (int i = 0; i < EMBEDDINGS; i++) embeddings.add(new float[96]);
        seen = 0;
    }

    /** One 80 ms frame of 16-bit audio in; the wake-word score (0..1) out. */
    float process(short[] frame) throws OrtException {
        System.arraycopy(raw, FRAME, raw, 0, LOOKBACK);
        for (int i = 0; i < FRAME; i++) raw[LOOKBACK + i] = frame[i];   // int16 values as floats, unscaled

        // melspectrogram of the new audio (plus look-back) -> frames x 32, then x/10 + 2
        try (OnnxTensor t = OnnxTensor.createTensor(env, FloatBuffer.wrap(raw), new long[]{1, raw.length});
             OrtSession.Result r = mel.run(Collections.singletonMap(melIn, t))) {
            float[][] frames = squeezeMel(r.get(0).getValue());
            for (float[] f : frames) {
                for (int j = 0; j < f.length; j++) f[j] = f[j] / 10f + 2f;
                mels.add(f);
                if (mels.size() > MEL_WINDOW) mels.removeFirst();
            }
        }

        // embedding of the latest 76 mel frames -> 96 values
        FloatBuffer window = FloatBuffer.allocate(MEL_WINDOW * 32);
        for (float[] f : mels) window.put(f);
        window.rewind();
        try (OnnxTensor t = OnnxTensor.createTensor(env, window, new long[]{1, MEL_WINDOW, 32, 1});
             OrtSession.Result r = embed.run(Collections.singletonMap(embedIn, t))) {
            embeddings.add(flatten(r.get(0).getValue()));
            if (embeddings.size() > EMBEDDINGS) embeddings.removeFirst();
        }

        // wake-word score from the latest 16 embeddings
        FloatBuffer feats = FloatBuffer.allocate(EMBEDDINGS * 96);
        for (float[] e : embeddings) feats.put(e);
        feats.rewind();
        float score;
        try (OnnxTensor t = OnnxTensor.createTensor(env, feats, new long[]{1, EMBEDDINGS, 96});
             OrtSession.Result r = wake.run(Collections.singletonMap(wakeIn, t))) {
            score = flatten(r.get(0).getValue())[0];
        }
        return ++seen <= WARMUP ? 0f : score;
    }

    /** The melspectrogram model's output is [1, 1, frames, 32] (sometimes without the leading dims). */
    private static float[][] squeezeMel(Object v) {
        while (v instanceof Object[] && ((Object[]) v).length == 1 && ((Object[]) v)[0] instanceof Object[]) {
            v = ((Object[]) v)[0];   // [1][1][T][32] -> [T][32]
        }
        return (float[][]) v;
    }

    private static float[] flatten(Object v) {
        while (v instanceof Object[]) v = ((Object[]) v)[0];
        return (float[]) v;
    }

    @Override
    public void close() {
        try { mel.close(); } catch (Exception ignored) { }
        try { embed.close(); } catch (Exception ignored) { }
        try { wake.close(); } catch (Exception ignored) { }
    }
}
