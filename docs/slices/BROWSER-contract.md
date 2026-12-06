# BROWSER-1 routes: the live browser and watched sites (AD-42), the contract both sides build to

Desktop-only, like every `/api/v1/setup/*` route (AD-40 rule 2): the network listener answers
`403 desktop_only` before a handler runs, and a session that is not a loopback app session gets
the same. Every body is JSON with `"schema": 1`. Errors use the existing error body and the APP-7
kinds (`desktop_only`, `job_not_found`, `setup_failed`, `job_running`, `no_confirmations`).

A **confirmed** route answers `202 {schema, confirmation_id}`; the app opens the existing
confirmation card for that id (`GET /api/v1/confirmations`, code step, answer) and the change is
made only when the owner confirms it with the one-use app code. A **job** route answers
`202 {schema, job_id}`; poll `GET /api/v1/setup/jobs/{job_id}` (APP-7 shape). One browser job runs
at a time: a second one answers `409 job_running`.

| Method and path | Request | Answer |
|---|---|---|
| GET `/api/v1/setup/browser` | — | `{sites: [Site]}` |
| POST `/api/v1/setup/browser/sites` | `{name, host, family: "course_deadlines", asset_hosts?: [host]}` | confirmed; the card shows the host, the asset hosts and the steps; confirming approves the site's workflow |
| POST `/api/v1/setup/browser/sites/{id}/sign-in` | — | job; opens a visible Edge window on the site's start page with John's own profile for that site; the owner signs in; result `{signed_in: bool}` |
| POST `/api/v1/setup/browser/sites/{id}/watch` | `{on: bool}` | `{watching: bool}` |
| POST `/api/v1/setup/browser/sites/{id}/read` | — | job; result `{items: int, state: State}` |
| DELETE `/api/v1/setup/browser/sites/{id}` | — | confirmed; removing the site deletes its browser profile folder (its saved sign-in) and stops watching |

`Site` is
`{id, name, host, family, approved: bool, signed_in: bool|null, watching: bool, last_read_at: string|null, state: State, items: int}`:

- `id`: `site_` plus hex; `name`: the owner's short name (1 to 40 printable characters, unique);
  `host`: a plain lower-case hostname (`leho.howest.be`); `family`: `"course_deadlines"`.
- `approved`: the site's workflow is approved (a site added from the app is approved by its
  confirmation; fixture mode approves the synthetic one at start).
- `signed_in`: `true` after a read that got past the start page, `false` after a read that met a
  login page, CAPTCHA or second-factor prompt, `null` before the first read or after a layout
  change.
- `watching`: John replays the site every 30 minutes while `john run` runs.
- `last_read_at`: UTC RFC 3339 (`2026-12-06T10:00:00Z`) of the last read, or `null`.
- `State`: `"ok" | "signed_out" | "layout_changed" | "never_read"`. On `signed_out` the owner is
  told once ("Sign in to <name> again"); signing in and the next good read clear it.
- `items`: deadlines seen by the last good read.

Request rules: `name` and `host` are required strings; `host` must be a plain hostname (no
scheme, port, path or user part) and not an address; at most three `asset_hosts`, each a plain
hostname, none equal to `host`. A bad body is `400 bad_body`; a name already used or a refused
host is `409 setup_failed`; an unknown `{id}` is `404 not_found`.

CLI parity: `john sites browser` lists the same rows, `john sites watch <name> on|off`,
`john sites sign-in <name>` and `john sites read <name>` do the same as the routes.
