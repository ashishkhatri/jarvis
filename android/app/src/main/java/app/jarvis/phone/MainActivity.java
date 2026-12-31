package app.jarvis.phone;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.Settings;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/** Your Jarvis web app, full screen, signed in. Starts the reminder connection. */
public class MainActivity extends Activity {
    private WebView web;
    private Prefs prefs;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = new Prefs(this);
        if (!prefs.ready()) {
            startActivity(new Intent(this, SetupActivity.class));
            finish();
            return;
        }
        PushService.channels(this);
        askPermissions();
        PushService.start(this);
        NextWidget.refresh(this);

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setCookie(prefs.jarvisUrl(), Api.COOKIE + "=" + prefs.session() + "; Path=/");
        cookies.flush();

        web = new WebView(this);
        WebSettings ws = web.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setMediaPlaybackRequiresUserGesture(false);   // so a tapped reminder plays straight away
        ws.setUserAgentString(ws.getUserAgentString() + " JarvisPhone");
        web.setDownloadListener((url, agent, disposition, mime, length) -> download(url, disposition, mime));
        web.addJavascriptInterface(new Bridge(), "JarvisPhone");   // the phone's switches in Settings
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri u = req.getUrl();
                if (u.toString().startsWith(prefs.jarvisUrl())) return false;
                startActivity(new Intent(Intent.ACTION_VIEW, u));   // other sites open in the browser
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onPermissionRequest(PermissionRequest request) {
                runOnUiThread(() -> {
                    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                        request.grant(request.getResources());
                    } else {
                        request.deny();
                    }
                });
            }
        });
        Insets.fit(this, web);
        web.loadUrl(target(getIntent()));
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (web != null && intent.getData() != null) web.loadUrl(target(intent));
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) {
            PushService.start(this);     // in case Android stopped them
            ListenService.start(this);   // (the mic can only be started while the app is open)
            offerUpdate(false);          // every time the app is opened
            OutsideCheckJob.schedule(this);   // checks from outside the house (if Jarvis has any)
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    /** Called from the web app's Settings page, which only shows these inside the Android app. */
    final class Bridge {
        @JavascriptInterface
        public boolean listening() { return prefs.listening(); }

        @JavascriptInterface
        public void setListening(boolean on) {
            prefs.listening(on);
            runOnUiThread(() -> {
                if (!on) {
                    ListenService.stop(MainActivity.this);
                } else if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 2);
                } else {
                    ListenService.start(MainActivity.this);
                }
            });
        }

        @JavascriptInterface
        public int build() { return Updater.installedBuild(MainActivity.this); }

        @JavascriptInterface
        public void checkUpdates() { offerUpdate(true); }

        /** Settings → "Run outside checks now": the same checks the 15-minute job runs, with the result. */
        @JavascriptInterface
        public void runOutsideChecks() {
            new Thread(() -> {
                String said;
                try {
                    said = OutsideCheckJob.runChecks(MainActivity.this);
                } catch (Exception e) {
                    said = "Outside checks failed on the phone: " + e;
                }
                final String text = said;
                runOnUiThread(() -> toast(text));
            }, "jarvis-outside-now").start();
        }

        /** Opens Android's "Digital assistant app" setting, where you pick Jarvis. */
        @JavascriptInterface
        public void chooseAssistant() {
            runOnUiThread(() -> {
                try {
                    startActivity(new Intent(Settings.ACTION_VOICE_INPUT_SETTINGS));
                } catch (Exception e) {
                    startActivity(new Intent(Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS));
                }
            });
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (code == 2 && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) ListenService.start(this);
    }

    private volatile boolean offering;

    /** Is there a newer build? Then a small box asks before anything is installed. */
    private void offerUpdate(boolean asked) {
        if (offering) return;
        offering = true;
        new Thread(() -> {
            try {
                Updater.Release r = Updater.latest();
                int have = Updater.installedBuild(this);
                // Answered for this build already (Update or Later): don't ask again each time the app
                // comes back to the front; a newer build, or Settings → Check for updates, still asks.
                int answered = getSharedPreferences("updates", MODE_PRIVATE).getInt("answered", 0);
                if (r != null && r.build > have && (asked || r.build > answered)) {
                    runOnUiThread(() -> {
                        if (isFinishing()) { offering = false; return; }
                        new android.app.AlertDialog.Builder(this)
                                .setTitle("Update Jarvis?")
                                .setMessage("Build " + r.build + " is available. You have build " + have + ".")
                                .setPositiveButton("Update", (d, w) -> {
                                    answered(r.build);
                                    toast("Downloading build " + r.build + "…");
                                    Updater.install(this, r, said -> runOnUiThread(() -> toast(said)));
                                })
                                .setNegativeButton("Later", (d, w) -> answered(r.build))
                                .setOnCancelListener(d -> answered(r.build))   // Back or tapping outside: Later
                                .setOnDismissListener(d -> offering = false)
                                .show();
                    });
                    return;
                }
                if (asked) runOnUiThread(() -> toast("Up to date (build " + have + ")"));
            } catch (Exception e) {
                if (asked) runOnUiThread(() -> toast("Couldn't check for updates"));
            }
            offering = false;
        }, "jarvis-update-check").start();
    }

    private void answered(int build) {
        getSharedPreferences("updates", MODE_PRIVATE).edit().putInt("answered", build).apply();
    }

    private void toast(String text) {
        if (web != null) web.evaluateJavascript("toast(" + org.json.JSONObject.quote(text) + ")", null);
    }

    /** The web view ignores download links by itself: save the file to Downloads, signed in. */
    private void download(String url, String disposition, String mime) {
        try {
            String name = android.webkit.URLUtil.guessFileName(url, disposition, mime);
            android.app.DownloadManager.Request req = new android.app.DownloadManager.Request(Uri.parse(url))
                    .addRequestHeader("Cookie", CookieManager.getInstance().getCookie(url))
                    .setMimeType(mime)
                    .setTitle(name)
                    .setNotificationVisibility(android.app.DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    .setDestinationInExternalPublicDir(android.os.Environment.DIRECTORY_DOWNLOADS, name);
            getSystemService(android.app.DownloadManager.class).enqueue(req);
            toast("Saving " + name + " to Downloads");
        } catch (Exception e) {
            toast("Couldn't download: " + e.getMessage());
        }
    }

    private String target(Intent intent) {
        Uri data = intent.getData();
        if (data != null && data.toString().startsWith(prefs.jarvisUrl())) return data.toString();
        return prefs.jarvisUrl() + "/";
    }

    private void askPermissions() {
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS, Manifest.permission.RECORD_AUDIO}, 1);
        }
        // Without this, Android may cut the connection while the phone sleeps and reminders arrive late.
        PowerManager pm = getSystemService(PowerManager.class);
        if (!prefs.askedBattery() && !pm.isIgnoringBatteryOptimizations(getPackageName())) {
            prefs.askedBattery(true);
            try {
                startActivity(new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                        Uri.parse("package:" + getPackageName())));
            } catch (Exception ignored) {
                // Settings app didn't offer it; reminders still work, maybe a little late.
            }
        }
    }
}
