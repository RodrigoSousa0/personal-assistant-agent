# AUDIT6-TG: what the owner reads in Telegram


Every text below was rendered by the real code path named above it, in the offline test worlds (`tests/integration/test_flagship_join.py`, `d6_support`, the Telegram loop rig). Synthetic data only. The texts are shown as they are after the AUDIT6-TG fixes. Telegram messages carry no `parse_mode`: the only styling is code-computed entities (bold, code, `date_time`) and the inline buttons. A `date_time` entity is drawn by the client in the owner's language; the clock times in the text are Europe/Brussels.


## 1. Flagship: a WhatsApp chat about Christmas becomes a travel task


### 1a. New-task notice (sent first)
Code path: `pa.channel.previews.render_new_task_notice`, sent by `pa.channel.new_task_notices.deliver_new_task_notices`.


```text
✈️ New task · due 2026-12-20
Christmas in Lisbon
[buttons: ✅ ⏰ ℹ️]
```

### 1b. Prepared notice (sent when the preparation finishes)
Code path: `pa.channel.prepared_notices.render_prepared_notice` with `pa.workflows.research.option_lines`, sent by `pa.ops.prepare`.


```text
✈️ Task prepared · more context needed
Still open: calendar availability

3 flights · BRU → LIS · 2026-12-20 · one-way
1. 07:00–10:00 · direct · 120.00 EUR · Synthetic Air
2. 07:30–10:30 · direct · 121.00 EUR · Synthetic Air
3. 08:00–11:00 · direct · 122.00 EUR · Synthetic Air

Seen 2026-10-26 07:31 · availability not confirmed
Book at flights-a.fixture.invalid (demo site). Nothing is booked.

/why #cfeeaa
```

## 2. A new task for a message that asks something with a date


Code path: `render_new_task_notice` through `deliver_new_task_notices` (the `tests/integration/test_new_task_notice.py` world; its date is unclear).


```text
✈️ New task · date unclear
Travel home for Christmas
```

A proposed (invited) task uses the same renderer with the headline `Suggested task`. When the hourly cap holds notices back, `render_new_task_overflow` says:


```text
🆕 +3 more new tasks

/tasks
```

## 3. Approval request, command replies, reminders


### 3a. Approval request
Code path: `pa.channel.previews.render_approval_request` (a calendar move proposed through the action service). The message also carries Confirm and Cancel buttons (`pa.channel.confirmations`).


```text
👉 Waiting for your approval
Nothing has changed yet. Only the exact approve line approves; “yes” is not enough.

Move: Dinner to 2026-12-26 19:00–21:00

Valid until 2026-10-25 08:10
Approve: /approve act_21b0b8305317457b8be73747ba18955c sha256:c9463cfde94b4deaf8d0ddf3b410faba8dff9a782e87fe279bd9b0bdab0ff874 m32D0ZALh_2-L1x6GgZO-jLx
Deny: /deny act_21b0b8305317457b8be73747ba18955c
```

### 3b. Command replies
Each is the reply the real router, loop and handler sent to the fake Bot API. A reply to a bare command is listed first, then the same command with its argument.


#### `/deny`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with an action ID)


```text
✖️ Denied — it will not be proposed again unchanged
act_c0aeb1267b6441f0a5246a3d5dae547d
```

#### `/approve`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with its arguments)


```text
✅ Approved — it is ready to send
act_21b0b8305317457b8be73747ba18955c
```

#### `/approve`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with its arguments)


```text
⚠️ That message cannot be used as a command.
It may be a repeat, forwarded, quoted, edited, or not matching the request.
```

#### `/approve`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with its arguments)


```text
⚠️ I did not understand that.

Try /tasks, /status or /help. Everything else you can just tell me.
```

#### `/status`
Code path: `OwnerCommandHandler._status` in `pa.channel.commands`, counts from `pa.channel.status`


```text
Status · not running

Sources · 4 active
Demo calendar · ok
Demo chat · ok
Demo chat · ok
Telegram · ok

Tasks · 1 open · 1 waiting for you
Approvals · 0 waiting
```

#### `/tasks`
Code path: `OwnerCommandHandler._tasks` in `pa.channel.commands`


```text
Open tasks · 1
1. Travel home for Christmas
   no date · 0/5 · #0f68b1

Proposed · 1
2. Dana invites you to a synthetic dinner
   2026-10-30 · #5f5634

/done #0f68b1  /accept #5f5634  /dismiss #5f5634
```

#### `/help`
Code path: the help text in `pa.channel.commands`


