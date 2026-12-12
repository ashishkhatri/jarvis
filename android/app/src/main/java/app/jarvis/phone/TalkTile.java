package app.jarvis.phone;

import android.app.PendingIntent;
import android.content.Intent;
import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

/** A Jarvis button in the swipe-down Quick Settings panel: tap to talk. */
public class TalkTile extends TileService {

    @Override
    public void onStartListening() {
        Tile t = getQsTile();
        if (t == null) return;
        t.setLabel("Jarvis");
        t.setSubtitle("Tap to talk");
        t.setState(Tile.STATE_INACTIVE);
        t.updateTile();
    }

    @Override
    public void onClick() {
        Intent talk = new Intent(this, TalkActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        PendingIntent pi = PendingIntent.getActivity(this, 20, talk,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        if (isLocked()) unlockAndRun(() -> startActivityAndCollapse(pi));
        else startActivityAndCollapse(pi);
    }
}
