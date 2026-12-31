package app.jarvis.phone;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Reconnect for reminders after the phone restarts or the app is updated. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context c, Intent intent) {
        String a = intent.getAction();
        if (Intent.ACTION_BOOT_COMPLETED.equals(a) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(a)) {
            PushService.channels(c);
            PushService.start(c);
            OutsideCheckJob.schedule(c);
            // Android doesn't let an app turn the mic on by itself after a restart: ask for a tap.
            if (new Prefs(c).listening()) {
                ListenService.channel(c);
                c.getSystemService(android.app.NotificationManager.class).notify(3,
                        new android.app.Notification.Builder(c, "listening")
                                .setSmallIcon(R.drawable.ic_mic)
                                .setContentTitle("Jarvis isn't listening")
                                .setContentText("Tap to turn \u201cHey Jarvis\u201d back on")
                                .setAutoCancel(true)
                                .setContentIntent(PushService.openApp(c, null, 33))
                                .build());
            }
        }
    }
}
