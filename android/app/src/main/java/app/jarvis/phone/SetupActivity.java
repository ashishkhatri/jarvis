package app.jarvis.phone;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

/** One-time setup: your Jarvis address and password. Everything else comes from the server. */
public class SetupActivity extends Activity {
    private EditText url, password;
    private TextView status;
    private Button connect;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        Prefs prefs = new Prefs(this);
        int pad = (int) (24 * getResources().getDisplayMetrics().density);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER_VERTICAL);
        root.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("Connect to Jarvis");
        title.setTextSize(26);
        root.addView(title);

        TextView hint = new TextView(this);
        hint.setText("The address you open Jarvis at, and its password.");
        hint.setPadding(0, pad / 3, 0, pad);
        root.addView(hint);

        url = new EditText(this);
        url.setHint("https://jarvis.example.com");
        url.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        url.setText(prefs.jarvisUrl().isEmpty() ? "https://" : prefs.jarvisUrl());
        root.addView(url);

        password = new EditText(this);
        password.setHint("Password");
        password.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        root.addView(password);

        connect = new Button(this);
        connect.setText("Connect");
        connect.setOnClickListener(v -> connect());
        root.addView(connect);

        status = new TextView(this);
        status.setPadding(0, pad / 2, 0, 0);
        root.addView(status);

        Insets.fit(this, root);
    }

    private void connect() {
        String u = url.getText().toString().trim();
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        if (!u.startsWith("http://") && !u.startsWith("https://")) u = "https://" + u;
        Prefs prefs = new Prefs(this);
        prefs.server(u, password.getText().toString());
        connect.setEnabled(false);
        status.setText("Connecting…");
        new Thread(() -> {
            String error = null;
            try {
                Api api = new Api(this);
                api.login();
                api.fetchSetup();
            } catch (Exception e) {
                error = e.getMessage() == null ? e.toString() : e.getMessage();
            }
            final String err = error;
            runOnUiThread(() -> {
                connect.setEnabled(true);
                if (err != null) {
                    status.setText("Couldn't connect: " + err);
                    return;
                }
                if (!prefs.pushReady() && connect.getTag() == null) {
                    status.setText("Connected, but push notifications aren't set up on the server (NTFY_URL "
                            + "and NTFY_TOPIC in .env), so reminders won't arrive yet. Tap Continue to go on.");
                    connect.setText("Continue");
                    connect.setTag("warned");
                    return;
                }
                PushService.start(this);
                startActivity(new Intent(this, MainActivity.class));
                finish();
            });
        }, "jarvis-setup").start();
    }
}
