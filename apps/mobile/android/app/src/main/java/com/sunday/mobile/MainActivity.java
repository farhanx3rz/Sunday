package com.sunday.mobile;

import android.Manifest;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Bundle;
import android.util.Base64;
import android.webkit.PermissionRequest;
import android.webkit.WebView;
import androidx.activity.OnBackPressedCallback;
import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;
import com.getcapacitor.BridgeActivity;
import com.getcapacitor.BridgeWebChromeClient;
import com.getcapacitor.JSObject;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;

public class MainActivity extends BridgeActivity {
    private static final int AUDIO_PERMISSION_CODE = 1001;
    private static final int MAX_SHARED_IMAGE_BYTES = 5 * 1024 * 1024;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        registerPlugin(SecureStoragePlugin.class);
        registerPlugin(FingerprintAuthPlugin.class);
        registerPlugin(SundayNativePlugin.class);
        super.onCreate(savedInstanceState);

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            ActivityCompat.requestPermissions(
                    this,
                    new String[]{Manifest.permission.RECORD_AUDIO},
                    AUDIO_PERMISSION_CODE
            );
        }

        if (this.bridge != null && this.bridge.getWebView() != null) {
            this.bridge.getWebView().setWebChromeClient(new BridgeWebChromeClient(this.bridge) {
                @Override
                public void onPermissionRequest(final PermissionRequest request) {
                    if (request == null) return;
                    String[] requested = request.getResources();
                    List<String> allowed = new ArrayList<>();
                    if (requested != null) {
                        for (String res : requested) {
                            if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(res)
                                    || PermissionRequest.RESOURCE_VIDEO_CAPTURE.equals(res)) {
                                allowed.add(res);
                            }
                        }
                    }
                    runOnUiThread(() -> {
                        if (allowed.isEmpty()) {
                            request.deny();
                        } else {
                            request.grant(allowed.toArray(new String[0]));
                        }
                    });
                }
            });
        }

        handleIncomingIntent(getIntent());

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView webView = bridge != null ? bridge.getWebView() : null;
                if (webView == null) {
                    setEnabled(false);
                    getOnBackPressedDispatcher().onBackPressed();
                    setEnabled(true);
                    return;
                }
                webView.evaluateJavascript(
                        "(function(){return window.__sundayHandleBack?!!window.__sundayHandleBack():false;})()",
                        result -> {
                            if ("true".equals(result)) {
                                return;
                            }
                            setEnabled(false);
                            getOnBackPressedDispatcher().onBackPressed();
                            setEnabled(true);
                        }
                );
            }
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIncomingIntent(intent);
    }

    private void handleIncomingIntent(Intent intent) {
        if (intent == null) return;
        String action = intent.getAction();
        String type = intent.getType();

        if (Intent.ACTION_SEND.equals(action) && type != null) {
            JSObject share = new JSObject();
            String text = intent.getStringExtra(Intent.EXTRA_TEXT);
            String subject = intent.getStringExtra(Intent.EXTRA_SUBJECT);
            share.put("mimeType", type);
            if (text != null) share.put("text", text);
            if (subject != null) share.put("subject", subject);

            if (type.startsWith("image/")) {
                Uri imageUri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
                if (imageUri != null) {
                    String b64 = readUriAsBase64(imageUri, MAX_SHARED_IMAGE_BYTES);
                    if (b64 != null) {
                        share.put("imageBase64", b64);
                    }
                }
            }
            JSObject wrapper = new JSObject();
            wrapper.put("share", share);
            SundayNativePlugin.deliverIntentPayload(wrapper);
            return;
        }

        if (Intent.ACTION_VIEW.equals(action) && intent.getData() != null) {
            Uri data = intent.getData();
            if (!"sunday".equalsIgnoreCase(data.getScheme())) return;
            String host = data.getHost() != null ? data.getHost() : "";
            JSObject wrapper = new JSObject();
            if ("action".equalsIgnoreCase(host)) {
                String target = data.getQueryParameter("target");
                if (target != null && !target.isEmpty()) {
                    wrapper.put("action", target);
                    SundayNativePlugin.deliverIntentPayload(wrapper);
                }
            } else if ("pair".equalsIgnoreCase(host)) {
                String url = data.getQueryParameter("url");
                String pin = data.getQueryParameter("pin");
                if (url != null && !url.isEmpty()) {
                    wrapper.put("pairUrl", url);
                    if (pin != null) wrapper.put("pairPin", pin);
                    SundayNativePlugin.deliverIntentPayload(wrapper);
                }
            }
        }
    }

    private String readUriAsBase64(Uri uri, int maxBytes) {
        try (InputStream is = getContentResolver().openInputStream(uri)) {
            if (is == null) return null;
            ByteArrayOutputStream buffer = new ByteArrayOutputStream();
            byte[] chunk = new byte[8192];
            int total = 0;
            int read;
            while ((read = is.read(chunk)) != -1) {
                total += read;
                if (total > maxBytes) {
                    return null;
                }
                buffer.write(chunk, 0, read);
            }
            return Base64.encodeToString(buffer.toByteArray(), Base64.NO_WRAP);
        } catch (Exception e) {
            return null;
        }
    }
}
