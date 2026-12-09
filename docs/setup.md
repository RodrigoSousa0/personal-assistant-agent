# Setting up your own assistant (Windows 11)

This guide takes you from a fresh clone to a running assistant that reads **your** Gmail,
Calendar and chosen WhatsApp chats, triages them on a local model and tells you what it
found through **your** Telegram bot. Every account, token and ID below is yours: nothing personal
is in this repository, and nothing leaves your machine except calls to Google, Telegram and (for
WhatsApp) the linked-device connection. That holds for the default, the local model. If you
switch on the optional Claude API (section 4.1), the prompts, which hold text from your sources,
are sent to api.anthropic.com instead; that section says exactly what is sent before you decide.
Placeholders look like `<your-...>`; replace them with your own values and never paste a real
value into a file that is committed.

Your mail and chats stay read-only: the Google consent asks for `gmail.readonly` and
`calendar.readonly`, WhatsApp is linked as a device that never sends, and the assistant writes to
your own Telegram chat. The one exception is optional and yours to switch on: the consent can also
carry `calendar.events.owned`, which lets John AI add or move events on calendars you own, and
only after you approve the exact change (section 8, "Calendar changes"). Google's scope is wider
than what John AI does with it: John AI only creates, moves or deletes events you ask for, on calendars you own (an event with
guests needs a one-use confirmation first), and never invites anyone.

## 1. What you need

| Need | Check |
|---|---|
| Windows 11 (x64) | `winver` |
| Git | `git --version` |
| Python 3.12 (the installer offers to install it for you) | `py -3.12 --version` |
| [Ollama](https://ollama.com/) 0.40.x, running | `ollama --version` |
| An NVIDIA GPU with at least 8 GB of VRAM | `nvidia-smi` |
| Microsoft Edge (used by consent pages and later browser steps) | open it once |
| A Google account **you own** and may test with | |
| A Telegram account | |
| (optional) a spare phone number with WhatsApp, linked as a read-only device | |

GPU note: the model runs fully on the GPU with an 8192-token context. Close other GPU-heavy
programs while `john run` is going; the assistant runs one model job at a time.

Personal mode (the mode that stores your real data) refuses to start until `john doctor` is happy
with the machine: the data folder must be on an encrypted volume (BitLocker or Windows device
encryption reports it as on), readable by your account only, and the Windows Credential Manager
must round-trip a secret. Section 9 covers what to do if a check fails.

## 2. Clone and install

```powershell
git clone <your-fork-or-the-repository-url> personal-assistant-agent
cd personal-assistant-agent
scripts\install.ps1
```

If Windows refuses to run scripts, use `powershell -ExecutionPolicy Bypass -File scripts\install.ps1`.

The installer needs no administrator rights and downloads no script to run. It looks for Python 3.12
(and offers, once, to install it for your user with `winget`), makes a private environment under
`%LOCALAPPDATA%\JohnAI`, installs the libraries John AI needs (WhatsApp support included), puts the `john` command on your own PATH, and then starts `john onboard` by itself.
Open a new terminal window afterwards if `john` is not found yet. Running the installer again is safe.

**Every package the installer fetches is checked against a hash.** The libraries come from
`requirements/john.lock.txt` and the tool that builds John AI itself from
`requirements/john-build.lock.txt`; pip refuses any file whose hash is not listed there, resolves
nothing on its own, and builds John AI without downloading anything else. The build tool is removed
from John AI's environment again once John AI is installed.

From then on there is one command, `john`:

- `john doctor` checks this computer, each problem with its fix.
- `john update` installs the newest version (John AI follows the `main` branch), after checking that
  your clone has no changes of its own. `john update --check` only looks.
- `john uninstall` removes John AI from this computer. Your data stays unless you add `--delete-data`,
  which asks a second question naming the folder.

<!-- developer:start -->
Developers use `uv sync --locked` in the clone; owners never need uv.
<!-- developer:end -->

Settings are read from a `.env` file in your data folder first, then from the folder you run `john` in.

## 3. Guided setup: `john onboard`

The assistant is called **John AI** and its command is `john`. Every command in this guide is
`john <verb>`. Run `john` with nothing after it to open the John AI session (section 7.1); on a
computer that is not set up yet, it starts the setup by itself.

One command takes you from a fresh clone to a paired Telegram bot. It is resumable and safe to
run again: every section looks at the real state (the `.env` file, the database, the keyring) and
skips what is already done.

```powershell
john onboard
```

In a terminal it draws a numbered step list with done, skipped and failed markers, a spinner for
slow steps and a countdown while it waits for you in Telegram. Piped, or with `NO_COLOR` set, it
prints the same text without colour or animation. `john onboard` runs the same code.

It runs these sections in order:

| Section | What it does |
|---|---|
| `settings` | Writes `.env` with `PA_MODE` and `PA_RUN_OWNER` only (UTF-8, no byte-order mark). It asks for an owner ID (default from your Windows user name) and a mode: `personal` (your own accounts, the default) or `demo` (a safe demo with synthetic data). Only the prompt takes `demo`: the file gets `PA_MODE=fixture`, and `.env` accepts only `personal` or `fixture`; any other value stops every command with `invalid_input: PA_MODE in <file> is not valid`. An existing `.env` is never overwritten: it shows the key names and carries on. |
| `doctor` | The environment and storage checks of `john doctor`. It stops at the first failing check and says how to fix it (section 9). |
| `instance` | `john setup` for that owner: data folder, database, manifest key, owner entity. |
| `telegram` | The bot token, the webhook, pairing, the connection and one setup message (below). |
| `model` | Optional, in both flows (or by name, `john onboard model`): checks that the local Ollama answers and has the model. If Ollama is not running it says so in one line and waits for you to start it (Enter retries, `skip` carries on). Telegram does not depend on it: a skipped model is listed as to do. |
| `sources` | Optional, in both flows: asks `Connect Gmail and Google Calendar now?` and then `Connect WhatsApp now?` (No by default for both; declining one still offers the other). A no is a to-do row, never a failed run: the summary then names what John AI cannot see and the command that connects it. A yes runs `google` or `whatsapp`. |
| `whatsapp` | By name only (`john onboard whatsapp`; `sources` runs it for you). The copy says what is kept: John AI reads every chat on the account, groups included, never sends a message, and drops the message text `PA_CHAT_BODY_DAYS` days (7 by default) after it was read. It links like WhatsApp Web through an unofficial bridge, and WhatsApp may restrict accounts that use one. The QR code is drawn only in a live terminal that shows Unicode (Windows Terminal); anywhere else the step says so in one line and points to `john whatsapp pair`. After linking, every chat is read; no chat is picked to opt in. `Chats to leave out, for example 1 3` writes the exclude list (Enter or `0` leaves none out, `m` shows all chats); the exclusions are written before the account is registered, so a chat you leave out is never read. The picker shows each chat's name (the group subject or the contact's name) next to its short reference, busiest first, and "(no name yet)" when WhatsApp has not given one; names are kept only in a local file in the data folder (`whatsapp/chat-names.json`), never in the database, a log or a message, and are erased when you disconnect WhatsApp. A computer linked by an older version reconnects once, without a new QR code, to learn which account is yours and the names of your chats. The test row counts the messages of the last 30 days in the bridge log, without the chats you left out. |
| `skills` | Lists the skills in three groups (built in, written by John AI, installed by you) and the calendar line. It asks nothing; a skill never adds a tool. A skill whose tool needs a key shows `on, but not set up` until the key is stored, as `john sources` does. |
| `google` | By name only (`john onboard google`; `sources` runs it for you): asks for the path of the desktop OAuth client file you downloaded (section 5.1), stores it in the keyring, opens the Google consent in your browser and connects Gmail and Google Calendar. Each step is skipped when its result already exists, so a stopped run resumes. Not available in demo mode. |
| `web` | Optional, in the advanced flow (or by name, `john onboard web`): first asks for web sites John AI may read (`Add a web site John AI may read? ...`), through the same code as `/sites add` (plain `http://` is refused), confirms each, and reads it once, at most 20 pages or 60 s, so it can say `read 14 pages`; John AI reads the rest when it runs. Then `Turn on web search? It needs a Tavily API key.` (No by default): a yes asks for the key at a hidden prompt and stores it in the Credential Manager only (section 7.4). The key is not checked until the first search. |
| `autostart` | Optional, in both flows, on Windows only (or by name, `john onboard autostart`): offers `Start John AI when you sign in to Windows?` with No as the default. A yes creates the same task as `john service install` (section 7.2); a task that is already there is left as it is. Elsewhere a full run prints one line: `Start with Windows: only on Windows. Start John AI with john run.` |
| `next` | A summary: the mode, the real paths of the settings file, the data folder and the database, a checklist, how to start (`john run`), which bot to message, and one command per section to change it later. |

