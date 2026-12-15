package app.jarvis.phone;

import android.Manifest;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.view.Gravity;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * The talk screen: opened by the widget's mic, the Quick Settings tile, or holding the power button
 * (when Jarvis is the default assistant). If the phone is locked, you unlock it first, so nobody
 * can pick up your phone and talk to your house.
 */
public class TalkActivity extends Activity implements Conversation.Listener {
    private TextView status, heard, reply;
    private Button action;
    private Conversation talk;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (!new Prefs(this).ready()) {
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
            return;
        }
        setShowWhenLocked(true);   // visible over the lock screen only to ask you to unlock
        talk = new Conversation(this, this);
        float dp = getResources().getDisplayMetrics().density;
        int pad = (int) (20 * dp);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(pad, pad, pad, pad);
        root.setMinimumWidth((int) (300 * dp));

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
        action = new Button(this);
        action.setText("Talk again");
        action.setOnClickListener(v -> {
            if (talk.active()) talk.interrupt();
            else begin();
        });
        Button open = new Button(this);
        open.setText("Open");
        open.setOnClickListener(v -> {
            startActivity(new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            finish();
        });
        Button close = new Button(this);
        close.setText("Close");
        close.setOnClickListener(v -> finish());
        row.addView(action);
        row.addView(open);
        row.addView(close);
        root.addView(row);
        setContentView(root, new ViewGroup.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));

        KeyguardManager km = getSystemService(KeyguardManager.class);
        if (km.isKeyguardLocked()) {
            status.setText("Unlock to talk to Jarvis");
            km.requestDismissKeyguard(this, new KeyguardManager.KeyguardDismissCallback() {
                @Override public void onDismissSucceeded() { begin(); }
                @Override public void onDismissCancelled() { finish(); }
                @Override public void onDismissError() { finish(); }
            });
        } else {
            begin();
        }
    }

    private void begin() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            status.setText("Jarvis needs the microphone");
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 1);
            return;
        }
        heard.setText("");
        reply.setText("");
        action.setText("Interrupt");
        // A long answer (the briefing) outlasts the screen timeout, and a screen going dark used
        // to end the conversation mid-sentence. Keep it on while he's talking or listening.
        getWindow().addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        ListenService.holdOff(true);   // the always-on listener lets go of the mic meanwhile
        talk.start();
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        if (results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) begin();
        else status.setText("Microphone permission is off. Turn it on in Settings → Apps → Jarvis.");
    }

    @Override
    protected void onStop() {
        super.onStop();
        if (talk != null) talk.stop();
        ListenService.holdOff(false);
        if (!isChangingConfigurations()) finish();
    }

    // -- Conversation.Listener ----------------------------------------------------------
    @Override public void status(String text) { runOnUiThread(() -> status.setText(text)); }
    @Override public void heard(String text) { runOnUiThread(() -> { heard.setText("You: " + text); reply.setText(""); }); }
    @Override public void reply(String text) { runOnUiThread(() -> reply.setText(text)); }
    @Override public void finished() {
        runOnUiThread(() -> {
            action.setText("Talk again");
            getWindow().clearFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        });
        ListenService.holdOff(false);
    }
}
