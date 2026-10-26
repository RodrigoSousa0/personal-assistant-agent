@AGENTS.md

## Claude Code specifics

- The main session runs on Opus and is the orchestrator and integration owner. Start it with
  `docs/agents/orchestrator-kickoff.md`.
- Subagents in `.claude/agents/`: `slice-implementer` (Sonnet, own worktree), `slice-reviewer`
  (Sonnet, read-only; layers blind/edge/acceptance), `test-architect`, `security-reviewer` and
  `plan-reviewer` (Sonnet, read-only), `repo-scout` (Haiku, lookups), `api-verifier` (Haiku,
  API checks). Subagents do not see the conversation: give them a written brief. All agents read
  `docs/agents/lessons.md`; procedures are the project skills in `.claude/skills/`.
- Subagent worktrees branch from the current `HEAD` (`worktree.baseRef = "head"`) under
  `.claude/worktrees/`. Run `uv sync --locked` in a new worktree before anything else.
- context7 is configured in `.mcp.json` for library documentation.
- Commit and PR attribution is switched off in `.claude/settings.json`; the commit-msg hook is the
  backstop.