Run one section with `john onboard telegram`. `--flow quickstart` (the default) asks for your
owner name only (the mode is personal), then runs the checks, your data, Telegram, the `model`
check, the `sources` offer, the `skills` list and, on Windows, `autostart`; every shown step is
numbered and every optional one can be skipped. `--flow advanced` also asks the mode question
(`personal` or `demo`) and offers flight search. A full run says which flow it is ("Flow:
quickstart. --flow advanced adds the mode question and flight search."). Naming a section always
runs it. With `--non-interactive` it
never prompts: it lists what is left, with the one next action for each section, and exits 1
while a required section is missing (`--json` prints the same as one document). Without a
terminal on standard input (piped or closed) it behaves the same way and says "No terminal, so
nothing was asked." once. A token pasted
into a terminal that wraps pastes in control markers still works: the markers are removed.

```powershell
john onboard --non-interactive
john onboard --flow advanced
john onboard google
```

**The Telegram section.** First create the bot: in Telegram message `@BotFather`, send
`/newbot` and follow the prompts. Then:

1. The command asks for the token with hidden input (nothing is echoed) and checks it with
   Telegram at once. A token Telegram rejects is reported as revoked or mistyped and asked again,
   at most three times. The token goes to the Windows Credential Manager and nowhere else.
2. It removes a webhook if one is set (a webhook makes polling fail) and says so.
3. It prints a one-time code, a countdown and a link of the form
   `https://t.me/<your-bot-username>?start=<code>`. Open the link and press Start, or send
   `/pair <code>` in a **private** chat with the bot. The code lasts 5 minutes and allows 5
   attempts. Pairing binds your numeric Telegram user ID, never a username (usernames can
   change). A group chat, a forwarded message, a wrong or expired code, or a bot cannot pair, and
   each gets a plain-language hint.
4. It registers the Telegram connection and sends one short message, "Setup complete; try
   /status", to your chat through the same outbox every notice uses. It sends it once, however
   often you run the command.

If the token stops working later, run `john onboard telegram` again: it offers to replace it.
To see what is set up and what to do next, without changing anything:

```powershell
john status
john telegram status
```

**Pairing from the keyboard.** If typing the code in Telegram does not work, the other way round
does. Message your bot `/start` from your own private chat; it answers with a short code and
records a pending request (at most three, each for one hour, one answer per account every ten
minutes; a group gets a fixed notice and nothing is recorded). Then, on this computer:

```powershell
john pairing list
john pairing approve <code>
```

`list` shows each request with the account masked; `approve` asks "Bind ... as the owner?" with
No as the default (`--yes` skips only the question) and binds the numeric ID of that request.
Only this local approval makes an account the owner: someone else opening the bot gets a code and
a pending row, nothing more. While you are already paired the bot ignores other accounts; to
replace the pairing run `john pairing list --replace`, which lets the bot record requests
for ten minutes, and `john pairing approve <code> --replace`.

**Where `.env` is read from.** The environment comes first, then the `.env` in the data folder
(`PA_DATA_DIR`, else `%LOCALAPPDATA%\personal-assistant-agent`), then the `.env` in the current
folder, whose values win. So `john` finds your settings from any folder. A `PA_DATA_DIR` written
inside a `.env` cannot move where the `.env` is looked for. `john onboard` extends the `.env` it
finds (current folder first) or creates one in the current folder. When no `.env` is found the
setup card says where it looked ("Looked for .env in <folder> and <folder>").

It reports whether the token is stored and the bot answers, whether a webhook is set, whether you
are paired (masked), whether the connection is registered, when the last poll happened (in
Brussels time), and one `next:` line. If the settings file or the database is missing, that comes
first, so the single action is always the earliest one that is not done.

`john onboard` refuses to run while `john run` is running (stop it first). The WhatsApp step
(section 5.3) remains a separate command; the Google step is `john onboard google` (or the
commands in section 5.1), and the model check is `john onboard model` or `john doctor --load`
(section 4).

The rest of this section and sections 5.2 and 6 describe the same steps by hand, in case you
want to run them one at a time or something fails.

### 3.1 By hand: settings

Create a `.env` file in the repository folder (it is ignored by version control; copy
`.env.example` if you want every key). It holds locations and names only, never a token or a
password. If you write it in PowerShell, `Set-Content -Encoding utf8` adds a byte-order mark; the
settings loader accepts it, and `john onboard settings` writes the file without one:

```text
PA_MODE=personal
PA_RUN_OWNER=<your-owner-id>
```

**`PA_MODE=personal` must be in `.env` before any `john connect`.** Without it the assistant runs
in fixture mode, which skips the storage checks (encryption, access control) and is for
synthetic data only: `john connect` refuses Gmail, Calendar and WhatsApp there, and `john run` reads
no real provider. Everything below, `john doctor` included, reads this file.

`<your-owner-id>` is any short name you choose, for example `owner_<your-first-name>`. It is only
a label inside your own database. The data folder defaults to
`%LOCALAPPDATA%\personal-assistant-agent`; set `PA_DATA_DIR` only if you want it elsewhere, and
never inside the repository (the assistant refuses that).

`PA_NEW_TASK_NOTICES_PER_HOUR` (default 10) caps how many "New task" messages the assistant sends
to your control chat in any hour. When more tasks arrive than that, one line, "+N more new tasks,
see /tasks", stands for the rest (at most one per hour); send `/tasks` to list them.

## 4. The local model

Build the model once (the quickstart in the README does it before the installer; `john onboard`
checks it too). With `.env` in place (section 3), the model and the machine can be checked in
one go:

```powershell
ollama pull qwen3.5:4b
ollama create pa-qwen3.5-4b:8k -f models/Modelfile
john doctor --load
```

`john doctor --load` must end with "Everything checks out." It checks the Python, the time-zone data, the
SQLite build, the data folder, that Ollama listens on this machine only, that the model exists with
an 8192-token context and that it actually runs fully on the GPU.

### 4.1 Optional: use the Claude API instead of the local model

By default John AI runs on the model on this computer. If you have no GPU, or want a stronger
model, you can run it on the Claude API instead. The choice is yours alone: nothing switches by
itself, and the two never back each other up (a failed Claude call is reported, it never becomes a
local call, and the other way round). No chat message can change it.

1. **Read what is sent** (next list), then store a key. `john onboard claude` prints the same
   list, asks yes or no (the default is no) and only after a yes asks for your Anthropic API key at
   a hidden prompt. The key is stored in the Windows Credential Manager (entry `anthropic_api_key`
   of `personal-assistant-agent`), never in `.env`. It is not tested: a test would be a billable
   call.
2. **Turn it on** by adding one line to `.env`: `PA_MODEL_PROVIDER=anthropic`.
3. **Check it.** `john doctor` and `john status` show the provider, the model and this month's
   estimated use; neither sends anything to the provider. `john probe claude` is the one live
   check: it says how many calls it makes and the most they can cost, asks yes or no (the default
   is no), sends one synthetic request per role to the real API and prints pass or fail, tokens
   and the estimated cost the usage file counted. It needs the stored key, is a billable call
   (a few cents at most on the default model) and is run by you, on purpose.

**What is sent.** Every prompt John AI builds goes to `api.anthropic.com`. A prompt holds text from
your chats, mail, calendar entries and notes, including text other people wrote. Nothing else is
sent: no files and no tools hosted by the provider. Search and the database stay on
this computer.

**What `john forget` cannot do.** It removes what John AI keeps here and what was derived from it.
It does not reach what Anthropic retains; that follows Anthropic's own terms.

**Which models.** The default is `claude-haiku-5-5` (`PA_CLAUDE_MODEL` changes it). A model is
admitted only if it can run with thinking switched off and a forced tool call, because every role
runs that way: Haiku 5.5, Opus 5, Sonnet 5 and the 4.x models are admitted; Opus 5.5, Sonnet 5.5 and
the Fable models are not. `john doctor` fails, with the reason, for a model that is not admitted.

**Cost.** John AI counts calls and reported tokens in `hosted-usage.json` in the data folder and
estimates the spend from a price table. Two guards, both in code and both estimates:
`PA_CLAUDE_CALLS_PER_DAY` (default 2000) and `PA_CLAUDE_MONTHLY_BUDGET_USD_CENTS` (default 10000,
which is 100 US dollars; the provider bills in dollars). **The limit that holds is the spend limit
you set in the Anthropic Console: set one there. That is a step only you can take.** When a guard or
a rate limit stops the calls, incoming messages wait and are processed when calls resume; a wait
is not a loss. If `hosted-usage.json` is damaged, every call is refused until you delete it.

**Switch back.** Remove the `PA_MODEL_PROVIDER` line (or set `PA_MODEL_PROVIDER=ollama`). To remove
the key too, run `john onboard claude` and answer yes to removing it.

**Search without Ollama.** Search matches your words only (the lexical profile, which is the
default). The hybrid profile needs the embedding model on Ollama (`ollama pull nomic-embed-text`);
without Ollama a hybrid search is lexical and `john status` marks the search row.

## 5. Create your own accounts' keys

### 5.1 Google (Gmail and Calendar), your own OAuth client

Everything here happens in **your** Google Cloud project, in Testing mode. Steps 1 to 4 are in the
Google Cloud console. For steps 5 and 6 and the `john connect` commands of section 6, `john
onboard google` does all three in one guided run: it asks for the path from step 4, imports the
client, opens the consent and connects Gmail and Google Calendar; the commands below are the same
steps one at a time. You type the **path** of the downloaded file, never its contents; the client
is read from that file (at most 64 KB) into the Credential Manager, and the tokens Google issues
never pass through the terminal at all.

1. Open the Google Cloud console and create or pick `<your-google-cloud-project>`.
2. Enable the **Gmail API** and the **Google Calendar API**.
3. Configure the OAuth consent screen as an external app in **Testing** status. Add
   `<your-gmail-address>` as a test user and add only the scopes `gmail.readonly` and
   `calendar.readonly`, plus `calendar.events.owned` if you want John AI to add or move
   calendar events for you (you can leave it out and add it later).
4. Create credentials: **OAuth client ID**, application type **Desktop app**. A web client is
   refused. Download the JSON to `<path-to-client_secret.json>`.
5. Import it (it goes to the Credential Manager; only the last six characters of the ID are
   printed), then delete the downloaded file:

   ```powershell
   john google import-client <path-to-client_secret.json>
   ```

6. Consent in the browser. A page from Google opens; sign in as `<your-gmail-address>` and accept
   the two read scopes and, if you want calendar changes, the scope to see and edit events on
   calendars you own. Google lets you untick a scope: without that one John AI reads your calendar
   and cannot change it (`john doctor` then shows "calendar changes: needs consent"). The command
   stores a refresh token in the Credential Manager and prints the granted scopes:

   ```powershell
   john google consent
   ```

   In Testing status Google expires the refresh token after about seven days. When Gmail starts
   failing with "consent expired or revoked", stop `john run` (consent is refused while it runs) and run `john google consent` again.

   In Google's Testing mode a sign-in expires after 7 days. `john google consent` (or
   `john onboard google`) replaces an expired one: it tries the stored sign-in once, and only if
   Google answers that it is expired or revoked does it offer (y/N, default No) to clear that
   sign-in and sign in again. Your OAuth client stays. After a network error or any other answer
   it clears nothing, and without a terminal it never asks.

   If you consented before calendar changes existed, run the consent again (the same account; any
   other account is refused) and accept the extra scope. Nothing else changes: reading keeps
   working in between.

