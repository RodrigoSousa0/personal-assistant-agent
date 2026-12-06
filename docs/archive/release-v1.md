# John AI v1.0.0

Release notes for the first complete version, 9 November 2026. It is the state of integration
commit `c048922` plus the documentation commit that adds this page. Dated evidence is in
[delivery/status.md](../delivery/status.md); this page summarises it and never adds to it.

## What v1 is

A local, proactive personal assistant for one owner on one Windows 11 machine. It reads the
sources you select (Gmail, Calendar, selected WhatsApp chats), notices obligations, prepares the
next step and tells you on your own Telegram bot or in the `john` terminal. The model runs on the
local GPU through Ollama; nothing personal leaves the machine except calls to Google, Telegram and
the linked-device connection. A consequential action waits for your exact approval; there is no
payment capability and no booking.

Set it up with [setup.md](../setup.md) (one-command installer, then `john onboard`). It is complete
and runnable, not perfect: see the limitations below.

## What works, and on what evidence

- **Offline evidence.** On `9804b53` (the D11.9c+d gate) ruff, format and pyright were clean and
  the integration suite had 4,943 passed, 52 skipped. `c048922` adds D4.17k (plain answers when
  something is not set up) on top; these counts are for `9804b53`, not for `c048922`.
- **Laptop evidence, 8 November 2026** (status.md, "Laptop acceptance evidence"): the seven GPU
  probes, Google consent and the Gmail and Calendar read probes, backup and restore, `john doctor
  --load`, the real-model digest and 20 of 21 real-model chat cases in each of three runs.
- Everything else is covered by offline tests with fakes and by synthetic fixtures. That is not a
  live claim.

## New since the 3 November standing

- Gmail rate-limit diagnostics and pacing.
- Triage fit for long emails.
- Bulk-mail filter and sender exclude list.
- Background-only memory.
- The skill learner with Undo.
- The workflow switch-on tap and development validator.
- Honest capability answers.
- The v2 terminal (skins, banner, interactive session, menus).
- The Google dead sign-in fix.

## Owner-run steps not yet done

These need an account, a phone or a decision only the owner can give. None of them has passed.

- WhatsApp pairing (`john whatsapp pair`) and a first live sync.
- Entering the Tavily key (`john onboard web`) and one live web search.
- A real calendar write and a reply test from the owner chat.
- The public site check (a trusted site read on a real address).

## Known limitations

The long-standing ones are in [limitations.md](../limitations.md). New for v1:

- GitHub CI minutes are exhausted for November, so the local gate is the evidence.
- Ollama 0.40.15 gives intermittent fast `model_unavailable` errors; restarting Ollama clears it.
- The template wording is fragile on the 4B model: rerun the local tests after editing a template.
- Esc stops waiting in the terminal but does not cancel the model call.
- The Undo and Switch-on buttons expire after 10 minutes or on a restart.
- Triage quality on cut emails is not measured.
- The D8 promotion evidence is separate from the development validator.
