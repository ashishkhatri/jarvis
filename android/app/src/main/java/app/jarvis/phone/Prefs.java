package app.jarvis.phone;

import android.content.Context;
import android.content.SharedPreferences;

/** Everything the app remembers: your Jarvis server, the sign-in, and where pushes come from. */
final class Prefs {
    private final SharedPreferences p;

    Prefs(Context c) {
        p = c.getApplicationContext().getSharedPreferences("jarvis", Context.MODE_PRIVATE);
    }

    String jarvisUrl() { return p.getString("jarvis_url", ""); }
    String password() { return p.getString("password", ""); }
    String session() { return p.getString("session", ""); }
    String ntfyUrl() { return p.getString("ntfy_url", ""); }
    String ntfyTopic() { return p.getString("ntfy_topic", ""); }
    String ntfyToken() { return p.getString("ntfy_token", ""); }
    String lastId() { return p.getString("last_id", ""); }
    String name() { return p.getString("name", ""); }
    /** This phone's own room name, so two phones don't take over each other's conversation. */
    String room() {
        String r = p.getString("room", "");
        if (r.isEmpty()) {
            r = "phone-" + Long.toHexString(new java.security.SecureRandom().nextLong() & 0xffffffffL);
            p.edit().putString("room", r).apply();
        }
        return r;
    }
    boolean listening() { return p.getBoolean("listening", false); }
    void listening(boolean on) { p.edit().putBoolean("listening", on).apply(); }
    float wakeThreshold() { return p.getFloat("wake_threshold", 0.5f); }
    String wakeFiles() { return p.getString("wake_files", ""); }   // "mel|embedding|wake" file names
    void wake(String files, float threshold) {
        p.edit().putString("wake_files", files).putFloat("wake_threshold", threshold).apply();
    }

    boolean askedBattery() { return p.getBoolean("asked_battery", false); }

    boolean ready() { return !jarvisUrl().isEmpty() && !session().isEmpty(); }
    boolean pushReady() { return ready() && !ntfyUrl().isEmpty() && !ntfyTopic().isEmpty(); }

    void server(String url, String password) {
        p.edit().putString("jarvis_url", url).putString("password", password).apply();
    }
    void session(String token) { p.edit().putString("session", token).apply(); }
    void push(String url, String topic, String token, String name) {
        p.edit().putString("ntfy_url", url).putString("ntfy_topic", topic)
                .putString("ntfy_token", token).putString("name", name).apply();
    }
    void lastId(String id) { p.edit().putString("last_id", id).apply(); }
    void askedBattery(boolean v) { p.edit().putBoolean("asked_battery", v).apply(); }
    void clear() { p.edit().clear().apply(); }
}
