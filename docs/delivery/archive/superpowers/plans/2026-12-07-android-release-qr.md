# The Android app by QR code, from a GitHub release: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A release tag also publishes a signed `john-ai.apk`, and More → Devices shows a QR code
that downloads it.

**Architecture:**
- Gradle reads the version and the release key from environment variables.
- A new `android` job in `release.yml` runs after the Python release. It builds, verifies and
  uploads the APK.
- The Devices screen gets a static card. It reuses the existing `Qr` component with one constant
  address.

**Tech Stack:** Capacitor 9 / Gradle (Groovy), GitHub Actions, React 19 + vitest, Node 24, JDK 21.

**Spec:** `docs/superpowers/specs/2026-12-07-android-release-qr-design.md`

**Branch and worktree:** `slice/ad36-android-release-qr` (from `e70aac73`) in
`.claude/worktrees/android-pair`. Never touch the main checkout.

## Global Constraints

- Download address, exactly:
  `https://github.com/RodrigoSousa0/personal-assistant-agent/releases/latest/download/john-ai.apk`.
- Release files: `john-ai.apk` and `john-ai.apk.sha256`.
- Version code: `MAJOR*10000 + MINOR*100 + PATCH`, from a tag `vMAJOR.MINOR.PATCH`. Minor and patch
  are 0–99, and the code must be ≥ 1.
- Gradle environment variables: `JOHN_VERSION_CODE`, `JOHN_VERSION_NAME`, `JOHN_KEYSTORE`,
  `JOHN_KEYSTORE_PASSWORD`, `JOHN_KEY_ALIAS`, `JOHN_KEY_PASSWORD`.
- The four repository secrets are `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`,
  `ANDROID_KEY_PASSWORD`. Use them only in `env:` blocks; never echo them or pass them on argv.
- Actions pinned by SHA:
  - checkout: `3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1`
  - setup-node: `249970729cb0ef3589644e2896645e5dc5ba9c38 # v6.5.0`
  - setup-java: `d1374f8ac74474200d16ef8ecee22c7ae7a51880 # v6.3.0` (checked with the GitHub API
    and `git ls-remote`)
- `gradlew` is mode 100644 in git: call it with `bash ./gradlew`.
- Commits: `AD-36: <imperative summary>`, no attribution lines, never `--no-verify`, no push or merge.
- The test keystore is throwaway, lives in the session scratchpad and is never committed.

## Review Focus

1. **Odd tags** (`v2.5`, `v2.5.0-rc1`, `v2.100.0`, `v0.0.0`): the job must stop before uploading,
   never ship a wrong or falling version code. Task 2's `fromTag` tests pin this.
2. **Missing signing secrets:** the Android job fails with one plain message. The Python release is
   already up. Task 2, Step 6 runs that check with empty values.
3. **Re-running a failed release job** must replace the files, not fail because they already
   exist: `gh release upload --clobber` (Task 2).
4. **An owner with no phone paired yet** is exactly who needs the card, so it must show in the
   empty state too. Task 3 has a test with an empty device list.
5. **The Portuguese card names the app's button in English** ("Pair with QR"), because the Android
   app is English-only. Task 3's strings fix this.

Not unit-testable, so it becomes an owner step: R8 shrinking (`minifyEnabled true`) stripping
Capacitor plugins. Rodrigo checks it with the release APK on a phone (Task 1, Step 3 builds that APK).

---

### Task 1: The Android build takes its version and release key from the environment

**Files:**
- Modify: `android-app/android/app/build.gradle` (`defaultConfig`, new `signingConfigs`,
  `buildTypes.release`)
- Modify: `android-app/android/.gitignore` (uncomment `*.jks` and `*.keystore`)

**Interfaces:**
- Produces: the six `JOHN_*` variables from Global Constraints. Without them, a build behaves as it
  does today: versionCode 1, versionName "1.0", release unsigned.

- [ ] **Step 1: See today's behaviour**
  - Prepare: in `android-app`, run `npm ci ; npm run sync`.
  - Make a throwaway key: `keytool -genkeypair -keystore <scratchpad>/test-release.jks -alias test
    -keyalg RSA -keysize 2048 -validity 1 -dname "CN=Test" -storepass <random> -keypass <random>`.
  - Build with `JAVA_HOME` set to JDK 21 and all six variables set (code `20500`, name `2.5.0`):
    `bash ./gradlew assembleRelease`.
  - Expected: only `app-release-unsigned.apk` is produced, and
    `aapt2 dump badging app-release-unsigned.apk` shows `versionCode='1'`.

- [ ] **Step 2: Implement in `build.gradle`**
  - `versionCode` = `JOHN_VERSION_CODE` as an Integer, default 1.
  - `versionName` = `JOHN_VERSION_NAME`, default `"1.0"`.
  - Add a `release` signing config only when all four key variables are non-empty, and set it on
    `buildTypes.release` only then.
  - Uncomment the two keystore lines in `.gitignore`.

