# Slice APP-4 — the paired phone, with signed writes

| Field | Value |
|---|---|
| Package / tasks | APP-4 (AD-36), under AD-39 (amends AD-38 N1) |
| Human owner / reviewer | Rodrigo; orchestrator reviews; security-reviewer before merge |
| Base commit | `HEAD` of `main` after AD-39 is committed |
| Branches | `slice/app-4a-pairing-server` (backend), `slice/app-4b-phone-app` (frontend) |
| Mode | fixture only in tests; no real network in tests beyond loopback |

**Goal:** the owner pairs a phone by QR code on the home network, uses the full app on it, and
every change made from the phone is signed by that device (AD-39).

Read AD-36 section 3 and AD-39 in full first; AD-39 is the contract both builders share. The two
groups run in parallel and must not touch each other's paths.

## Group A — server (`slice/app-4a-pairing-server`)

Allowed paths: `src/pa/appserver/` except `static/`, `src/pa/ops/` only for the listener lifecycle
in the supervisor and the device store's secret-store wiring, `src/pa/cli/` only if `john app`
needs a flag, tests, `docs/setup.md` (the app section).

1. **Device store:** devices file in the data folder (ID, label, token hash, paired, last seen);
   keys in the secret store (keyring; in-memory in fixture mode and tests).
2. **Pairing routes:** loopback-only `POST /api/v1/devices/pairing` (start: makes `code` and
   `secret`, starts the LAN listener, returns the QR URL), `GET /api/v1/devices` and
   `DELETE /api/v1/devices/{id}` (loopback only); `POST /api/v1/pair` on the LAN listener (code +
   label + proof → device ID + token). One-use code, five minutes, five failures lock an hour.
3. **LAN listener:** binds only to the PC's RFC 1918 address (never `0.0.0.0`, never public),
   starts on a pairing start or at `john run` start when a device is paired, stops when none is left.
   Same app, same guards (Host against the bound addresses, origin rule, CSP, no CORS).
4. **Signed writes:** verify `X-John-Device`, `X-John-Time` (±120 s, not before listener start),
   `X-John-Nonce` (one-use per device, ten minutes), `X-John-Signature` exactly as AD-39 item 4,
   with constant-time comparison; the device must match the bearer token's device. A valid
   signature lifts the N1 refusal for that request only (chat turns, commands, confirmations,
   approvals); every existing check still runs. Unsigned or bad: the existing N1 answer, plus a
   fixed 401 for a bad signature. Record which device acted in the activity log.
5. **Tests (each failing without its fix):** pairing happy path; code reuse, expiry, five failures
   lock; proof wrong; the key and token never appear in any response after pairing except the
   token once; listener never binds a public or wildcard address; signed write accepted; bad
   signature, stale time, replayed nonce, other device's signature, revoked device all refused;
   unsigned `lan` write still refused as N1; approval from the phone still needs its one-use code;
   revoke stops the listener when it was the last device.

## Group B — phone app (`slice/app-4b-phone-app`)

Allowed paths: `app/` (source, tests, `package.json`, `package-lock.json`, `public/`),
`src/pa/appserver/static/` (rebuilt output only), `THIRD_PARTY_NOTICES.md` (rows for added
packages).

1. **Desktop:** More → Devices: "Pair a phone" shows the QR code (drawn in the browser from the URL
   the server returns; re-add a small QR encoder package, e.g. `qrcode`), a countdown for the code,
   the device list with label, paired and last seen, Revoke with a confirm, and a one-line note on
   the plain-HTTP limit. Shown only on a loopback session.
2. **Phone pairing page** at `/pair`: reads `c` and `s` from the fragment, asks for a device label,
   derives the key and proof per AD-39 item 2 with `@noble/hashes` (no `crypto.subtle`: not a
   secure context), stores device ID, token and key in `localStorage`, clears the fragment from the
   address bar, then opens Today.
3. **Signing client:** every write from a paired phone adds the AD-39 headers (time, nonce, base64url
   signature over method, path, time, nonce, sha256 of the exact body bytes sent). Reads send the
   bearer token only. A 401 for a bad signature or a revoked device shows "This phone is no longer
   paired" with how to pair again.
4. **Home screen:** a web app manifest (name, short name, icons from the kept app icon, theme and
   background colour, `display: standalone`, start URL `/#/today`), `apple-touch-icon` and the
   iOS web-app meta tags.
5. **Tests (Vitest):** the signature for a fixed key, time, nonce and body matches a vector the
   server tests also pin (put the same vector in both: key, inputs and expected base64url output);
   the pairing page derives the documented proof and never sends `s`; writes carry the headers and
   reads do not; the not-paired screen on 401. Rebuild and commit the static output; `npm run
   typecheck`, `npm test`, `npm run check-build` pass.

## Shared test vector (both groups pin it)

Use `secret = 32 bytes of 0x01`, `code = "ABC123"`, `time = "2026-12-05T10:00:00Z"`,
`nonce = "AAAAAAAAAAAAAAAAAAAAAA"`, `method = "POST"`, `path = "/api/v1/chat/turns"`,
`body = {"text":"hello"}` (those exact bytes). Each group computes the key, proof and signature
from AD-39's formulas in its own language and asserts the other group's values are equal: the
orchestrator checks both match before merging.

## Out of scope

Push notifications; HTTPS or certificate pinning; offline caching on the phone; more than one
owner.
