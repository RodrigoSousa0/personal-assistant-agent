# Final acceptance run, on Rodrigo's real setup (6 December 2026)

Run this once the app is merged, before the delivery. Every step touches the owner's own accounts,
so the owner runs it; coding agents do not sign in, pair or read real accounts (AGENTS.md).
Each step says what to do, what you should see, and what to send back when it does not match.
Send back the command, the screen or its last lines, never a token, a message body or a code.

Tick a box only when you saw the expected result yourself.

## 0. Before you start

- [ ] Latest code: `git pull`, then `uv sync --locked`.
- [ ] The offline checks are green on this commit (the orchestrator posts the gate line).
- [ ] Ollama is running and the GPU is free (close games, other models).

## 1. The computer and the model

| Step | Do | Expect | If not, send |
|---|---|---|---|
| 1.1 | `uv run john doctor --load` | every line ok; the model loads and answers | the failing lines |
| 1.2 | `uv run john status` | run state, model `pa-qwen3.5-4b:8k`, sources listed | the output |
| 1.3 | `uv run john run` (leave it running), then `uv run john app` | the app opens on Today | the terminal's last 20 lines |
| 1.4 | App → More → Setup → model: switch to the Claude API, enter the key once, confirm with the code; ask John one question; switch back to local | answer in both modes; the app restarts once for each switch and you stay signed in | which switch failed and the message shown |

## 2. Sources

| Step | Do | Expect | If not, send |
|---|---|---|---|
| 2.1 Gmail | Setup → Connect email and calendar (or `uv run john onboard google`); send yourself a mail with a clear deadline ("pay the rent by Friday") | within a few minutes a suggested task on Today with the mail quoted under "Noticed" | Sources screen state and `uv run john sources gmail` |
| 2.2 Calendar | add an event for tomorrow in Google Calendar | it appears in "Today at a glance" | `uv run john sources` |
| 2.3 Calendar write | in Chat: "move <that event> to 15:00" | the event moves in Google Calendar; the task shows "read back from the provider" | the chat reply |
| 2.4 WhatsApp | Setup → Link WhatsApp, scan the QR, pick one test chat | Sources shows WhatsApp working; a message in that chat with a plan ("dinner on Saturday?") becomes a suggestion | Sources screen and `uv run john sources test whatsapp` |
| 2.5 Telegram | Setup → Link Telegram; approve the pairing (`uv run john pairing approve <code>` or the app) | `/status` in Telegram answers; an approval reaches Telegram and works with its code | the Telegram reply or error |
| 2.6 Leho (browser) | Setup → Websites → add `leho.howest.be` as course deadlines → Sign in (a John-owned Edge window opens; you sign in) → Read now | upcoming deadlines become suggested tasks; a second read adds nothing new | the reason shown (`signed_out`, `layout_changed`) |
| 2.7 Pause | `uv run john pause gmail`, then `uv run john resume gmail` | Sources shows paused, then working | the output |

## 3. Connectors

| Step | Do | Expect | If not, send |
|---|---|---|---|
| 3.1 MCP | `uv run john mcp` (and Setup → Other programs) | each configured server listed with its tools | the output |
| 3.2 Web search | Setup → Keys → Tavily; in Chat ask a question that needs the web | an answer with its source named | the chat reply |
| 3.3 Flights (flagship) | flight search on (setup section 7.3, home airport `BRU`); in the selected WhatsApp chat a contact writes "Vens passar o Natal a Lisboa? Chegamos dia 20 de dezembro." and you answer "Sim!" from your own phone (or `/accept` the invitation task in Telegram) | a travel task; after preparation, typed flight options on the task and in one Telegram notice; nothing is booked. "Natal" alone is not one certain day, and the synthetic site answers only BRU to LIS on 20 Dec 2026, so keep exactly that message | the task's "How John followed it through" |

## 4. Follow-through and memory

| Step | Do | Expect | If not, send |
|---|---|---|---|
| 4.1 Decide | on Today, answer one waiting decision with Yes and the one-use code | the decision disappears; the task records the outcome | the toast text |
| 4.2 Unknown stays unknown | (only if one happens) an action shown as "couldn't confirm" | no automatic retry; the task tells you what to check | the task page |
| 4.3 Reminder | `uv run john remind <task> <time two minutes from now, e.g. 14:32>` | the reminder arrives (app and Telegram) | `uv run john logs` |
| 4.4 Memory | in Chat: "remember that I prefer the window seat"; open Memory | the note appears under "Things to remember" with where it came from; Forget removes it after the question | the Memory screen |
| 4.5 Proof page | `uv run john task export <task>` | a page with asked, approved, sent | the output |

## 5. The phone

| Step | Do | Expect | If not, send |
|---|---|---|---|
| 5.1 Pair at home | More → Devices → Pair a phone; scan the QR on the phone | the phone opens Today; Devices lists it | the phone's message |
| 5.2 End to end | `uv run python scripts/phone_e2e.py` | every check passes | the script output |
| 5.3 Decide on the phone | answer one decision on the phone with its code | it goes through; the computer shows it answered | the phone's message |
| 5.4 Setup stays on the computer | on the phone, open Setup | "Do this on the computer", no buttons that fail | a screenshot |
| 5.5 Away from home (optional) | Setup → Advanced → Away from home → Turn on (needs Tailscale on both, same tailnet, HTTPS certificates on) and confirm with the code; on mobile data open the app | the app works over the tailnet name; no Funnel is used | the card's message |

## 6. Upkeep

| Step | Do | Expect | If not, send |
|---|---|---|---|
| 6.1 Backup | Setup → Backup → Create, then Verify | "verified" | the message |
| 6.2 Restart | stop `john run` (Ctrl-C) and start it again | tasks, approvals and sign-ins are still there | the terminal's last lines |
| 6.3 Service (optional) | `uv run john service install`, reboot, `uv run john service status` | running after the reboot | the status output |

## Known limits to say out loud at the defence

- An action whose outcome is `unknown` is never retried automatically, by design.
- Sites with a bot wall or a heavy client-side app fail closed; the owner reads them himself.
- The sign-in notice for a site is sent once; it is not retried after `known_not_sent`.
- A CLI read while `john run` is running can be refused; use the app or Telegram then.