- [ ] **Step 3: Check the result**
  - Same build as Step 1. Expected: `app-release.apk` is produced.
  - `apksigner verify --print-certs` prints `CN=Test`.
  - `aapt2 dump badging` shows `versionCode='20500' versionName='2.5.0'`.
  - Then with no `JOHN_*` variables: `assembleRelease` gives `app-release-unsigned.apk` with
    versionCode 1, and `assembleDebug` still builds.

- [ ] **Step 4: Commit**
  `AD-36: the Android build takes its version and release key from the environment`

### Task 2: A release tag attaches the signed APK

**Files:**
- Create: `android-app/scripts/version.js`
- Modify: `android-app/john.test.js` (a new block at the end)
- Modify: `.github/workflows/release.yml` (header comment, new `android` job)

**Interfaces:**
- Produces: `fromTag(tag: string) -> { code: number, name: string } | null` (module export of
  `scripts/version.js`).
- Produces the CLI `node scripts/version.js <tag>`:
  - valid tag: prints `JOHN_VERSION_CODE=<code>` and `JOHN_VERSION_NAME=<name>` on two lines;
  - invalid tag: exit code 1, with one line on stderr.
- Consumes: the `JOHN_*` variables from Task 1.

- [ ] **Step 1: Write the failing test** (end of `john.test.js`)

```js
const fromTag = require('./scripts/version.js');
assert.deepEqual(fromTag('v2.5.0'), { code: 20500, name: '2.5.0' });
assert.deepEqual(fromTag('v1.1.0'), { code: 10100, name: '1.1.0' });
assert.deepEqual(fromTag('v10.0.1'), { code: 100001, name: '10.0.1' });
for (const bad of ['v2.5', '2.5.0', 'v2.5.0-rc1', 'v2.100.0', 'v2.5.100', 'v0.0.0', '', 'vx.y.z']) {
  assert.equal(fromTag(bad), null, bad);
}
```

- [ ] **Step 2: Run it.** `npm test` in `android-app`. Expected: FAIL, `Cannot find module './scripts/version.js'`.

- [ ] **Step 3: Implement `fromTag` and the CLI in `scripts/version.js`**
  - The CLI runs only when the file is run directly (`require.main === module`).

- [ ] **Step 4: Run it again.** `npm test`. Expected: `john.test.js: all checks passed`.

- [ ] **Step 5: Add the `android` job to `release.yml`**
  - Job settings: `needs: build`, `runs-on: ubuntu-latest`, `timeout-minutes: 20`,
    `permissions: contents: write`, `defaults.run.working-directory: android-app`.
  - Steps, in order:
    1. checkout (`persist-credentials: false`);
    2. setup-node (node 24, npm cache on `android-app/package-lock.json`);
    3. setup-java (`distribution: temurin`, `java-version: 21`);
    4. `npm ci`, then `npm test`;
    5. `node scripts/version.js "$TAG" >> "$GITHUB_ENV"`;
    6. `npm run sync`;
    7. **Signing key:** take the four secrets through `env`. If any is empty, print one line and
       `exit 1`: "Android signing secrets are missing (ANDROID_KEYSTORE_BASE64, …): the Python
       release is published without an APK. See android-app/README.md". Otherwise decode the
       keystore to `$RUNNER_TEMP/release.jks` and append only `JOHN_KEYSTORE=<that path>` to
       `$GITHUB_ENV`.
    8. **Build:** `JOHN_KEYSTORE_PASSWORD`, `JOHN_KEY_ALIAS` and `JOHN_KEY_PASSWORD` come from the
       secrets through `env`. In `android`, run `bash ./gradlew assembleRelease --no-daemon`.
    9. **Verify and upload:** use `apksigner verify --print-certs` from the newest
       `$ANDROID_HOME/build-tools`. Copy the APK to `john-ai.apk` and write `sha256sum john-ai.apk >
       john-ai.apk.sha256`. Then run `gh release upload "$TAG" john-ai.apk john-ai.apk.sha256
       --repo "$REPO" --clobber`, with `GH_TOKEN`, `TAG` and `REPO` in `env` as the `build` job has
       them.
    10. `if: always()`: remove `$RUNNER_TEMP/release.jks`.
  - Add one sentence to the header comment: the release also carries the signed Android APK.

- [ ] **Step 6: Check the workflow without a tag**
  - The `check yaml` pre-commit hook passes.
  - Run Step 7's script with bash and empty variables. Expected: the one missing-secrets line and
    exit 1.
  - Run `node scripts/version.js v2.5.0`. Expected: the two `JOHN_*` lines.
  - Run `node scripts/version.js v2.5`. Expected: exit 1.

- [ ] **Step 7: Commit** `AD-36: a release tag also attaches the signed Android APK`

### Task 3: More → Devices shows "Get the Android app"

