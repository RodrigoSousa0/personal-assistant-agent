# APP-7 setup routes: the contract both sides build to

Desktop-only (`local_only`, AD-40 rule 2). Every body is JSON with `"schema": 1`. Errors use the
existing error body; new kinds: `desktop_only` (403), `job_not_found` (404), `setup_failed` (409).
A confirmed route answers `202 {schema, confirmation_id}`: the app shows the existing confirmation
card for that id (`GET /api/v1/confirmations`, code step, answer); the effect runs when confirmed.
A job route answers `202 {schema, job_id}`; `GET /api/v1/setup/jobs/{job_id}` answers
`{schema, job_id, kind, state: "running"|"done"|"failed", detail: string|null, result: object|null}`.

| Method and path | Request | Answer |
|---|---|---|
| GET `/api/v1/setup/onboarding` | — | `{sections: [{name, title, state: "done"|"todo"|"blocked", next: string|null}]}` |
| POST `/api/v1/setup/doctor` | — | job; result `{checks: [{name, ok: bool, detail}]}` |
| POST `/api/v1/setup/google/client` | `{path}` | `{stored: true}` |
| POST `/api/v1/setup/google/consent` | `{replace_account: bool}` | job; result `{account: string}` |
| POST `/api/v1/setup/whatsapp/pair` | — | job; while running `result: {qr: string|null}` (the QR text to draw), done `result: {linked: true}` |
| GET `/api/v1/setup/whatsapp/chats` | — | `{chats: [{id, name, kind: "group"|"person", excluded: bool}]}` |
| POST `/api/v1/setup/whatsapp/chats/{id}` | `{excluded: bool, forget: bool}` | `{excluded}` or confirmed (when `forget`) |
| GET `/api/v1/setup/telegram/pairing` | — | `{requests: [{code, name, asked_at, expires_at}], paired: string|null}` |
| POST `/api/v1/setup/telegram/pairing/{code}` | `{replace: bool}` | confirmed |
| POST `/api/v1/setup/secrets/{name}` | `{value}` (name: `telegram_token`, `claude_key`, `tavily_key`, `mcp:<server>:<VAR>`) | `{stored: true}` (never the value) |
| POST `/api/v1/setup/mcp` | `{name, command: [string], env: {NAME: value}, secret_env: [NAME]}` | confirmed (the card shows the exact command) |
| GET `/api/v1/setup/settings` | — | `{home_airport: string|null, provider: "local"|"anthropic", active_provider: "local"|"anthropic", restart_needed: bool, model: string, claude_key_stored: bool, hosted_disclosure: string}` (`provider` is the saved one) |
| POST `/api/v1/setup/settings` | `{home_airport?, provider?}` | `{saved: true}`, or `{saved: true, restart_needed: true}` when the saved provider waits for a restart; confirmed when switching to `anthropic` (needs a stored Claude key: `409 claude_key_first`, reason `setup_failed`) |
| POST `/api/v1/setup/restart` | — | confirmed; `john run` stops gracefully and starts again in the same process with the saved settings, app sessions kept (a live restart, not a hand-off to a launcher; added by APP-7b: the provider takes effect at the restart, AD-34) |
| POST `/api/v1/setup/sources/recheck-mail` | — | job; result `{removed: int}` |
| POST `/api/v1/setup/sources/{id}/disconnect` | `{remove_google_signin: bool}` | confirmed |
| GET `/api/v1/setup/service` | — | `{installed: bool, state: string|null}` |
| POST `/api/v1/setup/service/{action}` | action `install`/`uninstall` | confirmed |
| POST `/api/v1/setup/backup` | — | job; result `{path, verified: bool}` |
| POST `/api/v1/setup/backup/verify` | `{path}` | job; result `{ok: bool, detail}` |
| GET `/api/v1/setup/update` | — | `{current, available: string|null}` |
| POST `/api/v1/setup/update` | — | confirmed (`202 {schema, confirmation_id}`, no job ID); the update runs as a job once confirmed, and the app reads `GET update` again after the card |
| GET `/api/v1/setup/memory/export` | — | `text/markdown` download (`Content-Disposition: attachment`) |
