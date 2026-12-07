# John AI for Android (optional)

A small Android app that finds John AI on your Wi-Fi and opens it. It does not replace John's web
app: once it has found John, it loads John's own page (`http://<private-ip>:<port>/`) in the app's
WebView, so pairing, signing and everything after work exactly as in the phone's browser.

## What it does

1. **Finds John on the Wi-Fi.** It browses for the DNS-SD service `_john._tcp.local.` (TXT `v=1`,
   `path=/`) and keeps only resolved IPv4 addresses in 10/8, 172.16/12 and 192.168/16. It also
   checks every John address this phone opened before, so it still works when the Wi-Fi blocks
   multicast.
2. **A John this phone has not opened before** gets a Pair with QR button, not Open: John keeps the
   phone's device key in the WebView's storage for that exact address, so a new address has no key
   and would only show John's unpaired page.
3. **One John found:** "John AI found on this Wi-Fi" with an Open button. It opens on its own only when
   this phone opened that John before and John announced itself by mDNS just now (once per app
   start, so Back does not bounce you into John again). An address that only answered the
   remembered-address check is listed and waits for a tap.
4. **Pair with QR:** scans the QR code from More → Devices → Pair a phone in the app's camera view.
   Only a code of the exact form `http://<private-ip>:<port>/pair#c=…&s=…` is accepted; anything
   else gets a plain message. An away-from-home (Tailscale, `https://….ts.net`) code gets its own
   message: turn off away access on the computer while pairing. The address is remembered and John's pairing page opens.
5. **Nothing found:** says so, with Retry and Pair with QR.

Back from John's first page returns to this start page (Android's Back walks the WebView history).

## Build

Needs Node 24 with npm, the Android SDK (`ANDROID_HOME`) and JDK 21.

```powershell
cd android-app
npm ci                     # also patches capacitor-zeroconf for Android Gradle Plugin 9
npm test                   # address and QR checks (node john.test.js)
npm run sync               # copies www/ and the plugins into android/
cd android
$env:JAVA_HOME = "<path to JDK 21>"
.\gradlew.bat assembleDebug
```

The APK is `android-app/android/app/build/outputs/apk/debug/app-debug.apk` (not committed).

## Install

Turn on USB debugging on the phone, connect it, then:

```powershell
adb install -r android\app\build\outputs\apk\debug\app-debug.apk
```

## Check on a phone

```powershell
adb devices                                   # the phone must say "device"
adb logcat -s Capacitor:* Capacitor/Console:* chromium:* ZeroConf:* AndroidRuntime:E
adb shell am force-stop be.howest.johnai ; adb shell monkey -p be.howest.johnai 1   # cold start
adb shell pm revoke be.howest.johnai android.permission.CAMERA                      # camera refused
adb shell dumpsys package be.howest.johnai | findstr ALLOW_BACKUP                   # must print nothing
adb shell pm clear be.howest.johnai           # clean slate
```

Debug builds can be inspected from desktop Chrome at `chrome://inspect/#devices`.

## Pieces

- Capacitor 9 (`@capacitor/core`, `@capacitor/android`, `@capacitor/cli`).
- `capacitor-zeroconf` 4 for mDNS browse and resolve (JmDNS; takes the Wi-Fi multicast lock while
  browsing and releases it before opening John). Its Gradle file predates AGP 9, so
  `scripts/patch-zeroconf.js` fixes two lines after `npm install`.
- `@capacitor-mlkit/barcode-scanning` 8 with the bundled ML Kit model (`startScan`, camera behind a
  transparent page), so scanning needs no Google Play services download.
- `@capacitor/preferences` for remembered John addresses, `@capacitor/app` for the Back button.
- The start page is plain HTML, CSS and JavaScript in `www/`, with no build step.

## Limits

- Android only. No iOS project.
- Plain HTTP on the Wi-Fi, as with the phone's browser: someone on the same Wi-Fi can see what the
  phone is shown. Cleartext is allowed app-wide because Android cannot scope it to IP ranges; the
  WebView may only navigate to private IPv4 hosts (`server.allowNavigation` in
  `capacitor.config.json`, which matches per dotted part, so `192.168.*.*` works).
- Pairing is per network, like John itself: on a new Wi-Fi, pair again there.
- If the computer’s address changed (a new address from the router), pair again (at campus, on
  the phone’s hotspot): John and the phone’s key are both tied to the old address.
- Backup is off (`allowBackup="false"` plus data extraction rules), so the paired key is never
  copied to another phone by cloud backup, adb backup or phone-to-phone transfer.
- Campus and guest Wi-Fi often block device-to-device traffic and multicast. Use the phone's
  hotspot or Tailscale.
- Tailscale pairing is not handled by this app: with away access on, the code is
  `https://<name>.ts.net/pair#…`, which the app never opens. It says so; turn away access off while
  pairing here, or open that code in the phone's browser.
- The start page runs from `http://localhost` (`server.androidScheme: "http"`) so it can check
  remembered addresses over plain HTTP; the check only sees that something answers there.
- A remembered address is saved when you open it, before John's page has loaded.