**Files:**
- Modify: `app/src/screens/Devices.tsx`
  - export `const ANDROID_APP_URL` with the Global Constraints address;
  - new `function AndroidApp()`, rendered between `<DataView>` and `<Network>`.
- Modify: `app/src/i18n/en.ts` and `app/src/i18n/pt.ts` (keys next to `devicesWhereTitle`)
- Test: `app/src/device.test.tsx` (in `describe("More → Devices")`)
- Rebuild: `src/pa/appserver/static/**` and `src/pa/appserver/build_info.py` with `npm run build`

**Interfaces:**
- Consumes: `Qr({ text, label })` from `Devices.tsx`, as it is.

**Copy** (exact):

| key | en | pt |
|---|---|---|
| `devicesAppTitle` | Get the Android app | Instalar a app Android |
| `devicesAppQr` | Download link for John's Android app | Ligação para descarregar a app Android do John |
| `devicesAppStep1` | On the phone, sign in to GitHub with an account that can see this project. | No telemóvel, inicia sessão no GitHub com uma conta que veja este projeto. |
| `devicesAppStep2` | Scan this code, download john-ai.apk and let Chrome install apps when Android asks. | Lê este código, descarrega john-ai.apk e deixa o Chrome instalar apps quando o Android pedir. |
| `devicesAppStep3` | Open John AI on the phone and tap Pair with QR. | Abre o John AI no telemóvel e toca em Pair with QR. |

- [ ] **Step 1: Write the failing tests**

```ts
test("Get the Android app links the latest release's APK and starts no pairing", async () => {
  const { calls } = mockApi()
  renderApp("#/more/devices")
  const card = await screen.findByRole("region", { name: "Get the Android app" })
  expect(within(card).getByRole("img", { name: "Download link for John's Android app" }).querySelector("path")?.getAttribute("d")).toMatch(/^M\d/)
  expect(within(card).getByRole("link", { name: "https://github.com/RodrigoSousa0/personal-assistant-agent/releases/latest/download/john-ai.apk" }))
    .toHaveAttribute("href", "https://github.com/RodrigoSousa0/personal-assistant-agent/releases/latest/download/john-ai.apk")
  expect(within(card).getByText(/sign in to GitHub/)).toBeInTheDocument()
  expect(calls.some((c) => c.method === "POST")).toBe(false)
})

test("Get the Android app shows before any phone is paired", async () => {
  mockApi({ "GET /devices": ok({ ...devices, devices: [] }) })
  renderApp("#/more/devices")
  expect(await screen.findByRole("region", { name: "Get the Android app" })).toBeInTheDocument()
})
```

- [ ] **Step 2: Run them.** In `app`: `npm ci` (new worktree), then `npx vitest run src/device.test.tsx`. Expected: both FAIL (no region).

- [ ] **Step 3: Implement `AndroidApp()`**
  - A `<section aria-labelledby>` card with the `hy-glass hy-glass--card max-w-3xl` classes.
  - Inside: the title, `<Qr text={ANDROID_APP_URL} label={t("devicesAppQr")} />`, an `<a>` whose
    text and `href` are the address (`rel="noreferrer"`), and an `<ol>` with the three steps.
  - Add the strings to both tables.

- [ ] **Step 4: Run the checks**
  - `npx vitest run src/device.test.tsx`: PASS.
  - `npx tsc --noEmit -p .`: clean.
  - `npm run build`, then `npm run check-build`: OK.
  - `uv run pytest tests/unit/test_app_build.py -q`: passed.

- [ ] **Step 5: Commit** `AD-36: More → Devices links the Android app's latest release by QR`
  (source, strings, test and rebuilt bundle).

### Task 4: The README says how to install from a release and how to set up the key

**Files:**
- Modify: `android-app/README.md`

- [ ] **Step 1: Write the two sections**
  - **Install from a release (phone):** the three card steps; that the repository is private; the
    SHA-256 file next to the APK.
  - **Release signing (owner, once):**
    - `keytool -genkeypair -v -keystore john-release.jks -alias john -keyalg RSA -keysize 4096 -validity 10000`;
    - the PowerShell base64 line;
    - `gh secret set` for each of the four secrets, typed at the prompt, never on the command line;
    - "back up the keystore and its passwords; losing them means every phone uninstalls before it
      can update";
    - "never commit it" (now ignored).

- [ ] **Step 2: Commit** `AD-36: the Android README covers installing from a release and the release key`

### After the tasks

- Full gate in the worktree:
  - `uv run ruff check . ; uv run ruff format --check . ; uv run pyright ; uv run pytest`;
  - in `app`: `npx vitest run` and `npx tsc --noEmit -p .`;
  - in `android-app`: `npm test`.
- One fresh review of the whole branch, then report.
- **Owner steps:**
  - the key and its secrets;
  - the first tag;
  - install on a phone, and check the plugins still work after R8;
  - the next tag installs over the old app.
- The bundle has to be rebuilt again after the merge with the redesign session's `app/` edits.
