# AD-40: The app does what the CLI does

- **Status:** adopted by Rodrigo on 6 December 2026, built in slices APP-7a (buttons for router
  commands), APP-7b (desktop-only setup routes) and APP-7c (setup screens).
- **Owner request, in Rodrigo's words (6 Dec):** "the app should be able to setup and change
  sources, and do everything the cli can do dont forget."
- **Background:** a command-by-command matrix of 6 Dec (orchestrator notes): almost every daily
  command is reachable from the app only by typing it in Chat; setup, secrets, sources connection,
  onboarding and maintenance are not reachable at all.
- **Unchanged:** owner identity from trusted configuration; the exact one-use approval; held
  commands and proposals with their one-use app code (`held_commands.behaviour`); no model-facing
  path may fill a setup form; AD-39's signed phone writes.

## Rules

0. **Simple by default (the teachers: "your grandma should be able to use John AI").** The daily
   things (what needs me, yes or no, ask John, what is coming) need no technical word and one obvious
   action each. Everything else in this record lives behind an "Advanced" entry, collapsed by
   default, in plain language (for example "Things John learned to do", "Other programs"). Parity
   means the app can do what the CLI does, not that every screen shows it.
1. **Every router command gets a control.** What the shared router already runs from the app's chat
   (task edits, plan, pause and resume, sources test and senders, skills, workflows, sites, MCP read,
   disable and off, correct, new, stop, help) gets a button or form that sends the same command line
   through `POST /api/v1/chat/messages`, so the parity test keeps covering it. No new write path.
2. **Setup and secrets are desktop-only.** A new route family under `/api/v1/setup/` answers only a
   loopback session that is not a signed phone write: AD-39 makes a signed phone write count as
   loopback, and this family is the one exception, checked on the request's listener, never on a
   header. It covers: onboarding status and running a section; doctor; Google client import (a file
   path chosen on the desktop) and consent (run on the desktop's own browser, polled); WhatsApp
   pairing (the QR shown only to the loopback session, polled) and chat selection; Telegram pairing
   requests and approval; secrets (Telegram token, Claude key, Tavily key, an MCP server's secret
   variables); MCP add; settings (home airport, model provider with the hosted-model disclosure);
   recheck mail; disconnect with the Google sign-in removal; the Windows service; backup create and
   verify; update check and update; memory export as a download.
3. **Secrets are write-only.** A secret field is a password input posted once to a route that stores
   it through the secret store and answers only whether it was stored. The value is never echoed,
   logged, kept in app state or sent through chat (chat keeps refusing secret shapes).
4. **Asks first, as the CLI does.** Whatever the CLI confirms (MCP add, service install and
   uninstall, disconnect, pairing approval, chat exclusion with erase, update, provider switch to a
   hosted model) is confirmed in the app with the existing confirmation card and one-use code, and
   shows exactly what will happen (the command line, the hash, the disclosure).
5. **Long steps are jobs.** Update, backup, the model load check, consent and pairing return a job
   the app polls; nothing blocks the server's event loop.
6. **Stays in the CLI, on purpose:** `uninstall` (the app would remove itself mid-action and could not
   report the result; with `--delete-data` it is irreversible), `backup restore` and `recovery
   release` (they replace or unhold the live database under the running server), `run` (it hosts the
   app), `sync --now` (refused while `john run` runs), and the developer tools `probe`, `eval` and
   `fixture`. The app's About screen names them and the command to run.
7. **The phone** (a signed device) gets every rule-1 control; rule-2 routes refuse it with a fixed
   answer that says to use the computer.