### 5.2 Telegram, your own bot (by hand; `john onboard telegram` does all of this)

1. In Telegram, message `@BotFather`, send `/newbot` and follow the prompts. Keep the token to
   yourself: it is a password. The bot's name is `<your-bot-username>`.
2. Store the token (hidden input; it is checked with Telegram and kept in the Credential Manager):

   ```powershell
   john telegram import-token
   ```

Pairing comes after `john setup`, in section 6, because it registers the chat in your database.

Telegram bot chats are not end-to-end encrypted. If you do not want task titles to pass through
Telegram, add `PA_TELEGRAM_MINIMAL_REPLIES=true` to `.env` (the same file as section 3): `/tasks` and `/why` then show IDs,
states and dates only.

### 5.3 WhatsApp (optional, read-only linked device)

Use a spare number if you can. This links a device that only listens: the assistant never sends a
WhatsApp message, read receipt or presence. The library underneath does acknowledge delivery (the
sender sees "delivered").

```powershell
john whatsapp pair
```

A QR code appears in the terminal. On the phone: WhatsApp, Linked devices, Link a device, scan it.
The command prints `paired` and a hashed account reference (`acct_...`), then stays up for a minute
to receive the history WhatsApp sends once, right after linking. Do not interrupt it. While it is
up, send one message from the linked phone to any chat so the assistant can tell which messages
are yours.

**What John AI does with your chats (AD-31).** It reads *all* your chats, groups included, processes
them (it notices tasks, keeps who people are and what is planned, and what you prefer) and then drops
the raw text after `PA_CHAT_BODY_DAYS` days (7 by default; `0` drops it as soon as it was processed).
What it learned stays; the text does not. Until then the text sits on disk in the protected data
folder, like your mail does. `john sources` lists the chats it reads and excludes one:

```powershell
john sources                          # the chats, as hashed references
john sources exclude <chat-ref>       # never read this chat again
john sources exclude <chat-ref> --forget   # ... and erase what was already read from it
john sources include <chat-ref>       # read it again
```

An excluded chat keeps metadata only (no text is stored for it). Gmail text is dropped the same way
after `PA_MAIL_BODY_DAYS` days (90 by default); the calendar's event text is never dropped.
Pairing again after an older probe-only pairing is needed once: history WhatsApp sent then carried no
text, and it is only sent right after linking.

## 6. Prepare the instance and connect your sources (by hand)

`john onboard instance` and `john onboard telegram` do the setup, the pairing and the
Telegram connection. The commands below are the same steps one at a time, and the way to connect
Gmail, Calendar and WhatsApp.

```powershell
john setup --owner <your-owner-id>
```

This creates the data folder, the database, the deletion manifest (and its key in the Credential
Manager), the instance identity and your owner entity. It is safe to run again, it refuses a data
folder inside the repository, and in personal mode it runs `john doctor`'s storage checks first.

Pair Telegram. The command prints a one-time code; in a **private** chat with `<your-bot-username>`
send exactly `/pair <the-code>`:

```powershell
john telegram pair --db <path-to-pa.db> --owner <your-owner-id>
```

`<path-to-pa.db>` is `%LOCALAPPDATA%\personal-assistant-agent\pa.db` (in fixture mode it is under
a `fixture` subfolder). Then register each source. Gmail and Calendar ask Google which account the
stored credential belongs to; you never type an address:

```powershell
john connect gmail
john connect google_calendar
john connect telegram
```

For WhatsApp every chat is read. List the chats the bridge saw (hashed references, no names or
numbers) with `john sources`, or exclude or include one:

