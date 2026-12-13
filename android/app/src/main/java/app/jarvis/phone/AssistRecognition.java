package app.jarvis.phone;

import android.content.Intent;
import android.os.RemoteException;
import android.speech.RecognitionService;
import android.speech.SpeechRecognizer;

/**
 * Android needs a default assistant to offer a speech recognizer for other apps too. Jarvis's
 * listening is for Jarvis only, so this one politely declines.
 */
public class AssistRecognition extends RecognitionService {
    @Override
    protected void onStartListening(Intent intent, Callback listener) {
        try {
            listener.error(SpeechRecognizer.ERROR_CLIENT);
        } catch (RemoteException ignored) {
            // the other app went away
        }
    }

    @Override
    protected void onCancel(Callback listener) { }

    @Override
    protected void onStopListening(Callback listener) { }
}
