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
3. **One John found:** "John AI found on this Wi-Fi". An Open button appears only for a John this
   phone opened before, and it opens on its own only when John announced itself by mDNS just now
   (once per app start, so Back does not bounce you into John again). An address that only answered the
   remembered-address check is listed and waits for a tap.
4. **Pair with QR:** scans the QR code from More → Devices → Pair a phone in the app's camera view.
   Only a code of the exact form `http://<private-ip>:<port>/pair#c=…&s=…` is accepted; anything
   else gets a plain message. An away-from-home (Tailscale, `https://….ts.net`) code gets its own
   message: turn off away access on the computer while pairing. The address is remembered and John's pairing page opens.
5. **Nothing found:** says so, with Retry and Pair with QR.

Back from John's first page returns to this start page (Android's Back walks the WebView history).

## Install from a release (phone)

A release tag `v<version>` attaches a signed `john-ai.apk` and `john-ai.apk.sha256` to the GitHub
release. On the computer, More → Devices shows a "Get the Android app" card with a QR code for
`https://github.com/RodrigoSousa0/personal-assistant-agent/releases/latest/download/john-ai.apk`.

1. Scan this code, download john-ai.apk and let Chrome install apps when Android asks.
2. Open John AI on the phone. On Android 17 and later, allow "access local network devices" when
   Android asks: without it the app cannot reach John on the Wi-Fi. Then tap Pair with QR.

The repository is public, so the download needs no GitHub account. To check the file, compare its
SHA-256 with `john-ai.apk.sha256` from the same release. A phone with a debug build from adb cannot
install the release over it (same app id, different signing key, so Android reports a package
conflict). Uninstall the debug app first; that removes the phone's device key, so it must pair
again. A newer release installs over the old app (same key, higher version code), and the version
code is `MAJOR*10000 + MINOR*100 + PATCH` from the tag.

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

## Release signing (owner, once)

The release job (`.github/workflows/release.yml`, job `android`) signs the APK with a key kept in
repository secrets. When one is missing, the job fails with one line pointing here; the Python
release is still published.

1. Create the key outside the clone (PKCS12, keytool's default) and pick a password when keytool
   asks. `$ks` is an absolute path, so every later command finds the same file:

   ```powershell
   $ks = "$HOME\john-release.jks"
   keytool -genkeypair -v -keystore $ks -alias john -keyalg RSA -keysize 4096 -validity 10000
   ```

2. Store the keystore as a secret. Run the `gh secret set` lines from inside the clone so gh finds
   the repository (or add `--repo RodrigoSousa0/personal-assistant-agent`). Pipe the value in; never
   pass it as an argument:

   ```powershell
   [Convert]::ToBase64String([IO.File]::ReadAllBytes($ks)) | gh secret set ANDROID_KEYSTORE_BASE64
   ```

3. Add the other three from the same place, typing each value at the prompt (never on the command
   line):

   ```powershell
   gh secret set ANDROID_KEYSTORE_PASSWORD
   gh secret set ANDROID_KEY_ALIAS      # type john
   gh secret set ANDROID_KEY_PASSWORD
   ```

The four repository secrets are `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`,
`ANDROID_KEY_ALIAS` and `ANDROID_KEY_PASSWORD`. PKCS12 keeps one password for the store and the key,
so `ANDROID_KEY_PASSWORD` must hold the same value as `ANDROID_KEYSTORE_PASSWORD`; a different value
makes the build fail at signing.

Back up the keystore and its passwords: losing them means every phone uninstalls before it can
update. Never commit it (`*.jks`, `*.keystore` and `*.p12` are git-ignored in the root
`.gitignore`).

### Check the release build on a phone, before the first tag

R8 shrinking stays on for release builds and can break a plugin. A broken APK at `latest` needs a
new tag to fix (the tag must equal the version in `pyproject.toml`), so build and try a signed
release APK first. Set the build variables in the same PowerShell session, typing the two
secrets at a prompt so they are never echoed:

```powershell
$env:JOHN_VERSION_CODE = "<MAJOR*10000 + MINOR*100 + PATCH>"
$env:JOHN_VERSION_NAME = "<version from pyproject.toml>"
$env:JOHN_KEYSTORE = $ks
$env:JOHN_KEY_ALIAS = "john"
foreach ($n in "JOHN_KEYSTORE_PASSWORD", "JOHN_KEY_PASSWORD") {
    $s = Read-Host $n -AsSecureString   # same value both times (PKCS12)
    Set-Item "env:$n" ([Net.NetworkCredential]::new("", $s).Password)
}
cd android-app\android
.\gradlew.bat assembleRelease
```

Install the APK from `android-app\android\app\build\outputs\apk\release\app-release.apk` with
`adb install -r` (uninstall a debug build first, see above). On the phone check that the app finds
John, scans a pairing QR and opens John paired. If a plugin fails, turn `minifyEnabled` off in
`android-app/android/app/build.gradle`. Only then tag the release.

## Install

Turn on USB debugging on the phone, connect it, then (this debug build and a release install
cannot replace each other; uninstall one before installing the other):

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