```text
Hi, I'm John AI. I read your selected sources and keep your tasks.

Ask me about your day, for example “What time is my meeting today?”, or tell me what to do: “remind me to call the dentist Friday at 10”, “accept that task”, “move my 3pm to 4pm”.

/tasks · open and proposed tasks
/status · how things are
/why <id> · the evidence
/accept <id> · keep a proposed task
/dismiss <id> · drop it
/done <id> · finish a task
/snooze <id> <when> · move a reminder
/remind <id> <when> · one more reminder
/due <id> <when> · change the due date
/rename <id> <title> · change the title
/wait <id> · waiting for someone else; /resume #<id> takes it back
/plan <id> · the steps; /step <id> <n> done|skip or add <text>
/skills · the skills I have; /skills disable <skill> turns one off
/workflows · what I learned to do; /workflows off <name> turns one off
/memory · what I remember about you; /memory forget <id> removes one
/tools · sources, skills, sites, web search and MCP tools
/sources · your connected sources; /sources senders lists excluded senders
/mcp · connected MCP servers and tools
/sites · the web sites I may read
/stop · stop the current answer
/new · start a new conversation
/forget chat · erase our conversation
/pause <source> · stop reading a source
/resume <source> · read a paused source again
/correct <text> · fix something I got wrong
/approve and /deny · answer an approval request
/help · this list
```

#### `/status`
Code path: `OwnerCommandHandler._status` in `pa.channel.commands`, counts from `pa.channel.status`


```text
Status · not running

Sources · 4 active
Demo calendar · ok
Demo chat · ok
Demo chat · ok
Telegram · ok

Tasks · 1 open · 1 waiting for you
Approvals · 0 waiting
```

#### `/tasks`
Code path: `OwnerCommandHandler._tasks` in `pa.channel.commands`


```text
Open tasks · 1
1. Travel home for Christmas
   no date · 0/5 · #0f68b1

Proposed · 1
2. Dana invites you to a synthetic dinner
   2026-10-30 · #5f5634

/done #0f68b1  /accept #5f5634  /dismiss #5f5634
```

#### `/why`
Code path: `OwnerCommandHandler._why` in `pa.channel.commands`, trail from `pa.obligations.trail`


```text
ℹ️ Why this task
State · proposed
Seen in 1 message
• 2026-10-24 19:05

Trail · 3 entries
• 2026-10-24 19:05 · message from Demo chat
• 2026-10-24 19:05 · a message made this task
• 2026-10-24 19:05 · task created as proposed
• Not recorded: chat, owner facts, skill learning, briefing

#5f5634
```

#### `/why`
Code path: `OwnerCommandHandler._why` in `pa.channel.commands`, trail from `pa.obligations.trail`


```text
Send /why <id> to see the evidence behind a task. Tap a line to copy it.

/why #0f68b1 · no date
/why #5f5634 · 2026-10-30
```

#### `/approve`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with its arguments)


```text
Approving needs the whole Approve line from the approval request John AI sent you: /approve <action id> <hash> <nonce>. Tap that line in the request to copy it, then send it as it is.

Nothing waits for your approval right now.
```

#### `/deny`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with an action ID)


```text
Send /deny <action id> to refuse a prepared change.

Nothing waits for your approval right now.
```

#### `/accept`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with a task handle)


```text
Send /accept <id> to keep a proposed task. Tap a line to copy it.

/accept #5f5634 · 2026-10-30
```

#### `/dismiss`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with a task handle)


```text
Send /dismiss <id> to drop a proposed task. Tap a line to copy it.

/dismiss #5f5634 · 2026-10-30
```

#### `/done`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands`


```text
Send /done <id> to finish a task. Tap a line to copy it.

/done #0f68b1 · no date
```

#### `/snooze`
Code path: `pa.channel.bare_commands`


```text
Send /snooze <id> <when> to move a reminder, for example /snooze <id> tomorrow 9am or /snooze <id> in 2 hours. Tap a line, then add when.

/snooze #0f68b1 · no date
```

#### `/bogus`
Code path: `pa.channel.inbound.REFUSAL_TEXT` (invalid input)


```text
⚠️ I did not understand that.

Try /tasks, /status or /help. Everything else you can just tell me.
```

#### `hello`
Code path: free text goes to the chat agent; the rig has none, so the router sends the help text


```text
Hi, I'm John AI. I read your selected sources and keep your tasks.

Ask me about your day, for example “What time is my meeting today?”, or tell me what to do: “remind me to call the dentist Friday at 10”, “accept that task”, “move my 3pm to 4pm”.

/tasks · open and proposed tasks
/status · how things are
/why <id> · the evidence
/accept <id> · keep a proposed task
/dismiss <id> · drop it
/done <id> · finish a task
/snooze <id> <when> · move a reminder
/remind <id> <when> · one more reminder
/due <id> <when> · change the due date
/rename <id> <title> · change the title
/wait <id> · waiting for someone else; /resume #<id> takes it back
/plan <id> · the steps; /step <id> <n> done|skip or add <text>
/skills · the skills I have; /skills disable <skill> turns one off
/workflows · what I learned to do; /workflows off <name> turns one off
/memory · what I remember about you; /memory forget <id> removes one
/tools · sources, skills, sites, web search and MCP tools
/sources · your connected sources; /sources senders lists excluded senders
/mcp · connected MCP servers and tools
/sites · the web sites I may read
/stop · stop the current answer
/new · start a new conversation
/forget chat · erase our conversation
/pause <source> · stop reading a source
/resume <source> · read a paused source again
/correct <text> · fix something I got wrong
/approve and /deny · answer an approval request
/help · this list
```

