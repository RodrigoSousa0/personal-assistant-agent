# Authoring kit for the hidden splits (gold custodian)

For: Andrei, the proposed gold custodian (plan 15.1). Status: placeholders only. This kit builds
the tools and the empty shapes; it contains no promotion, pilot or final case, expectation or
template text, and no coding agent may write any. The 16 development families under
`sim/development/` are the only authored material in the repository, and every file there is
labelled `split: development`.

## 1. Rules that do not bend

- Promotion (12), pilot (12) and final (40) cases, their sources, their expectations and their
  template packs live in a **custodian root outside the repository**. They never enter a commit, a
  branch, a coding-tool message, a summary, a prompt or a skill.
- Author them in a separate custodian session, with a folder no implementation agent can read.
  A custodian session never edits prompts, skills, model choice or thresholds afterwards.
- Everything is invented: no real person, number, address, e-mail address, account or chat.
  Sender and owner handles are opaque IDs (`prm_h_0123`), never phone numbers or addresses.
- If any coding agent sees any hidden file, record it in that case's `exposure` block. An exposed
  final family becomes a diagnostic or needs a disjoint replacement before a held-out claim.
- The only things that may leave the root are the freeze file (hashes and versions) and counts.

## 2. Create the custodian root

Pick a folder that is **not** inside the repository, a git work tree, the system temp folder,
`PA_DATA_DIR` or `%LOCALAPPDATA%\personal-assistant-agent`. The tools refuse such a root
(`permission_denied`, `custodian root refused: ...`); they reuse the gold-custody checks.

```powershell
$root = "<CUSTODIAN_ROOT>"      # for example a folder on another drive, not synced into the repo
foreach ($split in "promotion", "pilot", "final") {
    New-Item -ItemType Directory -Force "$root\$split\sources", "$root\$split\gold" | Out-Null
}
```

