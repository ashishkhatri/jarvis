package app.jarvis.phone;

import android.content.Context;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;

/** Calls to your Jarvis server. Signs in again by itself if the session has run out. */
final class Api {
    static final String COOKIE = "jarvis_session";

    static final class HttpError extends IOException {
        final int status;
        HttpError(int status, String message) { super(message); this.status = status; }
    }

    private final Prefs prefs;

    Api(Context c) { prefs = new Prefs(c); }

    /** Sign in with the saved password; stores the session token. */
    void login() throws IOException {
        HttpURLConnection c = open("/api/login", "POST");
        c.setRequestProperty("Content-Type", "application/json");
        byte[] body;
        try {
            body = new JSONObject().put("password", prefs.password()).toString().getBytes(StandardCharsets.UTF_8);
        } catch (org.json.JSONException e) {
            throw new IOException(e);
        }
        c.setDoOutput(true);
        try (OutputStream out = c.getOutputStream()) { out.write(body); }
        int status = c.getResponseCode();
        if (status != 200) {
            String msg = errorText(c);
            throw new HttpError(status, msg.isEmpty() ? "Sign-in failed (" + status + ")" : msg);
        }
        String token = "";
        for (Map.Entry<String, List<String>> h : c.getHeaderFields().entrySet()) {
            if (h.getKey() == null || !h.getKey().equalsIgnoreCase("Set-Cookie")) continue;
            for (String v : h.getValue()) {
                if (v.startsWith(COOKIE + "=")) token = v.substring(COOKIE.length() + 1).split(";", 2)[0];
            }
        }
        c.disconnect();
        if (token.isEmpty()) throw new IOException("The server didn't return a session.");
        prefs.session(token);
    }

    JSONObject get(String path) throws IOException {
        return json(send(path, "GET", null, null, true));
    }

    /** Fetch where pushes come from (your ntfy server and topic) and save it. */
    void fetchSetup() throws IOException {
        JSONObject s = get("/api/phone");
        prefs.push(s.optString("ntfy_url"), s.optString("ntfy_topic"), s.optString("ntfy_token"), s.optString("name"));
    }

    /** GET a file (signs in again if needed). */
    byte[] bytes(String path) throws IOException {
        return send(path, "GET", null, null, true);
    }

    /** POST raw bytes (the mic) or JSON; returns the parsed reply, {} if empty. */
    JSONObject post(String path, String type, byte[] body) throws IOException {
        byte[] data = send(path, "POST", type, body, true);
        return data.length == 0 ? new JSONObject() : json(data);
    }

    /** An open, signed-in connection, for a stream the caller reads itself (signs in again on 401). */
    HttpURLConnection stream(String path) throws IOException {
        for (int attempt = 0; ; attempt++) {
            HttpURLConnection c = open(path, "GET");
            c.setRequestProperty("Cookie", COOKIE + "=" + prefs.session());
            c.setRequestProperty("Accept", "text/event-stream");
            c.setReadTimeout(60_000);   // the server pings every 15 s
            int status = c.getResponseCode();
            if (status == 200) return c;
            c.disconnect();
            if (status == 401 && attempt == 0 && !prefs.password().isEmpty()) {
                login();
                continue;
            }
            throw new HttpError(status, "Error " + status);
        }
    }

    private byte[] send(String path, String method, String type, byte[] body, boolean retry) throws IOException {
        HttpURLConnection c = open(path, method);
        c.setRequestProperty("Cookie", COOKIE + "=" + prefs.session());
        c.setReadTimeout(120_000);
        if (body != null) {
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", type);
            c.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = c.getOutputStream()) { out.write(body); }
        }
        int status = c.getResponseCode();
        if (status == 401 && retry && !prefs.password().isEmpty()) {
            c.disconnect();
            login();
            return send(path, method, type, body, false);
        }
        if (status >= 400) {
            String msg = errorText(c);
            throw new HttpError(status, msg.isEmpty() ? "Error " + status : msg);
        }
        if (status == 204) {
            c.disconnect();
            return new byte[0];
        }
        try (InputStream in = c.getInputStream()) {
            return readAll(in);
        } finally {
            c.disconnect();
        }
    }

    private HttpURLConnection open(String path, String method) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(prefs.jarvisUrl() + path).openConnection();
        c.setRequestMethod(method);
        c.setConnectTimeout(10_000);
        c.setReadTimeout(30_000);
        c.setRequestProperty("User-Agent", "JarvisPhone");
        return c;
    }

    private static JSONObject json(byte[] data) throws IOException {
        try {
            return new JSONObject(new String(data, StandardCharsets.UTF_8));
        } catch (org.json.JSONException e) {
            throw new IOException("The server sent something unexpected.");
        }
    }

    private static String errorText(HttpURLConnection c) {
        try (InputStream in = c.getErrorStream()) {
            if (in == null) return "";
            return new JSONObject(new String(readAll(in), StandardCharsets.UTF_8)).optString("error");
        } catch (Exception e) {
            return "";
        }
    }

    static byte[] readAll(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
        return out.toByteArray();
    }
}