```powershell
john connect whatsapp --list
john connect whatsapp --remove <chat-ref-from-the-list>   # same as: john sources exclude
john connect whatsapp --chat <chat-ref-from-the-list>     # same as: john sources include
```

Excluding stops future reads and blanks the text the bridge logged for that chat. Messages already
ingested stay (their text is dropped on schedule, what was learned stays) until you erase them with
`john sources exclude <chat-ref> --forget`, which also removes what was derived only from that chat.

Each `connect` prints the connection ID and an **owner alias** state. The alias ties your own
handle on that source (your mailbox address, your WhatsApp sender reference) to your owner entity,
and it is what lets the assistant record a dated fact for a task. It starts as `pending` because
an alias needs evidence: a message **you** sent that has been synced. For Gmail, send yourself one
short email (it lands in INBOX and in SENT, and the sync reads INBOX). The next time a task is
created, the alias is confirmed on its own.

`john connect` and `john setup` refuse to run while `john run` is running (they need the same lock).
Stop it first.

### 6.1 Bulk and marketing mail is not read (Gmail)

Mail from social media apps, shops and newsletters is not useful to John AI, so it is filtered
before anything reads it. Gmail's Promotions and Social tabs were already left out. On top of that,
any message that carries one of these headers is dropped when it is fetched (the Updates tab is
still read, only the bulk part of it is not):

- `List-Id` (mailing lists and newsletters);
- `Precedence: bulk`, `list` or `junk`;
- `Auto-Submitted` with any value but `no` (machine-written mail).

`List-Unsubscribe` on its own does **not** filter a message, and neither does
`X-Auto-Response-Suppress`: airline bookings, bank notices and calendar invites often carry them,
and losing one of those costs more than reading a shop notice. Shop and app notifications that get
through are blocked one sender at a time with `exclude-sender` (below).

These are header checks only: no subject, no wording. Mail you sent yourself is never filtered. A
filtered message is not stored (no event, no text); John AI keeps only a count per reason and per
day. `john status` and `john sources show gmail` show it, for example `bulk mail filtered (12
today)`. Nothing is silent.

Add your own exclusions with exact addresses or whole domains:

```powershell
john sources exclude-sender <address>   # one address
john sources exclude-sender <@example.org>       # every address at that domain (not subdomains)
john sources senders                             # the list
john sources include-sender <address>   # read it again
```

The same commands work in the control chat as `/sources exclude-sender ...`,
`/sources include-sender ...` and `/sources senders`. Only you can type them there: a forwarded or
quoted message is not a command, and no model can change the list. Excluding a sender also removes
what is already stored from it (it leaves the pending reading and its text is erased); including it
again does not bring the removed mail back.

If a message you wanted was filtered (a booking sent through a mailing system, say), forward it to
yourself: your own sent mail is never filtered.

To clean up mail that was stored before the filter existed, run this once (it reads only the
headers of the pending, not yet read messages, at most 10 a second, and removes the bulk ones; it
is safe to run again and stops by itself if Google asks for fewer requests):

```powershell
john sources recheck-mail
```

## 7. Run it, and what to try first

```powershell
john run --owner <your-owner-id>
```

Keep the window open; Ctrl-C stops it cleanly (to have Windows start it for you when you sign in,
see section 7.2). `john status` shows from another window whether it
is running, the model, each source, Telegram and your tasks, and `john logs` (add `--follow` to
keep watching) shows what ran: sync results, task and action states, with IDs and counts only,
never a message or a title. Then, in your Telegram chat with the bot:

1. Send `/status`. You should see `Runtime: running`, your connections and counts. If a source is
   failing you will see why (a category, never message text) under the runtime line.
2. Send yourself an email such as "I will send the signed form to Dana by Friday." It appears in
   the next sync (about five minutes; Gmail syncs every five minutes, Calendar every ten).
3. Send `/tasks`. The task appears once the local model has read the email; the first model call
   after a pause takes a few seconds to load.
4. Send `/why <the-task-id-from-/tasks>`. It shows the evidence (the event it came from and when
   it was observed), the next action and any pending action.
