# AD-41: The app away from home, through the owner's tailnet (advanced)

- **Status:** adopted by Rodrigo on 6 December 2026 ("Also Tailscale (advanced)"), built in slice
  APP-8.
- **Background:** the review of 6 Dec (orchestrator notes): port forwarding exposes the app to the
  internet (OpenClaw's exposed-panel incidents); tunnels such as Cloudflare or ngrok let a third party
  read the traffic; a relay of our own is against local-first. Tailscale (or a self-hosted Headscale)
  connects only the owner's own devices, encrypts end to end with WireGuard, opens no port, and
  gives the PC an HTTPS name. The simple default away from home stays Telegram (AD-40 rule 0);
  this is the advanced option for an owner who wants the full app anywhere.
- **Unchanged:** AD-39 (device tokens, signed writes, unsigned writes refused, desktop-only device
  management) and AD-40 (setup routes desktop-only); no cloud of ours; no port opened on the router.

## Design

1. **A remote listener.** When remote access is on, John binds a third listener on `127.0.0.1` at a
   separate port (`PA_APP_REMOTE_PORT`, default the app port + 1). `tailscale serve` forwards the
   tailnet's HTTPS to it. A request on this listener gets exactly the rights of the home-network
   listener (AD-39): reads with a device token, writes only when signed, no `/setup`, no device
   management, no desktop session. The listener is identified from the accepted socket
   (`scope["server"]`), never from a header, so a request forwarded through Tailscale can never be
   taken for the desktop.
2. **Host and origin.** On the remote listener the accepted `Host` and `Origin` are the PC's tailnet
   HTTPS name (`<machine>.<tailnet>.ts.net`, read from `tailscale status --json`), nothing else.
3. **Pairing works everywhere.** While remote access is on, the pairing QR names the tailnet HTTPS
   address, so a phone paired once reaches John at home and away. A phone paired on the home network
   keeps working at home. The phone needs the Tailscale app, signed in to the same tailnet.
4. **Turning it on (desktop only, Advanced).** A setup card checks Tailscale: installed, signed in,
   HTTPS certificates enabled for the tailnet, the machine's name. "Turn on" runs `tailscale serve`
   for the remote port after the confirmation card shows the exact command; "Turn off" removes it.
   The commands are fixed by code; nothing from a request or a model chooses the program, its
   arguments or the port.
5. **HTTPS benefits.** Over the tailnet the app has a secure context: it can be installed as an app
   and the phone may keep its key with WebCrypto (non-extractable) instead of `localStorage`; the
   plain-HTTP limit of AD-39 does not apply there.

## Known limits

- Tailscale's coordination service learns which devices belong to the tailnet (not the traffic); an
  owner who wants none of that can use Headscale.
- The owner installs Tailscale on the PC and the phone and signs in once; John cannot do that for
  them.
