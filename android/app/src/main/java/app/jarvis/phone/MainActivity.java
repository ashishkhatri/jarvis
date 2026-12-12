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
        setContentView(web);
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
        if (web != null) PushService.start(this);   // in case Android stopped it
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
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
