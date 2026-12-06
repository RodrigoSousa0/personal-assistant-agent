# AD-39: The paired phone, with signed writes

- **Status:** adopted by Rodrigo on 5 December 2026 ("Signed writes"), built in slice APP-4.
- **Owner request, in Rodrigo's words (5 Dec):** "audit the app even more and try to find ways to
  make it more unique than other similar products ... specially the phone app part, try to improve
  on that". Asked what a paired phone may do, he chose signed writes over read-only and over a
  hand-off to the PC.
- **Builds:** AD-36 section 3, item 2 (phone on home Wi-Fi after QR pairing), slice APP-4.
- **Amends:** AD-38 N1. A `lan` session still never writes **unless the request is signed by a
  paired device** as below; an unsigned write on the network listener is refused before any route runs.
- **Unchanged:** the exact one-use approval (action ID + payload hash + nonce, the app's one-use
  code); owner identity from trusted configuration, never a request field; no CORS, the CSP, the
  `Host` and origin checks; loopback-only pairing and device management; no cloud relay, no push
  service, no telemetry.

## Why

Every comparable assistant reaches the phone through someone's cloud (Instinct, ChatGPT) or by
exposing its control panel to a network (OpenClaw's exposed panels were a 2026 incident class;
Hermes had a dashboard-token CVE from a permissive origin check). John's phone app stays on the
home network, pairs by QR code, and every change it makes is signed by that phone, so the change
can be proved to come from the paired device even on plain HTTP.

## Design

1. **Pairing (loopback only).** In the desktop app, "Pair a phone" starts the network listener on
   the PC's private address (RFC 1918 only, never a public one) and shows a QR code for
   `http://<lan-address>:<port>/pair#c=<code>&s=<secret>`. `code` (one-use, five minutes) and
   `secret` (32 random bytes) are made by the server. Five misses against a live code burn that
   code; misses with no live code count for nothing, and there is no longer lock: guessing cannot
   succeed without the secret, and an hour's lock would only let anyone on the Wi-Fi keep the
   owner from pairing (security review, 5 Dec).
2. **The key never crosses the network.** Browsers do not send the fragment after `#`. The phone
   reads `c` and `s` from it, derives `key = HMAC-SHA256(s, "john-device-key-v1")`, and sends
   only `{code, label, proof}` where `proof = HMAC-SHA256(key, "pair:" + code)`. The server, which
   knows `s`, derives the same key, checks the proof, and answers with a device ID and a device
   bearer token (32 random bytes). The key (needed to verify) goes in the keyring through the
   existing secret store; the device ID, label, the token's hash and the paired and last-seen times
   go in a device list in the data folder (no key or token in it). `secret` is forgotten once
   paired. In fixture mode the store is the in-memory one the tests already use.
3. **Reads** carry the device bearer token, as AD-36 says. Someone on the same Wi-Fi can read them
   (the known limit of plain HTTP stays, and the Devices screen says so).
4. **Writes** from a `lan` session carry three headers:
   - `X-John-Device`: the device ID;
   - `X-John-Time`: the request time, RFC 3339 UTC; refused outside ±120 s of the server clock or
     earlier than the listener's start;
   - `X-John-Signature`: base64url `HMAC-SHA256(key, method "\n" path "\n" time "\n" nonce "\n"
     sha256(body))`, with `X-John-Nonce` (16 random bytes, base64url) remembered per device for
     ten minutes and refused if seen again.

   A valid signature from a paired, unrevoked device that matches the bearer token's device makes
   the write act as a loopback app write: chat turns, commands, confirmations and approvals, each
   with every check it already has (the approval still needs its one-use code and binds action ID,
   payload hash and nonce). A write without a valid signature (headers missing included) gets a fixed `401` before any route runs, so no unsigned `lan` turn is ever stored or recalled (AD-38 S5); reads keep the bearer token only.
5. **Revoke and stop.** The Devices screen (loopback only) lists devices with label, paired and
   last-seen times, and revokes one. Revoking deletes its token hash and key at once. With no paired
   device left, the network listener stops.
6. **Phone app.** A web app manifest, icons and theme colour so the app can be added to the home
   screen; the pairing page; the signing client. The phone has no secure context on plain HTTP, so
   `crypto.subtle` is not available: HMAC-SHA256 comes from an audited library (`@noble/hashes`),
   and the key lives in the origin's `localStorage`.

## Known limits

- `POST /api/v1/pair` is the one unsigned write that reaches a route: it needs the QR secret's
  proof instead of a signature.
- The QR link holds the secret the key is derived from: a screenshot or a scanner's history of it,
  together with the device token, can sign. Keep the five-minute window, and revoke the phone if
  the link was shared.
- An attacker who can tamper with the home network (not only listen) could serve the phone a
  changed app over plain HTTP and so learn the key; the app says to pair only on a trusted network.
- Plain HTTP: reads on the home network can be read by anyone on the same Wi-Fi; writes cannot be
  forged or replayed. A pinned certificate is a later step.
- A phone that is lost or whose storage is copied can sign until it is revoked from the Devices
  screen.
- No notifications to the phone: that would need a push service run by Apple or Google.
