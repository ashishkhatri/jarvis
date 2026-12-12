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
        }
    }
}
