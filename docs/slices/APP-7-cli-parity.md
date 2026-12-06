# Slice APP-7 — the app does what the CLI does (AD-40)

Read AD-40 first; it is the contract. Three groups.

## APP-7a — controls for router commands (frontend; after APP-6 merges)

Allowed: `app/` and the rebuilt static output. Every control sends the same command line through
`POST /api/v1/chat/messages` (the `command.*` helpers in `app/src/api/harness.ts` show the pattern);
held and proposed results show the existing confirmation card. Controls:

- Task detail: due, rename, remind, wait, step (tick, skip, add), resume a waiting task, plan.
- Sources (More → Sources): pause, resume, test, senders list, exclude and include a sender.
- Tools: a Tools screen with skills (list, enable, disable, learning on), workflows (list, on, off,
  pin, delete), sites (list, add, remove, refresh), MCP servers (list, show, disable a tool, off).
- Chat: Stop, New conversation, Correct ("tell John it got something wrong"), Help.
- Memory: history of a note if the data exists (else name it as left out).

## APP-7b — desktop-only setup routes (server; can start now)

Allowed: `src/pa/appserver/` (a new module, e.g. `setup.py`, and its wiring in `api.py` and the
guard in `server.py`), `src/pa/ops/runtime.py` only to pass the services the routes need, tests,
`docs/setup.md` (the app section), `docs/slices/APP-api-v1.md` (the new routes and error kinds).
No change to core types, migrations, action policy or `uv.lock`.

- A `local_only` gate for `/api/v1/setup/*`: the request arrived on the loopback listener and is not
  a signed phone write (decide on the listener, `scope["server"]`, never a header); anything else
  gets a fixed `403 desktop_only`.
- Routes (each with a test, and the existing service functions named in the matrix; the app server
  may not import `pa.actions` or `pa.web`, so pass ports in as the chat deps do):
  - `GET onboarding` (status per section, from `onboarding_status`) and `POST onboarding/{section}`
    for sections that need no terminal (the rest point to their dedicated route below);
  - `POST doctor` (a job) and `GET jobs/{id}`;
  - `POST google/client` (a path on this computer), `POST google/consent` (a job: runs the consent
    in the desktop browser, keeps the replace-account guard);
  - `POST whatsapp/pair` (a job whose status carries the QR text for the loopback session only),
    `GET whatsapp/chats`, `POST whatsapp/chats/{id}` (exclude or include; erase as a held command);
  - `GET telegram/pairing` and `POST telegram/pairing/{code}` (approve, with the replace guard);
  - `POST secrets/{name}` for `telegram_token`, `claude_key`, `tavily_key`, `mcp:<server>:<VAR>`:
    write-only, answers `{stored: true}`, never logs or echoes the value;
  - `POST mcp` (add: name, command line, env names; confirmed with the card and one-use code showing
    the exact command; never `--yes`);
  - `GET/POST settings` (home airport; model provider, with the hosted-model disclosure and a
    confirm when switching to a hosted model);
  - `POST sources/recheck-mail`, `POST sources/{id}/disconnect` (with the Google sign-in removal
    option, confirmed);
  - `GET service`, `POST service/install|uninstall` (confirmed);
  - `POST backup` and `POST backup/verify` (jobs);
  - `GET update` (check) and `POST update` (a job, confirmed);
  - `GET memory/export` (a Markdown download, `Content-Disposition: attachment`).
- Tests: the gate refuses a `lan` read, a signed phone write and a missing session; a secret is
  stored and never appears in any response, log record or the activity line; each confirmed route
  needs its code; each job route returns a job and the job reaches a final state; no route runs a
  program or touches the network in tests (fakes only).

## APP-7c — setup screens (frontend; after APP-6 and APP-7b)

A Setup area on the desktop (More → Setup, and a first-run banner when onboarding is incomplete):
one card per onboarding section with its state and next action; Connect Gmail and Calendar; Pair
WhatsApp (QR); choose WhatsApp chats; Telegram pairing; keys (password fields, write-only); MCP
add; settings; doctor results; backups; the Windows service; update; memory export. On a paired
phone these entries are absent or say "do this on your computer". Every string in both languages.
