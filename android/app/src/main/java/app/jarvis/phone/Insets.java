package app.jarvis.phone;

import android.app.Activity;
import android.graphics.Color;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.widget.FrameLayout;

/**
 * Android 15 draws apps under the status bar and the gesture bar. This keeps a screen between
 * them (and above the keyboard), on Jarvis's dark background with light status-bar icons.
 */
final class Insets {
    static final int BACKGROUND = Color.parseColor("#0e1116");   // the web app's --bg

    private Insets() {}

    /** Wraps the content in a frame padded clear of the bars, and shows it. */
    static void fit(Activity a, View content) {
        FrameLayout frame = new FrameLayout(a);
        frame.setBackgroundColor(BACKGROUND);
        frame.addView(content, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        frame.setOnApplyWindowInsetsListener((v, insets) -> {
            android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return WindowInsets.CONSUMED;
        });
        a.setContentView(frame);
        WindowInsetsController c = a.getWindow().getInsetsController();
        if (c != null) {   // light icons on the dark background
            c.setSystemBarsAppearance(0, WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                    | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS);
        }
    }
}