#### `/accept`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with a task handle)


```text
👍 Accepted — it is now an open task
#5f5634
```

#### `/why`
Code path: `OwnerCommandHandler._why` in `pa.channel.commands`, trail from `pa.obligations.trail`


```text
ℹ️ Why this task
State · open
Steps · 0/5
Seen in 1 message
• 2026-10-24 19:05
Pending actions
• in progress · act_21b0b8305317457b8be73747ba18955c

Trail · 17 entries
• 2026-10-24 19:05 · message from Demo chat
• 2026-10-24 19:05 · a message made this task
• 2026-10-24 19:05 · task created as open
• 2026-10-24 19:05 · step 1: Check the calendar · from the template
• 2026-10-24 19:05 · step 2: Look at the options · from the template
• 2026-10-24 19:05 · step 3: Decide · from the template
• 2026-10-24 19:05 · step 4: Book it · from the template
• 2026-10-24 19:05 · step 5: Check it went through · from the template
• 2026-10-24 19:05 · reminder planned · pending
• 2026-10-25 08:00 · calendar move proposed · now: approved, waiting its turn
• 2026-10-25 08:00 · calendar move proposed · now: denied
• 2026-10-25 08:00 · notice (new task) proposed · now: done and confirmed
• 2026-10-25 08:00 · denied in Telegram
• 2026-10-25 08:00 · no approval needed
• 2026-10-25 08:00 · attempt 1 confirmed
• 2026-10-25 08:00 · receipt: accepted
• 2026-10-25 08:00 · approved in Telegram
• Not recorded: chat, owner facts, skill learning, briefing

#0f68b1
```

#### `/approve`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with its arguments)


```text
⚠️ That message cannot be used as a command.
It may be a repeat, forwarded, quoted, edited, or not matching the request.
```

#### `/deny`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with an action ID)


```text
⚠️ That message cannot be used as a command.
It may be a repeat, forwarded, quoted, edited, or not matching the request.
```

#### `/dismiss`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands` (with a task handle)


```text
🗑️ Dismissed — it will not be tracked
#5f5634
```

#### `/done`
Code path: `pa.channel.bare_commands` (bare) or `pa.channel.commands`


```text
✅ Done
#0f68b1
```

### 3c. A reminder arriving
Code path: `pa.channel.previews.render_reminder_text` through `pa.channel.notifications.deliver_due_reminders`. Several reminders due together become one digest (`render_reminder_digest`).


```text
⏰ Possible task: Travel home for Christmas
Date unclear · Source: “Natal”
```

```text
⏰ 2 reminders came due together

✈️ Due 2026-12-20 · #aaaaaa
📌 Date unclear · #bbbbbb

/tasks
```

## 4. Failure texts
Code path: `pa.channel.fallback_text.FALLBACK`, used by `pa.agents.chat` (through the Markdown reader, so a backtick pair becomes a code entity), by `pa.channel.inbound` (too long, stale, rate) and by `pa.ops.runtime`.


### en


- `unreliable`: I could not finish that. Please try again.
- `budget`: That took too long, so I stopped. Please try again.
- `stopped`: Stopped, as you asked.
- `unavailable`: I cannot reach the language model right now. Please try again.
- `empty`: (no answer)
- `minimal`: Your reply is ready. Run `john` to read it.
- `too_long`: That message is too long. Please shorten it.
- `rate`: That is a lot of questions this hour. Please wait a little.
- `stale`: I could not answer this in time, so I left it. Please ask again.
- `hosted_budget`: The monthly budget for the Claude API is used up. I will answer again next month, or after you raise it and restart `john run`.
- `hosted_cap`: Today's limit of Claude API calls is reached. I will answer again later.
- `hosted_pause`: The Claude API asked me to slow down. Please ask again a little later.
- `hosted_key`: The Claude API key is missing or was refused. Run `john onboard claude` on your computer, then restart `john run`.
- `hosted_credit`: The Claude API account has no credit left, or reached its spending limit. Check both in the Anthropic Console.
- `hosted_usage`: The usage file of the Claude API cannot be used, so I stopped calling it. Run `john doctor` on your computer.
- `hosted_model`: The Claude API does not know the model set in `PA_CLAUDE_MODEL`. Change it on your computer, then restart `john run`.
- `hosted_unreachable`: I cannot reach the Claude API right now. Please ask again in a moment.

