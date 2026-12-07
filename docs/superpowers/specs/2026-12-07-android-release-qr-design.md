# The Android app by QR code, from a GitHub release (design, 7 December 2026)

## Intent

The owner can put John's Android app on a phone by scanning a QR code, instead of cabling the phone
to the computer and running adb. Rodrigo chose this route ("GitHub release QR") over keeping the APK
as a developer install.

## Goals

- Pushing a release tag `v<version>` also builds a signed release APK and attaches it to that GitHub
  release as `john-ai.apk`, with `john-ai.apk.sha256`.
- More → Devices on the computer shows a second QR code, "Get the Android app", that opens
  `https://github.com/RodrigoSousa0/personal-assistant-agent/releases/latest/download/john-ai.apk`.
  The address is also shown as a link.
- A newer release installs over the old app: same signing key, and a version code that rises with
  the tag.

## Non-goals

Play Store, iPhone, automatic updates, John serving the APK itself, and any change to pairing.

## Anti-goals

- The signing key in the repository, in a log or in an agent's hands.
- A secret in the install QR. It is a fixed public address; the pairing QR stays the only one with a
  secret.
- A Python release blocked because the Android part failed.

## Constraints found

- **The repository is private.** A release download needs the phone's browser to be signed in to
  GitHub with access to the repository. Rodrigo and Andrei can do this; anyone else must be added
  as a collaborator, or the repository made public. Making it public is not part of this work.
- **There are no releases yet.** The first APK appears with the first tag after this lands (2.5.0
  in the delivery plan). Until then the QR leads to a 404.
- **The signing key belongs to the owner.** Rodrigo creates it once (README gives the `keytool`
  command), backs it up, and adds four repository secrets. If the key is lost, every phone must
  uninstall the app before it can install a newer one.
- **R8 shrinking is on for release builds** (`minifyEnabled true`). It could strip Capacitor plugin
  classes. A local `assembleRelease` tested on a phone settles this; if plugins break, turn minify off.
- Actions are pinned by commit SHA (repo convention). `actions/setup-java` needs a verified SHA.

## Approaches

| Approach | Trade-off | Outcome |
|---|---|---|
| John serves the APK over the home Wi-Fi | No setup, but plain HTTP: anyone on the Wi-Fi can swap the file on first install | Dropped |
| **GitHub release + QR** | HTTPS; CI builds the APK from a tagged, gated commit; Android pins the key for updates. Costs a signing key, secrets and a GitHub sign-in on the phone | **Chosen by Rodrigo** |
| No APK by QR | No new work; the web app installs by QR over Tailscale, the APK stays adb-only | Not chosen |

## Design

1. **`android-app/android/app/build.gradle`**
   - `versionCode` and `versionName` come from `JOHN_VERSION_CODE` and `JOHN_VERSION_NAME`. Local
     builds keep `1` and `"1.0"`.
   - A `release` signing config reads `JOHN_KEYSTORE`, `JOHN_KEYSTORE_PASSWORD`, `JOHN_KEY_ALIAS`
     and `JOHN_KEY_PASSWORD`. It applies only when all four are set, so `assembleRelease` without
     keys still builds (unsigned).
2. **`.github/workflows/release.yml`**: a new `android` job.
   - It needs `build`, so the release already exists and the Python release never waits on Android.
   - Steps: checkout, setup-node (the SHA `ci.yml` already pins), setup-java 21 (pinned), then
     `npm ci`, `npm test` and `npm run sync` in `android-app`.
   - It decodes the `ANDROID_KEYSTORE_BASE64` secret into `$RUNNER_TEMP`, then runs
     `./gradlew assembleRelease`. The version code is `MAJOR*10000 + MINOR*100 + PATCH` from the
     tag.
   - It runs `apksigner verify`, writes the SHA-256 file and attaches both files with
     `gh release upload`.
   - Secrets reach the build only as environment variables. A missing secret fails the job with a
     plain message.
3. **More → Devices** (loopback only, like the whole screen): a "Get the Android app" card.
   - It reuses the existing `Qr` component with the download address, and shows the address as a
     link.
   - Three short steps: sign in to GitHub on the phone; allow Chrome to install apps; open the app
     and tap Pair with QR.
   - Text in English and Portuguese. The address is one constant.
4. **`android-app/README.md`**
   - "Install from a release": the phone steps.
   - "Release signing (owner)": `keytool`, the four secret names, and a warning to back up the key.
5. **Tests**
   - A vitest case: the card's QR label and link carry the exact download address, and the card
     contains no pairing code.
   - A local `assembleDebug` still builds.
   - The workflow itself runs only on a real tag. That is an owner step.

## Left to the builder

The exact wording of the card and README, the card's placement under the device list, and the
setup-java SHA (verified against the action's release tag).

## Owner steps (Rodrigo)

1. Create the keystore and add the secrets.
2. Push the next release tag.
3. On a phone signed in to GitHub, scan the card's QR, install the app and pair it.
4. With the next tag, check that the new APK installs over the old one.