5. At the next morning digest time the assistant sends a reminder to the same Telegram chat.
6. For an active task the assistant also prepares the next step with the local model (it reads
   the pinned source evidence and your calendar's busy time, nothing else) and sends one short
   notice: "Prepared <kind> task <id>", how many questions are still open and `/why <id>`. The
   notice never repeats the message or the task title, and it comes once per task revision. A
   later message that changes the task is a new revision and is prepared again; a repeat is not.
   Preparing is not acting: nothing is booked, sent or changed.
7. Ask John AI something in plain words, for example "What time is my meeting today?" or "What do I
   still owe Ana?". The bot shows "typing..." and answers in one or two sentences, in the language you wrote
   in, and names the sources it used (`/why <id>` shows one). If your data does not contain the
   answer it says so; it never guesses. Tell it something about yourself ("my dentist is Dr
   Silva") and it can keep it as a note you can correct or erase; `/new`
   starts a fresh conversation (what you said before is still remembered), `/forget chat` asks and
   `/forget chat confirm` erases the conversation, what you told it and the profile built from
   it. A greeting such as "hello" is a message like any other: John AI answers it. At most
   `PA_ASK_RATE_PER_HOUR` (default 20) messages an hour are answered (requests to act, below,
   count against the same cap); set `PA_TELEGRAM_MINIMAL_REPLIES=true` to receive only a pointer
   when a reply would carry personal data.
8. Tell John AI what to do in plain words, in any language it can read:
   - "remind me to call the dentist Friday at 10" makes a task of your own with a reminder; the
     reply names it, shows the time John AI understood (Brussels time, worked out from when you
     sent the message) and its ID. `/dismiss <id>` takes it back.
   - After `/tasks`, "accept that task", "dismiss the second one" or "mark the report as done" do
     what `/accept`, `/dismiss` and `/done <id>` do. If John AI cannot tell which task you mean it
     asks. It only acts on a task it was shown, never on an ID it made up.
   - "add dentist Friday at 3pm" adds the event to your primary calendar at once when you ask in
     your own chat; "move my 3pm to 4pm" moves it; "delete it" deletes it (an event with guests
     asks for a one-use code first). A change that came from text other people wrote (an email, a
     web page the chat read this turn) never runs on its own: John AI asks you to confirm. The
     time is worked out from when you sent the message, in Brussels time, and John AI asks when a
     time is unclear (for example the repeated 02:30 on 25 October 2026).
   - "pause the calendar" and "resume the calendar" pause and resume that source (never the
     Telegram chat you are talking on). A correction in plain words is recorded like `/correct`.
   - "What do I have on Friday?" and "what are my tasks" answer from your own data and change
     nothing. "Find me a flight to Lisbon in December" makes a flight task, and John AI shows the
     options it prepared (`offers`); it never books or pays, and the booking stays open.
   - A request that needs a one-time code or your exact approval line (an effect a background task
     prepared, for example) arrives as a message with Confirm and Cancel buttons; `/approve ...`
     still works, and a tap after you already typed it is answered with a cross and does nothing.
   - If John AI is unsure what you meant it asks one short question and changes nothing. A message
     from anyone else, a forwarded or edited message, or text inside an email or a calendar title
     never starts any of this.
   - Accept, dismiss and done cannot be taken back; John AI's reply points at `/tasks` for the new
     state.
   - The titles of tasks you create this way are kept in the task and in its owner-command
     event. `/forget chat` does not erase them; use the erase path in `docs/operations.md`
     ("Erasure and forget") for that.

When a message becomes a task the assistant sends you one short notice: the kind, the due day
(or "due date unclear"), the task ID and `/why <id>`. It never repeats what the message said, so
no title or quote passes through Telegram in it. You get it once per task, however often the same
message is delivered again.

An email from someone else that asks you for something becomes a **proposed** task, not an active
one: the assistant does not assume you agreed. `/tasks` lists proposed tasks apart, under "Proposed",
and its notice names the two commands that decide it:

- `/accept <task-id>` makes it an active task (and schedules its reminder);
- `/dismiss <task-id>` drops it (it is cancelled and never reminded).

Only your own message in the control chat counts. The same words forwarded, quoted, edited, typed
by another account or found inside an email do nothing, and neither does a repeat of a message
the assistant already handled. A task with your own words ("I will ...") is active at once and gets
a reminder.

**Moving a reminder: `/snooze <task-id> <when>`.** Every reminder ends with the two next moves,
`Done? /done <the task's id> · Later? /snooze <the task's id> <when>`, with the real ID filled in. `<when>` is read against the time you sent the
message (Brussels time), never the moment John AI handles it:

| You write | The reminder comes |
|---|---|
| `tomorrow 9am`, `friday 14:00`, `3 November 14:00`, `20 November 14:00` | at that time |
| `tomorrow`, `friday`, `20 November` | at 08:00 that day |
| `18:00`, `9pm` | the next time the clock reads that |
| `30m`, `90 minutes`, `in 2 hours`, `in 2h`, `48h` | that long after your message |

John AI asks, and changes nothing, when it cannot be sure: `14h` (is that 14:00 or in 14 hours?
write `14:00` or `in 14 hours`), a clock time with no am or pm that it reads two ways (`10:00`; `14:00`,
`09:00` and `10am` are clear), the hour that happens twice when the clocks go back (`25 Oct 02:30`:
add `CEST` for the first one or `CET` for the second), the hour that does not exist when they go
forward, a week or a day whose morning has passed, a moment that has passed, one more than a year
away, and any line with words it did not use (`friday maybe`, `around 14:00` with no day is read as
unclear). A second snooze replaces the first. If the task is revised later (a new message adds to it),
your snooze stays while its time is still ahead and the due date did not move before it; the
reminders that would have come earlier are not sent. The same works as `john snooze <task> <when>`
and `/snooze` in the John AI session.

Other commands in the chat: `/done <task-id>` (finish an active task), `/snooze <task-id> <when>`
(move its reminder), `/pause <connection-id>`,
`/resume <connection-id>`, `/correct <text>`, `/skills`, `/sites`, `/approve ...` and `/deny ...`. An action that changes something outside the
assistant (a calendar event added or moved) is only ever sent after you approve the exact action ID, payload hash
and one-time code that the approval request shows. Saying "yes" never approves anything.

**Calendar changes and skills.** What John AI can do in plain words is not a list you switch on:
you say it, and John AI decides which of its tools to use. It can add, move or delete one of your
calendar events (an event with guests asks you to confirm the delete with a one-use code), list a
day or your tasks, note something you want it to remember, and search flights for a trip. Every
change that leaves the assistant still needs you: asking in your own chat runs a calendar change
directly, but a change that came from something other people wrote (an email, a web page) waits
for your confirmation, and a flight is never booked. `/skills` lists the notes John AI keeps about
how to do things; it is read-only, and there is nothing to switch on or off. A calendar change
works only once calendar changes are allowed by Google too: run `john google consent` (section
5.1, step 6) and accept the calendar scope. Until then John AI tells you that, and prepares
nothing. `john doctor` shows the state as "calendar changes", and `john status` shows a line while
changes are off for a connected calendar.

**Trusted web sites.** John AI reads no web page unless you registered the site. Registered
sites are its default web source; an open web search happens only when you ask for one. You manage
the list in the chat, in the John AI session or on the command line, and the rules are the same
everywhere:

| Where | Add | List | Remove |
|---|---|---|---|
| Telegram (your control chat) | `/sites add https://docs.example.org/guide` | `/sites` | `/sites remove docs.example.org` |
| `john` session | `/sites add https://docs.example.org/guide` | `/sites` | `/sites remove docs.example.org` |
| Shell | `john sites add https://docs.example.org/guide [--paths /api] [--every 12] [--allow-http]` | `john sites` (or `john sites list`) | `john sites remove docs.example.org` |

A request never changes anything by itself. John AI replies with what it would register (the host,
the path prefixes it may read under, the crawl limits: depth 2, 50 pages, 2 MB and 10 s per page,
one request a second, `robots.txt` respected, read-only) and a one-use code that works for 10
minutes. In the chat you send `/sites confirm ABCD-EFGH` from the same chat; in the session and in
the shell John AI asks yes or no instead (`--yes` skips the question in a script). `--allow-http`
and `--every` exist in the shell only. Only the paired
owner in the private control chat can do this. A link in a forwarded or quoted message, a group, an
email, a web page or a calendar title never proposes a site, and neither does John AI's own answer.
You can also say "add docs.example.org as a trusted site": John AI finds the address in your
words and replies with the same proposal, and you still send `/sites confirm`.

An address must be `https` (plain `http` only with `--allow-http` on the command line), with no
credentials, no IP address or `localhost`, and no port other than 443 (80 for http). A name written
in another alphabet is shown with its `xn--` form so you can check it. At most 20 sites
(`PA_WEB_MAX_SITES`). Each site is read again every 24 hours (`PA_WEB_REFRESH_HOURS`) by `john run`;
`/sites refresh [host]` asks for a read within a few minutes. John AI answers from a site by quoting
it and names it in the sources line (`reference:docs.example.org/guide`), apart from your own
messages and calendar; a page cannot tell John AI to do anything. `/sites remove` erases the site's
text. Pages that need JavaScript to show their text are not read yet.

If the bot is down, the same views are available on the command line:

```powershell
john status --db <path-to-pa.db> --owner <your-owner-id>
john tasks --db <path-to-pa.db> --owner <your-owner-id>
```

### 7.1 The same commands from the terminal

Every command you can send in the Telegram chat works the same way from the John AI command line,
because both run the same router and handlers. The owner is the paired owner of this computer's
data directory (`PA_RUN_OWNER`); typing a name or "approve" never changes who you are.

```powershell
john                       # the session: type /help, /status, /tasks, /accept <id> ...
john tasks
john accept <task-id>
john dismiss <task-id>
john pause gmail
john correct <what-john-got-wrong>
john new
john forget chat
```

In the session, plain words go to the same "ask John AI" path as Telegram (a spinner shows while it
thinks); `/new` and `/forget chat` work as in the chat, except that `/forget chat` asks yes or no
(`john forget chat --yes` skips the question) where the chat asks for the exact `/forget chat
confirm` line. An action that changes something outside the assistant still needs the exact
`/approve` line; secrets (the bot token, the Google client) are only ever typed at a hidden local
prompt, and starting or stopping `john run` stays on this computer.

Plain-language requests ("remind me to call the dentist Friday at 10", "mark that as done") from
the terminal go through the same chat agent, the same checks and the same approval rules as in
Telegram (one compose path); a change John AI wants you to confirm is asked as a `y/N` question
after its reply. Only one process runs the model at a time: while `john run` is up, a question
typed in the terminal is sent to it through its local app and answered there (the spinner shows
its stage). If the model has not started on the question after about 10 seconds (it is loading,
busy or down), the terminal says "Waiting for the model" once; the question stays queued, Ctrl+C
stops waiting, and after 12 minutes the terminal gives up while the question stays queued. With
`john run` stopped, a question typed here is stored, answered and settled in this process, and a
later `john run` skips the terminal chat, so it never answers it a second time. The hourly cap on questions
(`PA_ASK_RATE_PER_HOUR`) counts the questions from Telegram and from the terminal together, from
the stored conversation; the Telegram poller also keeps its own count in memory, which a restart
resets.

### 7.2 Start John AI when you sign in to Windows (optional)

`john run` stays in its window. To have Windows start it for you after you sign in, create one
Scheduled Task. `john service` is the whole interface:

```powershell
john service install     # create the task, or update it if it exists
john service status      # installed, enabled, running, how it last ended (--json for scripts)
john service uninstall   # remove only that task; asks first, --yes skips the question
```

It needs John AI installed as a command: run `scripts\install.ps1` once (it puts `john` on your
PATH and records the install in `%LOCALAPPDATA%\JohnAI`). Run from a project folder without that
install, `john service install` says "John AI is not installed as a command yet. Run
scripts\install.ps1 once, then try again." and creates nothing, because the task has to start the
installed `john`, not a copy that lives in a project folder.

What the task is, in four lines:

- It is named `John AI` and runs `john run`: the installed `john` that is running now (the
  installer's `john.exe` in its private environment, or its `john.cmd` shim when that is what
  Windows finds), by its full path. It starts in your data folder and reads the `.env` that is
  there; a `.env` in the folder you ran `john service install` from is not used (the command
  says so when it sees one: move it to the data folder, which `john doctor` shows).
- It starts about 30 seconds after **you** sign in (another Windows account signing in starts
  nothing) and only while you are signed in.
- It runs as you, with no password stored and without administrator rights: the task asks for the
  lowest run level and an interactive token, never `SYSTEM`, and John AI never offers to elevate.
  If Windows refuses to create it, the command says so and `john run` in a terminal still works.
- If it stops with an error, Windows starts it again up to 5 times, two minutes apart; after that
  it waits for the next sign-in. `john run` writes its content-free activity log as always, so
  `john logs` shows what the task-started copy does.

`john service install` asks first (Enter says yes) and is safe to run again: it replaces the one task
instead of adding another. It needs John AI to be set up first (`john onboard`). Without a terminal
it refuses unless you add `--yes`, and creates nothing. `john service uninstall` removes only the
task named `John AI` and asks first with No as the default, with the same `--yes` rule. If a
task called `John AI` already exists that John AI did not create (another description, another
program, another account), both commands name it and leave it alone: rename or remove it in the
Windows Task Scheduler first. `john service status` shows such a task as needing attention, never
as autostart being on. John AI also refuses to start a `john` that sits on a network path, in a
folder other accounts may write to (anything outside your profile and Program Files), or in a
`.cmd` shim whose path contains `& ^ % ! ( ) | < >`. A copy of John AI that is running when you uninstall keeps running until you
stop it or sign out. There is no start or stop verb: sign in again, or run
`schtasks /Run /TN "John AI"` to start it now, and stop it with Ctrl-C in its window.

Windows opens a console window for `john run` when the task starts it. Minimise it; closing it
stops John AI (Windows then starts it again, or it waits for the next sign-in).

**Check it after the first sign-in.** The task reads your Windows Credential Manager entries (the
Telegram token, the Google credentials) the way a terminal of yours does, because it runs as you
in your session. That is expected from how Credential Manager works, but it is on the owner's
laptop checklist because it has not been proven on a real machine. After `john service install`:

1. Sign out of Windows and sign in again, and wait a minute.
2. `john service status` should say "Autostart is on" with "Running yes". `john doctor` should
   show `Autostart  installed` (it is a `–` row reading "not installed" until you install) and
   `Secret store  Windows Credential Manager works`.
3. `john status` should show John AI running and Telegram connected, and `john logs` should show a
   `started` line from this sign-in. If `john status` says John AI is not running, or the log
   shows no new `started` line, the task could not start (for example, it could not read the
   Credential Manager). `john service status` then shows how the last start ended. Start John AI
   by hand with `john run` and report what you saw.

Autostart is for Windows only. On Linux use a systemd user service, and on macOS a launchd agent,
that runs `john run`; or keep `john run` open in a terminal. `john service` refuses on those systems and
says so.

### 7.3 Flight search for a trip (optional; synthetic site only)

John AI can look up **one-way** flight options for a trip it noticed in a chat you selected, or one
you asked for in plain words, and tell you the options in one message. It never books, pays or logs
in. **This is your standing consent to read a travel site, and it is off until you turn it on**
(`PA_RESEARCH_ENABLED=true`, or the question in `john onboard travel`). What it reads is the
synthetic flight site that ships with John AI, with typed search fields only (two airports and a
day); no real travel site is contacted.

```
john onboard travel --flow advanced     # asks for your home airport and for the consent above
john workflow seed flights              # stores the bundled flight workflow and shows what approval covers
john workflow seed flights --approve    # the same, and your yes to exactly that page
```

- The **home airport** is one John AI can search from (`BRU` or `LIS` today). It is written as your own
  preference (the setting `PA_HOME_AIRPORT` stays as a fallback) and is refused at once if it is not
  supported. A trip's own origin, when a chat names one, wins over it.
- You can also state a price limit and a limit on stops; they narrow the search and the options.
- A trip is searched only when it has a destination John AI knows (a closed list of cities), one
  certain day and an active state (accept an invitation with `/accept` first). Otherwise the
  prepared message says what is missing, in fixed words.
- The message lists the options with ISO dates and times in Brussels time, says they are one-way
  and unconfirmed, and names the site to book on. Options that clash with your calendar are left out;
  only a connected calendar that is fully synced lets John AI call the rest free.
- Discovery of new workflows is off: John AI replays a workflow you approved, or says there is none.

### 7.4 Web search when you ask (optional; its own outbound host)

John AI can look something up on the open web when you ask in the chat, and answer from the result
with the site named (`[2] example.org`). **It is off until you store a Tavily API key**, and it never
searches on its own account of a message someone else sent.

```
john onboard web      # asks for your Tavily key at a hidden prompt; stored in the Credential Manager
john status           # the "Web search" line says on, off or not set up
```

- **Its own outbound host: `api.tavily.com`** (with the Claude API on, `api.anthropic.com`
  also receives John AI's prompts, section 4.1; that is a separate choice). A search sends
  exactly two things to Tavily: the search
  words and your key (as the `Authorization` header). Before sending, John AI removes e-mail
  addresses, IBANs and phone or card number runs from the words, cuts them at 200 characters, and
  shows you the result in the reply as `Searched: <words>`. It asks Tavily for no written answer
  (`include_answer` is false) and sends no other data: no message, name, calendar or file. Tavily
  has its own terms and keeps its own logs; the free plan is limited by Tavily.
- **Reading a page.** For one result John AI may fetch the page itself, through the same public-address
  and `robots.txt` rules as a trusted site (section 7). That request goes to the result's own site,
  not to Tavily, and only when a snippet is not enough; it can never be an address you or the page
  typed.
- **Limits.** 2 searches and 2 page reads in one turn; 5 searches an hour and 20 a day
  (`PA_WEB_SEARCH_PER_HOUR`, `PA_WEB_SEARCH_PER_DAY`), counted since `john run` started. A hit's
  text is treated as other people's text: after a search John AI cannot save a note or change a
  task in that turn, and a calendar change asks for a tap. Results are not stored.
- **Off switch.** `PA_WEB_SEARCH=off` turns it off even with a key stored. Removing the key
  (`Windows Credential Manager`, entry `tavily_api_key` of `personal-assistant-agent`) does the same.

### 7.5 The terminal: skins, themes and the interactive session

`john` with nothing after it opens the interactive session at a terminal. Type `/` for the command
list (Tab completes it), the up arrow brings back earlier lines, and a bar under the prompt shows
the run state. Where a command needs a choice (tasks, sources, tools, skills, confirmations) it
shows an arrow-key menu; `--no-menus` (or `JOHN_MENUS=off`) types the commands instead, and
`--screen-reader` gives numbered menus with no art. Esc or Ctrl-C while John AI answers stops
*waiting*; the model call itself runs to its end. Ctrl-D leaves.

```powershell
john skin                # the four skins: ember (the default), harbor, ansi, mono
john skin harbor         # choose one; it is saved for next time
john theme               # dark, light or auto: tell John AI your terminal background
john theme light
```

`NO_COLOR` gives the plain `mono` look, and `JOHN_SKIN` or `JOHN_THEME` override the saved choice for
one run. Inside the session `/skin` and `/theme` do the same. The choice is a presentation setting
in `cli.json` in the data folder; it changes no behaviour.

### 7.6 Leho and other sites (optional; watched, read-only, AD-42)

John AI can read the **To Do** list of a Canvas-style course site such as Leho and turn each
deadline into a task you accept or dismiss. It uses its own Edge profile for that one site (under
`browser\<site>` in the data folder), never your normal browser profile, and it never sees or types
your password: you sign in yourself, in a window John AI opens.

1. In the app, open **Setup > Sites** and add the site: a name (`Leho`), the host you use (for
   example the Leho address your school gave you) and, if the page loads its scripts or styles from
   another host, up to three asset hosts. The card shows the host, the asset hosts and the steps;
   confirm it with the app code. That approves exactly that read.
2. Choose **Sign in**. A visible Edge window opens on the site's start page; sign in there, then
   close the window. `john sites sign-in Leho` does the same from a terminal.
3. Switch **Watch** on (`john sites watch Leho on`). While `john run` runs, John AI reads the list
   every 30 minutes. A new deadline becomes a proposed task, a moved one changes the same task, and a
   deadline that left the list flags its task for you. An unchanged list does nothing, and no model
   reads the page: the deadline's date comes from the page's own `datetime`, never from text.
4. `john sites browser` lists the sites and their state; `john sites read Leho` reads once now. In
   chat, "what is due on Leho?" reads it by name (`site_read`).

Only the approved host and its asset hosts are reachable; everything else is blocked and recorded.
When the site signs you out, John AI stops reading, keeps your tasks as they are and tells you once
("Sign in to Leho again"). When the page changes so the list cannot be found, the read stops as
`layout_changed` instead of guessing, and nothing is removed. Edge always runs with its sandbox on;
if it will not start that way the read fails as `source_unavailable` and is never retried without
it. While another browser job (a sign-in window, say) holds the browser, a read waits at most five
seconds and then reports "browser busy, try again". Removing the site in Setup deletes its profile
folder, with the sign-in saved there, before the site itself (if the folder cannot be deleted the
site stays listed so you can try again); a folder left behind is removed at the next start.
Fixture mode reads only the synthetic page `leho.fixture.invalid` (add it under that host).

## The app

While `john run` runs, John AI also serves its app on this computer only (`127.0.0.1`, port 8765).
Open it from another window:

```powershell
john app
```

The app's own screens are in English or Portuguese (no other interface language is planned); the
chat inside it answers in the language you write in, as in Telegram and the terminal.

`john app` opens an app window (Microsoft Edge in its standard folder; otherwise it prints the link
for you to open) signed in with a one-time link that works once, for two minutes. If `john run` is
not running it says so and does nothing else; with `--no-open` it prints the link instead, and with
`--json` it prints it as one JSON document (for the desktop app below). The
app shows your tasks, memory, sources and what John AI's agents did, and you can chat, run
commands, answer confirmations and approve changes in it (an approval needs its one-use code, as in
the terminal). Until you pair a phone, nothing else on your network can reach it, and a browser tab
on another site cannot either.

**Desktop app (optional).** A small Windows program opens John AI in its own window with one
click, and starts John AI first when it is not running, so you never need a terminal for it. It
checks the app's port; if nothing answers it starts the autostart task from `john service install`,
or else runs `john run` in the background with no console window; it waits up to a minute, then
signs in with a fresh one-time link from `john app --json` and shows the same app as `john app`.
Its window opens only John AI's own address; a tray icon has *Open John* and *Quit* (Quit closes
the window, John AI keeps running). It finds `john` on `PATH`, or set `PA_JOHN_EXE` to the full
path of `john.exe`. Build it as described in [desktop-app/README.md](../desktop-app/README.md).
The program is not code-signed, so the first time Windows SmartScreen warns: *More info* →
*Run anyway*.

**Your phone, on the same Wi-Fi.** In the app, More → Devices → Pair a phone shows a QR code.
Scan it with the phone's camera within five minutes, on the same Wi-Fi, and give the phone a name.
While a phone is paired (or a code is waiting), John AI also listens on this computer's private
network address (`192.168.x.x`, `10.x.x.x` or `172.16-31.x.x`, the same port, shown in Devices),
never on a public one; with no private address, pairing says so and nothing opens. A code works
once and stops when you close it; five wrong tries end that code, and you make a new one. The phone
keeps its own key, and every request it makes, reads included, is signed with it, so nobody else on
the Wi-Fi can make a change, send one again or read with a copied link; anything unsigned is
refused. The link is plain HTTP: someone on the same Wi-Fi can still see what the phone is shown as
it travels. Revoke a phone in Devices; when the last one is revoked, John AI stops listening on the
network.

- **Network type.** Set the Wi-Fi to *Private* in Windows Settings → Network & internet. The first
  time, Windows may ask whether Python may use the network: allow it on private networks only.
- **Which networks.** When `john run` starts, it listens for phones only on a network a phone was
  paired on (home, campus); on any other Wi-Fi it stays closed until you pair again there. Pairing
  on a second network keeps the first.
- **Address changes.** If the router gives this computer a new address, pair again (or reserve the
  address in the router). Opening a new code always picks the current address.
- **Campus or office Wi-Fi.** Many such networks (eduroam among them) block one device from
  reaching another. If the phone cannot open the QR link, put both on the phone's hotspot and pair
  there, or use Tailscale, which works on any network.
- **Away from home (Tailscale).** Install Tailscale on this computer and the phone, sign in to the
  same account on both and turn on HTTPS certificates for it. In the app, Setup → Use the app away
  from home → Turn on, then pair the phone again from Devices. Its code then names the private
  Tailscale address, so the phone works on any network without opening anything to the internet.
- **Android app (optional).** Instead of the browser, an Android phone can use a small app that
  finds John AI on the Wi-Fi and scans the pairing QR code itself; it then opens the same web app.
  Build and install it as described in [android-app/README.md](../android-app/README.md).

**Setup from the app (on this computer only).** The setup steps of `john onboard` and the admin
commands (doctor, Google sign-in, WhatsApp pairing and chats, Telegram pairing, keys, MCP servers,
home airport and model provider, the Windows autostart, backups, update, memory export) also run
from the app on this computer. A paired phone never reaches them, whatever it signs. Keys you type
are stored in the keyring and never shown again. A change the terminal asks you to confirm shows a
card with the exact change and needs its one-use code. Switching the model provider is saved to
your `.env` and takes effect when John AI restarts; the app's Restart (confirmed) stops John AI
gracefully and starts it again with the saved settings, and the app stays signed in. Switching to
the Claude API needs your Claude key stored first and shows what leaves this computer. If
`PA_MODEL_PROVIDER` is set in the environment rather than in `.env`, the app refuses to save over
it. Replacing a paired Telegram owner or bot token stays in the terminal, with `john run` stopped.

| Setting | Default | What it does |
|---|---|---|
| `PA_APP_ENABLED` | `true` | `false` opens no port at all and `john app` says the app is off. |
| `PA_APP_PORT` | `8765` | The loopback port, 1024 to 65535. If another program holds it, `john status` shows `app: port 8765 in use` and everything else keeps running. |

## 8. What works today, and what does not yet

- Gmail and Calendar sync, triage, tasks, reminders and `/status`, `/tasks`, `/why` work end to
  end against fakes in the test-suite and are meant for your first real run.
- Search over your history is lexical by default. `PA_RETRIEVAL_PROFILE=hybrid` adds the dense
  lane (it needs `ollama pull nomic-embed-text`; without it everything stays lexical and is shown
  as degraded in the status lines). `john run` builds the index in the background either way only
  when the profile is `hybrid`.
- `john run` prepares the next step of each active task once per revision and, when a preparation
  yields a calendar move for a clashing meeting, asks you about that exact move with one notice that
  has a Confirm and a Cancel button (the typed `/approve ...` line in the message above it works
  too). A tap sends it once and closes a meeting only on the verified receipt; whichever of the tap
  and the typed line comes second changes nothing. This is on by default in personal mode.
  `PA_PROPOSE_CALENDAR_MOVES=false` in `.env` keeps John AI preparing tasks without ever proposing a
  calendar change by itself. The flow is proven in the test-suite against a fake calendar; a
  calendar change you ask for in the chat (above) is sent through the live Google writer once you
  have consented to calendar changes. The prepared next-step text is stored; no command shows it
  yet.
- **WhatsApp is read in full (D3.21, AD-31).** `john run` reads every chat of the paired account
  except the ones you excluded (`john sources`). A logged-out session shows one status line
  ("WhatsApp was logged out; run john whatsapp pair, then start john run again") and is not retried
  until you link again. Not covered: media, reactions and group membership events. In the default
  lexical search profile old chats are found through what was learned (tasks and facts), not
  through their text; `PA_RETRIEVAL_PROFILE=hybrid` keeps text searchable within the grace period
  too. The digest of a chat (and, since MEM-MAIL, of each Gmail thread) is shown on the Memory
  page with where each line came from, and the chat agent reads it through its chat search.
- `john forget chat` erases the conversation, what you told John AI and the profile built from
  it. Removing your accounts and the data folder is by hand: section 11.
- What is new in 2.5.0 and its known limits are in
  [delivery/release-2.5.0.md](delivery/release-2.5.0.md); the steps only you can run are checked
  in [delivery/final-acceptance.md](delivery/final-acceptance.md).

## 9. Troubleshooting

**Exit codes.** Every `john` command ends with one of four: `0` it did what you asked (a screen
that rendered is a success even when it reports a problem: `john status` exits 0 unless you add
`--check`, which exits 1 when something needs attention); `1` something needs attention or the
command could not do it (a task that does not exist, a refused approval, a missing setup: where
John AI is not set up, `john status --check` prints the setup card and exits 1); `2` the command
line was wrong (an unknown command, a missing argument); `130` you stopped it with Ctrl-C or
Ctrl-D. `john --help` lists them too.

| You see | What it means and what to do |
|---|---|
| `john doctor`: `volume_encryption` not verified | Personal mode needs the data folder's volume reported as encrypted. Turn on BitLocker or Windows device encryption, or point `PA_DATA_DIR` at an encrypted volume. Fixture mode (the default) runs none of these checks, which is why it refuses real accounts: set `PA_MODE=personal` in `.env` (section 3). |
| `john doctor`: Storage, `directory_access` | The data folder is readable by another account. Keep it readable by your account only, or set `PA_DATA_DIR` to a new folder. A folder that does not exist yet is fine: the check reads the folder it would inherit from, and `john onboard` creates it. |
| `john doctor`: Storage, `sqlite_engine` | This Python's SQLite is too old for personal data. Install a newer Python 3.12 and run the installer again. |
| `personal mode refused, failed checks: ...` | Every failed check is listed. Fix each, run `john doctor`, try again. |
| `john run is running; stop it first (Ctrl-C in its window)` | `john onboard`, `john setup` and `john connect` need the instance lock that `john run` holds. Press Ctrl-C in its window. A second `john run` says `John AI is already running` instead. |
| `no Google consent is stored` | Run sections 5.1 steps 5 and 6 again. |
| `consent expired or revoked` | Testing-status tokens last about seven days. Stop `john run` first (`john google consent` is refused while it runs), run `john google consent`, then `john connect gmail` and `john run` again. |
| `this is a different account from the one already connected` | You consented as another Google account. Connections never switch accounts. Use the original account again, or remove the old one by hand (section 11): `john forget` erases only the conversation. |
| `/status` shows `Runtime: not running (stale ...)` | Nothing is running. Start `john run`. If it is running, check that you are talking to the right bot. |
| `owner_channel: failing (...)` in the status lines | The Telegram poller is down. `409 conflict` means another program is polling the same bot or a webhook is set. Stop the other one. |
| `not ready: no adapter for gmail yet` | Consent or the client is missing from the Credential Manager (repeat section 5.1), or the stored credential is no longer the one `john connect` verified for this connection (for example after consenting again). Stop `john run`, then run `john connect gmail` again: it asks Google whose credential it is and refuses another account. |
| `index_missing_personal: degraded, lexical only ...` in the status lines | Only with `PA_RETRIEVAL_PROFILE=hybrid` (`.env`, section 3). The embedding model is not installed or Ollama is not answering, so search stays lexical and nothing fails. Run `ollama pull nomic-embed-text`; the vectors are built in the background within a minute or two and the line goes away. |
| Sources show `sync failing (rate_limited ...)` | Google or Telegram is throttling. Nothing to do; it backs off and retries. |
| The first task never gets a dated fact | The owner alias is still `pending`: send yourself an email (section 6) and wait for the next task. |
| `/tasks` is empty | The sync runs every few minutes and triage runs after it. Send `/status` to see the last publication time per source. |

Check one source on its own, without `john run`:

```powershell
john probe gmail
john probe calendar
john sync --now <connection-id>
```

## 10. What stays on your machine

Data folder `%LOCALAPPDATA%\personal-assistant-agent` (outside the repository):

| Path | Holds |
|---|---|
| `pa.db`, `pa.db-wal`, `pa.db-shm` | the database: messages, obligations, facts, actions |
| `pa.db.instance.id`, `pa.db.instance.lock` | the instance identity and the one-process lock |
| `pa.db.run-status.json` | the supervisor's health lines (no content) |
| `deletion-manifest.jsonl` | keyed hashes of what you erased, so it cannot come back from a backup |
| `backups\` | the last seven daily backups |
| `whatsapp\session.db`, `whatsapp\bridge-log.db`, `whatsapp\excluded-chats.json` | the linked-device session, the hashed log (message text only in transit, blanked once read into the database) and the chats you excluded |
| `telegram\` | the update offset and the bot username |
| `probes\` | read-only probe reports (no content, no account) |

Windows Credential Manager, service `personal-assistant-agent`: `google_client_id`,
`google_client_secret`, `google_refresh_token`, `google_granted_scopes`, `telegram_bot_token`,
`telegram_owner_binding`, `whatsapp_id_hash_key`, `deletion_manifest_key`, and, if you set up web
search (section 7.4), `tavily_api_key`, and, if you opt in to the Claude API (section 4.1),
`anthropic_api_key`.

A demo or fixture instance keeps its secrets apart from the personal install (its own Credential Manager namespace per data folder), so trying John out never reads or overwrites your personal tokens.

By default the local model runs on this machine through Ollama on `127.0.0.1` and no hosted
model is used. **If you opt in to the Claude API (section 4.1), that changes:** every prompt, with
text from your chats, mail, calendar and notes in it, is sent to `api.anthropic.com`, and what
Anthropic retains is outside `john forget`. `hosted-usage.json` in the data folder then holds the
month's call and token counts (no text). Search and the database stay on this machine either way.

## 11. Stop, back up, forget

- **Stop**: Ctrl-C in the `john run` window. In-flight work gets about ten seconds, then the lock is
  released. If you turned on autostart (section 7.2), `john service uninstall` stops it from
  starting again at the next sign-in.
- **Stopping John**:
  - Ctrl-C in the `john run` window stops it cleanly (SIGTERM, and SIGHUP on Linux and macOS, do the same).
  - If the desktop app started John hidden, **Quit** in the tray leaves John running (see
    [desktop-app/README.md](../desktop-app/README.md)). Stop it in Task Manager by ending the
    `john.exe` process. This is abrupt: an action in flight shows as "unknown" at the next start.
  - So for a presentation, start `john run` from a visible terminal.
  - On Linux or macOS: `kill -TERM <pid>`.
  - `john status` shows whether it is running.
- **Back up** (a snapshot also happens daily while `john run` is running):

  ```powershell
  john backup create --db <path-to-pa.db>
  john backup verify <path-to-backup.db>
  ```

  Only the newest seven are kept, because older ones still hold text you may have erased since.
  Restoring a backup puts the instance into recovery until you review it with
  `john recovery status --db <path-to-pa.db> --owner <your-owner-id>`.
- **Forget everything** (by hand, with `john run` stopped): in Google's account settings remove the
  app's access; in WhatsApp on the phone remove the linked device; in Telegram revoke the bot with
  `@BotFather`; delete the Credential Manager entries listed above; delete the data folder. Nothing
  else holds your data.
