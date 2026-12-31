package app.jarvis.phone;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.ComponentName;
import android.content.Context;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Checks from outside the house. Every ~15 minutes the phone asks Jarvis which addresses to test,
 * opens them over the cellular network (even while on home Wi-Fi, so the request really comes from
 * the internet), and tells Jarvis what happened; Jarvis passes it to Uptime Kuma.
 */
public class OutsideCheckJob extends JobService {
    private static final String TAG = "JarvisOutside";
    private static final int JOB_ID = 4711;
    private static final int MAX_BODY = 64 * 1024;

    /** Safe to call often: scheduling the same job again just keeps it. */
    static void schedule(Context c) {
        JobScheduler js = c.getSystemService(JobScheduler.class);
        if (js.getPendingJob(JOB_ID) != null) return;
        js.schedule(new JobInfo.Builder(JOB_ID, new ComponentName(c, OutsideCheckJob.class))
                .setPeriodic(TimeUnit.MINUTES.toMillis(15))
                .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                .setPersisted(true)
                .build());
    }

    @Override
    public boolean onStartJob(JobParameters params) {
        new Thread(() -> {
            try {
                runChecks(this);
            } catch (Exception e) {
                Log.w(TAG, "outside checks failed: " + e);
            }
            jobFinished(params, false);
        }, "jarvis-outside-checks").start();
        return true;
    }

    @Override
    public boolean onStopJob(JobParameters params) {
        return false;   // the next period runs them again
    }

    /** Runs every check now; returns a one-line summary per check (for the Settings button). */
    static String runChecks(Context c) throws Exception {
        Api api = new Api(c);
        JSONArray checks = api.get("/api/outside-checks").optJSONArray("checks");
        if (checks == null || checks.length() == 0) return "Jarvis has no outside checks set (OUTSIDE_CHECKS).";
        StringBuilder summary = new StringBuilder();

        ConnectivityManager cm = c.getSystemService(ConnectivityManager.class);
        final Network[] cell = {null};
        CountDownLatch ready = new CountDownLatch(1);
        ConnectivityManager.NetworkCallback cb = new ConnectivityManager.NetworkCallback() {
            @Override public void onAvailable(Network n) { cell[0] = n; ready.countDown(); }
            @Override public void onUnavailable() { ready.countDown(); }
        };
        cm.requestNetwork(new NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR)
                .build(), cb, 20_000);
        try {
            ready.await(25, TimeUnit.SECONDS);
            for (int i = 0; i < checks.length(); i++) {
                JSONObject check = checks.getJSONObject(i);
                JSONObject result = new JSONObject().put("name", check.optString("name"));
                if (cell[0] == null) {
                    result.put("skipped", true).put("detail", "no cellular data right now");
                } else {
                    probe(cell[0], check, result);
                }
                JSONObject told = api.post("/api/outside-checks/result", "application/json",
                        result.toString().getBytes(StandardCharsets.UTF_8));
                if (summary.length() > 0) summary.append("\n");
                summary.append(result.optString("name")).append(": ")
                        .append(result.optBoolean("skipped") ? "skipped" : result.optBoolean("ok") ? "up" : "DOWN")
                        .append(" (").append(result.optString("detail"))
                        .append(result.has("ms") ? ", " + result.optLong("ms") + " ms" : "")
                        .append(") \u2192 Jarvis: ").append(told.optString("result", "?"));
            }
        } finally {
            try { cm.unregisterNetworkCallback(cb); } catch (Exception ignored) { }
        }
        return summary.toString();
    }

    /** Open the address over cellular; up if it answers 2xx/3xx and has the expected text. */
    private static void probe(Network cell, JSONObject check, JSONObject result) throws Exception {
        long start = System.currentTimeMillis();
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) cell.openConnection(new URL(check.optString("url")));
            conn.setConnectTimeout(15_000);
            conn.setReadTimeout(15_000);
            conn.setRequestProperty("User-Agent", "JarvisPhone-outside-check");
            int status = conn.getResponseCode();
            InputStream in = status < 400 ? conn.getInputStream() : conn.getErrorStream();
            String body = in == null ? "" : read(in);
            long ms = System.currentTimeMillis() - start;
            String expect = check.optString("expect", "");
            boolean ok = status >= 200 && status < 400 && (expect.isEmpty() || body.contains(expect));
            result.put("ok", ok).put("ms", ms).put("detail", "HTTP " + status
                    + (ok || expect.isEmpty() || status >= 400 ? "" : ", but \u201c" + expect + "\u201d wasn't in the page"));
        } catch (Exception e) {
            result.put("ok", false).put("ms", System.currentTimeMillis() - start)
                    .put("detail", e.getClass().getSimpleName() + (e.getMessage() == null ? "" : ": " + e.getMessage()));
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static String read(InputStream in) throws Exception {
        try (InputStream s = in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while (out.size() < MAX_BODY && (n = s.read(buf)) > 0) out.write(buf, 0, n);
            return out.toString(StandardCharsets.UTF_8);
        }
    }
}
