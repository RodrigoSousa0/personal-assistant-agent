package be.howest.johnai;

import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import androidx.activity.EdgeToEdge;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {

    // Android 17 (API 37) local network protection: John lives on the home Wi-Fi, so without this
    // runtime grant mDNS, the address probes and the WebView's load of John all fail.
    private static final String LOCAL_NETWORK = "android.permission.ACCESS_LOCAL_NETWORK";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        EdgeToEdge.enable(this);
        if (Build.VERSION.SDK_INT >= 37
                && checkSelfPermission(LOCAL_NETWORK) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[] { LOCAL_NETWORK }, 1);
        }
    }
}
