# AD-42: The live browser, and sites John watches through learned workflows

- **Status:** adopted by Rodrigo on 6 December 2026, built in slices BROWSER-1 (server) and
  BROWSER-2 (app). Owner request, in his words: "Make the proper browser work, it should synergise
  with learned workflows." Asked in reply to: Leho and other browser-only sources were planned
  (X3) but only a synthetic Leho page existed.
- **Amends:** AD-13 and D5.4 (no live site admitted) for the sites the owner adds here; AD-25
  "development uses only synthetic sites". **Unchanged:** AD-25's closed step list, replay with no
  model call, owner approval of hosts, path templates, outbound fields and effect steps; H-4 (the
  model chooses no URL); AD-35 (`use(web_workflow)` adds no browser capability); Leho stays
  browser-only (no Canvas API or calendar feed); payment never.

## Decision

1. **One browser, two modes.** The existing `FixtureBrowser` boundary (route map, main-frame GET
   only to approved hosts, no downloads, no extra tabs, step and time limits, boundary events fail
   closed) gains a live mode. Live mode runs the installed Edge through Playwright with a
   **persistent profile that John owns** under the data folder (`browser/<site>`), one per site.
   It never opens the owner's everyday Edge profile. Requests may go only to the site's approved
   host and to the asset hosts approved with it. Everything else is aborted and recorded.
2. **The owner signs in, never John.** "Sign in to <site>" (desktop only) opens that profile in a
   visible window on the site's start page. The owner signs in, including any second factor. John
   never sees, types or stores the password. The run is done when the owner closes the window or
   John sees the approved start page signed in. Replays run headless on the same profile.
3. **A login page, CAPTCHA or second-factor prompt stops the read.** The result is
   `source_unavailable` with the reason `signed_out` (or `layout_changed` when no locator rung
   matches). The owner is told once: "Sign in to Leho again". Nothing is guessed from a partial
   page.
4. **Sites are learned workflows.** A watched site is an approved AD-25 workflow whose last step is
   `extract_list` into a typed record. Leho ships as a bundled workflow for the family
   `course_deadlines` (record `LehoItem`: item id, title, due window, course), approved by the owner
   exactly like the bundled flight workflow (personal mode: the owner approves, with the host they
   type, e.g. `leho.howest.be`). Any other site the owner wants watched for deadlines is taught the
   AD-25 way: owner demonstration or owner-started discovery, then approval. Locator fixes heal
   through honing on stored snapshots, as today.
5. **Watching is a source.** The owner turns "Watch for deadlines" on for an approved extract
   workflow. While `john run` runs, a code-owned job replays it on a schedule (default every 30
   minutes, at most one browser job at a time, never inside a database transaction). Each record
   becomes a staged source event keyed by site and item id, with a content hash, through the same
   publication, change gate and ledger path as Gmail: a new or changed deadline proposes or
   revises an obligation, an unchanged one costs no model call, a removed one is a tombstone.
6. **Learned workflows can use it.** A watched site's workflow is a read tool for the chat agent
   (`site_read(name)`, by name from the owner's approved list, no URL) and an AD-35 `use(...)`
   step, so a learned action workflow can compose "read Leho, then plan study time". It adds no
   capability: it is the same approved replay.

## Known limits

- Sites with bot walls or heavy client-side apps may fail closed; the owner then reads them
  himself. Asset hosts a site needs are approved once with the site; a new one fails closed until
  the owner approves it.
- A John-owned profile holds the site's session cookies at rest under the data folder, protected
  like the rest of it (volume encryption in personal mode). Removing the site deletes its profile.