### pt


- `unreliable`: Não consegui terminar isso. Tenta outra vez.
- `budget`: Demorou demasiado, por isso parei. Tenta outra vez.
- `stopped`: Parei, como pediste.
- `unavailable`: Não consigo falar com o modelo agora. Tenta outra vez.
- `empty`: (sem resposta)
- `minimal`: A tua resposta está pronta. Corre `john` para a ler.
- `too_long`: Essa mensagem é demasiado longa. Encurta-a, por favor.
- `rate`: São muitas perguntas esta hora. Espera um pouco.
- `stale`: Não consegui responder a tempo, por isso deixei isto. Pergunta outra vez.
- `hosted_budget`: O orçamento mensal da API do Claude esgotou-se. Volto a responder no próximo mês, ou depois de o aumentares e reiniciares o `john run`.
- `hosted_cap`: O limite diário de pedidos à API do Claude foi atingido. Volto a responder mais tarde.
- `hosted_pause`: A API do Claude pediu-me para abrandar. Pergunta outra vez um pouco mais tarde.
- `hosted_key`: A chave da API do Claude falta ou foi recusada. Corre `john onboard claude` no teu computador e depois reinicia o `john run`.
- `hosted_credit`: A conta da API do Claude ficou sem crédito ou chegou ao limite de gastos. Verifica ambos na Anthropic Console.
- `hosted_usage`: O ficheiro de utilização da API do Claude não pode ser usado, por isso parei de a usar. Corre `john doctor` no teu computador.
- `hosted_model`: A API do Claude não conhece o modelo definido em `PA_CLAUDE_MODEL`. Muda-o no teu computador e depois reinicia o `john run`.
- `hosted_unreachable`: Não consigo chegar à API do Claude agora. Pergunta outra vez daqui a pouco.

### Typed refusals of a command
Code path: `pa.channel.inbound.REFUSAL_TEXT`.


```text
ambiguous:
⚠️ That does not approve anything.
To approve, send /approve with the action ID, payload hash and nonce from the approval request.

invalid_input:
⚠️ I did not understand that.

Try /tasks, /status or /help. Everything else you can just tell me.

permission_denied:
⚠️ That message cannot be used as a command.
It may be a repeat, forwarded, quoted, edited, or not matching the request.

stale_revision:
⚠️ That changed while you were deciding, so nothing was changed.
Send /status to see where things stand, then try again.

approval_expired:
⚠️ That approval expired, so nothing was sent.
Ask John AI to prepare it again and it will send you a new approval line.

source_unavailable:
⚠️ John AI could not reach that source, so nothing was changed.
It tries again by itself; send /status to see what is failing.

rate_limited:
⚠️ The service is limiting requests right now, so nothing was changed.
Wait a few minutes and try again.

budget_exhausted:
⚠️ John AI used its work budget for this, so nothing was changed.
Try again later; send /status to see where things stand.

known_not_sent:
⚠️ Nothing was sent.
Send /status to see why, then try again.

unknown_after_dispatch:
⚠️ It may have been sent, but John AI could not confirm it and will not send it again.
Check the result yourself.

verifier_failed:
⚠️ John AI could not confirm the result.
Check it yourself; send /status to see where things stand.
```

## 5. Findings


Fixed in this slice (test first, see `tests/integration/test_audit6_telegram_texts.py`):

- `/status` counted a proposed task as open (`Tasks · 2 open`) while `/tasks` lists it apart and says `Open tasks · 1`. The status line now counts open tasks the way `/tasks` does.
- `/status` showed a raw error code for a failing source (`sync failing (source_unavailable x2)`). It now uses the owner-text wording for the category (`sync failing (I cannot reach the service right now, x2)`).
- The minimal-reply pointer was sent as plain text with literal backticks (`Run `john` to read it.`). It is now `Run john to read it.`.


Left alone, with the reason:

- The flagship sends two messages: the new-task notice (with accept, remind and why buttons) and, when the preparation finishes, the prepared notice. They are different events by design (D3.14b and D6.7) and merging them changes notice policy, not wording. Reported to the orchestrator.
- `/approve` and `/deny` replies end with the raw `act_...` action ID. It is the ID the owner typed or can copy, and it tells apart several waiting requests; tasks use `#handles`, actions have none.
- The `Runtime:` lines of `/status` can still show a category or a Python class name (`Gmail: failing (source_unavailable x3, ...)`). They are the supervisor's own diagnostic lines, shared with `john status`; changing them is outside code-rendered wording of the owner notices.
- `/why` trail lines such as `attempt 1 confirmed` and `receipt: accepted` are audit-trail phrases from a deliberate catalogue (H4a).
- `PA_CLAUDE_MODEL`, `john onboard claude`, `john run` and `john doctor` appear in the Claude failure texts: they are the exact names the owner must type on the computer.