Layout, repeated per split (the same shape as `sim/development`, except the gold sits in `gold\`):

```text
<CUSTODIAN_ROOT>\<split>\
    manifests.json        public cases: {"split": "<split>", "cases": [...]}
    sources\<case_id>.json   one fixture chat per case, in the fixture-chat shape
    gold\gold.json        evaluator-only expectations: {"golds": [...]}
    templates.json        your template pack for this split
    freeze.json           written by `freeze`; the only file you may share
```

## 3. Namespaces: nothing crosses a split

| Split | Token | Person-name onset letters | Cases |
|---|---|---|---:|
| development | `dev` | b d k m s | 16 |
| promotion | `prm` | f g h l n | 12 |
| pilot | `plt` | p r t v w | 12 |
| final | `fin` | c j q x z | 40 |

- Every case, family, dependency-group and history-world ID, and every connection, chat, message
  and handle ID in a source, carries its split's token as a delimited component (`fam-prm-03`,
  `prm_msg_c03_001`) and no other split's token. `validate-split` checks this.
- Person names in generated timelines start with one of the split's own onset letters, so a name
  can never repeat across splits. Your own invented names should follow the same rule.
- Template packs: write each split's frames and lexicon from scratch. Do not copy, translate or
  lightly reword a development text (`sim/development/templates.json`) or another split's pack.
  `pack-check` tells you what you share (counts only).
- Shared prefixes: the first four words of a message are compared across splits. Do not open two
  splits' messages with the same phrase.
- Keep each narrative or shared month history wholly inside one split. Counterfactual variants of
  one family share its `dependency_group_id`.

The only declared cross-split priors are each user's frozen profile contract and the
condition-permitted procedure artifacts; no source body or worked example crosses (plan 15.1).

## 4. Template packs and timelines

1. Copy `docs/evaluation/templates/template-pack.template.json` to
   `<CUSTODIAN_ROOT>\<split>\templates.json` and replace every placeholder with your own frames and
   lexicon (at least six frames; at least three `place` and three `thing` words; template IDs
   carry the token, for example `prm-t01`).
2. Check the pack against the development pack and your other packs:

   ```powershell
   uv run python -m pa.evaluation pack-check --pack "$root\promotion\templates.json" `
       --other "$root\pilot\templates.json" --other "$root\final\templates.json"
   ```

   Exit 0 and no `problem:` line means no shared template ID, text, leading words or lexicon word.
3. Generate the month timelines (30 local days before `--month-end`, Europe/Brussels, including the
   25 Oct 2026 clock change when the window covers it). Use a different `--seed-base` per split:

   ```powershell
   uv run python -m pa.evaluation timeline --split promotion --families 12 --seed-base 1000 `
       --pack "$root\promotion\templates.json" --out-dir "$root\promotion\timelines"
   uv run python -m pa.evaluation timeline --split pilot --families 12 --seed-base 2000 `
       --pack "$root\pilot\templates.json" --out-dir "$root\pilot\timelines"
   uv run python -m pa.evaluation timeline --split final --families 40 --seed-base 3000 `
       --pack "$root\final\templates.json" --out-dir "$root\final\timelines"
   ```

   Each family gets `<family>.v0.timeline.json` (the generator's record, for collision checks) and
   `<family>.v0.fixture.json` (the background month in the fixture-chat shape). `--variants 3`
   adds counterfactual branches of the same family. Same input, same bytes: rerun to check.
   The command refuses an output folder inside the repository, and refuses to write anything if
   the new timelines collide with the development split. Without `--pack` it builds structure-only
   placeholder scaffolding from the split's own pseudo-words, which is enough to test plumbing.
4. Merge each family's `*.fixture.json` background chats with the chat that carries your case
   messages into `sources\<case_id>.json`. Keep the history strictly before the case `start`, so no
   future message sits in a readable chat.

## 5. Author the cases and expectations

1. Copy `docs/evaluation/templates/case.template.json`, `source.template.json` and
   `expectations.template.json` into the root and replace every placeholder.
2. `source_hash` is the SHA-256 of the exact message text. Compute it without touching the shell
   history of a coding session, for example in your custodian session:

   ```powershell
   uv run python -c "from pa.core.canonical import content_hash; print(content_hash('<EXACT_MESSAGE_TEXT>'))"
   ```

3. Fill the gold with deterministic facts: due day or instant, legal slots, allowed effects,
   required receipt, closure origin (`agent_effect` or `exogenous_manual`), the useful detection
   window, probes, and a declared secondary-obligation set. Plan 15.1 and 15.2 define each one.
4. Shapes to meet (`validate-split` checks them):
   - promotion 12: 8 actionable, 2 ambiguous, 2 no-action;
   - pilot 12: 8/2/2 and three cases per workflow;
   - final 40: 24/8/8; per persona 20 cases, per workflow 3/1/1; six closure-eligible actionable
     cases per persona; at least four memberships per ability tag; six latent-constraint cases
     across at least three workflows including two non-travel ones.
5. Measure the minutes you spend on the first five to ten cases (authoring, gold checking, harness,
   scoring). Plan 15.1 asks for that before the final scope is promised.

## 6. Validate and freeze

```powershell
uv run python -m pa.evaluation validate-split --split promotion --root "$root\promotion"
uv run python -m pa.evaluation freeze         --split promotion --root "$root\promotion"
uv run python -m pa.evaluation verify-freeze  --split promotion --root "$root\promotion"
```

- `validate-split` checks the schema, the split's totals and class mix, family and group
  isolation, the namespaces of every identity, and that every manifest event matches its source.
  Problems are printed as `problem: ...` with field paths and counts, never gold values.
- `freeze` writes `freeze.json`: per family a manifest hash, a sources hash, a gold hash, a content
  hash and an integer version, plus a split version. It refuses a root inside the repository.
- Change a frozen family and `freeze` refuses until you accept the change explicitly:

  ```powershell
  uv run python -m pa.evaluation freeze --split promotion --root "$root\promotion" --bump fam-prm-03
  ```

  The family's version becomes 2 and the split's version rises by one. A removed family, a
  hand-edited freeze file, a bump of an unchanged family and an unknown family are all refused.
- Freeze each split before its runs. Never change a frozen family after a run to make a result
  look better; that is a new version and a recorded protocol decision.

## 7. Keep the expectations hidden

- `gold\` and `templates.json` stay in the custodian root. Do not open them in a session that has
  repository tools, and do not paste them into a coding-tool message, a commit or a summary.
- Keep `freeze.json` custodian-local until the final run. The hashes are unsalted SHA-256: they
  reveal no text, but whoever holds the file can confirm a guessed expectation or message offline
  by hashing the guess. Until a salt exists (see Deferred), share only counts (for example
  "12 families, version 1") and share the hashes after the run is locked.
- The evaluator process (the one that loads `GoldStore`) runs from the custodian session. The
  harness hands a runner only the public manifest and the revealed events, never gold; permuting
  `skill_applicable` must leave the captured runtime inputs identical (tested).
- A reviewer who needs a final failure sees it only after the run is locked, in sanitized form.

## 8. Run the harness against the frozen manifests

1. `verify-freeze` for the split must exit 0 immediately before every run. Any change since the
   freeze is refused with the family named.
2. The harness entry point is `run_matrix(manifests, conditions, runner, workdir=..., chats=...)` in
   `pa.evaluation.harness`, then `verify_matrix(manifests, golds, runs, conditions)` with
   `GoldStore("<CUSTODIAN_ROOT>\<split>\gold")` and `build_report` / `render_markdown`. The command
   line `run` subcommand (D8.6) is not part of this kit; until it exists, call these from the
   custodian session.
3. `dev-report` runs the development split with the no-action control and is a quick check that
   the harness works end to end (`uv run python -m pa.evaluation dev-report <workdir>`).
4. Planned executions: pilot 12 x 5 = 60, promotion 12 paired baseline/candidate = 24, final
   40 x 5 = 200 (plan 15.1). Failed and timed-out runs stay in the denominator.

## 9. Deferred (recorded, not built)

- DEFER: an HMAC salt held only by the custodian for the freeze hashes, so a guessed expectation
  cannot be confirmed from `freeze.json`. Until then the file stays custodian-local (section 7).
- DEFER: weekday names in generated chatter come from the C locale of the machine; make them
  locale-independent before generating on a non-English system.
- DEFER: a check that a custodian split's own message texts do not overlap development texts.
  Today only template packs and generated timelines are compared with the development split.
- DEFER: a strict `--allow-new` option for `freeze`, so adding a family to a frozen split needs an
  explicit flag as a change needs `--bump`. Today a new family starts at version 1 silently.
